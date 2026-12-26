import httpx
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app import agent_service, main as main_module
from app.tms_client import TMSClient
from app.twilio_voice import (
    normalize_spoken_pincode_digits,
    sanitize_for_speech,
    select_polly_voice,
)
from tests.test_agent_safety import InMemoryDB


@pytest.fixture
def voice_test_env(monkeypatch):
    db = InMemoryDB()
    monkeypatch.setattr(main_module, "get_db", lambda: db)
    monkeypatch.setattr(main_module, "is_db_connected", lambda: True)
    monkeypatch.setattr(agent_service, "_shared_tms_client", None)

    def tms_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "awb": "DLVVOICE01",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "brand": "Wakefit",
                            "cod_amount": 799,
                            "customer": {"name": "Aarav Verma", "phone": "9876543210", "preferred_language": "hinglish"},
                        }
                    ]
                },
            )
        if path == "/v1/pincode/411021":
            return httpx.Response(200, json={"pincode": "411021", "serviceable": True, "city": "Pune"})
        if path.startswith("/v1/shipments/"):
            if request.method == "GET":
                return httpx.Response(200, json={"awb": "DLVVOICE01", "status": "ndr"})
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    transport = httpx.MockTransport(tms_handler)
    orig_init = TMSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(TMSClient, "__init__", patched_init)
    return db


def test_twilio_voice_helpers():
    assert select_polly_voice("नमस्ते") == ("Polly.Aditi", "hi-IN")
    assert select_polly_voice("வணக்கம்") == ("Polly.Pallavi", "ta-IN")
    assert select_polly_voice("Hello kal bhej denge") == ("Polly.Kajal", "en-IN")

    cleaned = sanitize_for_speech("**Hello** DLVVOICE01 check https://example.com 😊")
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "DLVVOICE01" not in cleaned

    assert "411021" in normalize_spoken_pincode_digits("mera pincode चार एक एक शून्य दो एक hai")
    assert "110022" in normalize_spoken_pincode_digits("ek ek zero zero do do")


def test_twilio_voice_entry_get_and_post(voice_test_env):
    client = TestClient(main_module.app)

    for method in ("GET", "POST"):
        res = client.request(method, "/twilio/voice?awb=DLVVOICE01")
        assert res.status_code == 200
        assert "application/xml" in res.headers["content-type"]
        body = res.text
        assert "<Gather " in body
        assert 'language="hi-IN"' in body
        assert 'timeout="8"' in body
        assert "Aarav" in body
        assert "Wakefit" in body
        assert "http://testserver/twilio/voice/respond?awb=DLVVOICE01&amp;turn=1" in body


def test_twilio_voice_empty_speech_reprompts_and_hangs_up(voice_test_env):
    db = voice_test_env
    client = TestClient(main_module.app)

    client.post("/twilio/voice?awb=DLVVOICE01")

    # 1st empty -> reprompt 1
    r1 = client.post("/twilio/voice/respond?awb=DLVVOICE01&turn=1", data={"SpeechResult": "", "CallSid": "CA_EMPTY"})
    assert r1.status_code == 200
    assert "<Gather " in r1.text

    # 2nd empty -> reprompt 2
    r2 = client.post("/twilio/voice/respond?awb=DLVVOICE01&turn=2", data={"SpeechResult": "", "CallSid": "CA_EMPTY"})
    assert r2.status_code == 200
    assert "<Gather " in r2.text

    # 3rd empty -> human team message + Hangup + no_input
    r3 = client.post("/twilio/voice/respond?awb=DLVVOICE01&turn=3", data={"SpeechResult": "", "CallSid": "CA_EMPTY"})
    assert r3.status_code == 200
    assert "<Hangup/>" in r3.text
    assert "<Gather " not in r3.text

    conv = db["conversations"].docs[0]
    assert conv["call_outcome"] == "no_input"
    assert conv["human_takeover"] is True


def _follow_voice_wait(client: TestClient, xml_text: str, max_hops: int = 8) -> str:
    import html
    import re

    cur = xml_text
    for _ in range(max_hops):
        if "<Gather " in cur or "<Hangup/>" in cur:
            return cur
        m = re.search(r'<Redirect method="GET">(.*?)</Redirect>', cur)
        assert m is not None, f"Expected Redirect or Gather/Hangup in {cur}"
        url = html.unescape(m.group(1)).replace("http://testserver", "")
        res = client.get(url)
        assert res.status_code == 200
        cur = res.text
    return cur


def test_twilio_voice_reschedule_flow_and_status_callback(voice_test_env):
    db = voice_test_env
    with TestClient(main_module.app) as client:
        client.post("/twilio/voice?awb=DLVVOICE01", data={"CallSid": "CA_RESCHED"})

        # Turn 1: ask for parso morning (non-Sunday in 3-day window) -> immediate wait redirect -> Gather
        r1 = client.post(
            "/twilio/voice/respond?awb=DLVVOICE01&turn=1",
            data={"SpeechResult": "parso subah delivery kar do", "Confidence": "0.91", "CallSid": "CA_RESCHED"},
        )
        assert r1.status_code == 200
        assert "/twilio/voice/wait?" in r1.text
        final_1 = _follow_voice_wait(client, r1.text)
        assert "<Gather " in final_1

        # Turn 2: confirm -> immediate wait redirect -> Hangup
        r2 = client.post(
            "/twilio/voice/respond?awb=DLVVOICE01&turn=2",
            data={"SpeechResult": "haan sahi hai", "Confidence": "0.95", "CallSid": "CA_RESCHED"},
        )
        assert r2.status_code == 200
        assert "/twilio/voice/wait?" in r2.text
        final_2 = _follow_voice_wait(client, r2.text)
        assert "<Hangup/>" in final_2

        conv = db["conversations"].docs[0]
        assert conv["status"] == "rescheduled"
        assert conv["call_outcome"] == "rescheduled"
        voice_msgs = [m for m in conv["messages"] if m.get("channel") == "voice"]
        assert len(voice_msgs) >= 3
        assert any(m.get("confidence") == 0.91 for m in voice_msgs)

        # Status callback
        s1 = client.post(
            "/twilio/voice/status",
            data={"CallSid": "CA_RESCHED", "CallStatus": "completed", "CallDuration": "42"},
        )
        assert s1.status_code == 200
        assert db["conversations"].docs[0]["call_duration"] == 42
        assert db["conversations"].docs[0]["call_status"] == "completed"


def test_twilio_voice_respond_never_returns_500_on_error(monkeypatch):
    def boom():
        raise RuntimeError("DB down")

    monkeypatch.setattr(main_module, "_require_db", boom)
    client = TestClient(main_module.app)
    res = client.post("/twilio/voice/respond?awb=DLVVOICE01&turn=1", data={"SpeechResult": "hello"})
    assert res.status_code == 200
    assert "application/xml" in res.headers["content-type"]
    assert "<Gather " in res.text
    assert "<Hangup/>" not in res.text


def test_twilio_voice_wait_redirect_when_slow(voice_test_env, monkeypatch):
    import asyncio

    async def slow_turn(**kwargs):
        await asyncio.sleep(0.15)
        return main_module.build_gather_xml(
            "Rukne ke liye shukriya. Kya kal subah bhejein?",
            action_url=f"{kwargs['base_url']}/twilio/voice/respond?awb={kwargs['awb']}&turn=2",
        )

    monkeypatch.setattr(main_module, "_process_voice_turn", slow_turn)

    with TestClient(main_module.app) as client:
        r1 = client.post("/twilio/voice/respond?awb=DLVVOICE01&turn=1", data={"SpeechResult": "kal bhej do"})
        assert r1.status_code == 200
        assert "<Redirect method=\"GET\">" in r1.text
        assert "/twilio/voice/wait?" in r1.text

        final = _follow_voice_wait(client, r1.text)
        assert "<Gather " in final
        assert "Rukne ke liye shukriya" in final


def test_twilio_voice_confirms_even_when_tms_returns_500(monkeypatch):
    db = InMemoryDB()
    monkeypatch.setattr(main_module, "get_db", lambda: db)
    monkeypatch.setattr(main_module, "is_db_connected", lambda: True)
    monkeypatch.setattr(agent_service, "_shared_tms_client", None)

    def tms_500_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "awb": "DLV500VOICE",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "brand": "Wakefit",
                            "cod_amount": 399,
                            "customer": {"name": "Aarav Verma", "phone": "9876543210", "preferred_language": "hinglish"},
                        }
                    ]
                },
            )
        if request.url.path.startswith("/v1/shipments/") and request.method == "GET":
            return httpx.Response(200, json={"awb": "DLV500VOICE", "status": "NDR"})
        if request.url.path.endswith("/reattempt"):
            return httpx.Response(500, json={"error": {"code": "INTERNAL"}})
        return httpx.Response(404)

    transport = httpx.MockTransport(tms_500_handler)
    orig_init = TMSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(TMSClient, "__init__", patched_init)

    with TestClient(main_module.app) as client:
        client.post("/twilio/voice?awb=DLV500VOICE", data={"CallSid": "CA_500"})
        r1 = client.post("/twilio/voice/respond?awb=DLV500VOICE&turn=1", data={"SpeechResult": "parso subah delivery kar do", "CallSid": "CA_500"})
        _follow_voice_wait(client, r1.text)
        r2 = client.post("/twilio/voice/respond?awb=DLV500VOICE&turn=2", data={"SpeechResult": "haan sahi hai", "CallSid": "CA_500"})
        final_2 = _follow_voice_wait(client, r2.text)
        assert "<Hangup/>" in final_2
        conv = db["conversations"].docs[0]
        assert conv["status"] == "rescheduled"
        assert conv.get("tms_sync_pending") is True


def test_twilio_voice_minimal_endpoints():
    client = TestClient(main_module.app)
    r1 = client.get("/twilio/voice/minimal")
    assert r1.status_code == 200
    assert "application/xml" in r1.headers["content-type"]
    assert 'action="http://testserver/twilio/voice/minimal/respond"' in r1.text
    assert 'timeout="8"' in r1.text

    r2 = client.post("/twilio/voice/minimal/respond", data={"SpeechResult": "कल भेज दो", "CallSid": "CA_MIN_12345678"})
    assert r2.status_code == 200
    assert "आपने कहा, कल भेज दो" in r2.text
    assert 'action="http://testserver/twilio/voice/minimal/respond"' in r2.text
