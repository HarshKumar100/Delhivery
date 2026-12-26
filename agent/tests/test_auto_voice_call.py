from datetime import timedelta

import httpx
import pytest

from app.agent_service import (
    handle_customer_message,
    process_due_voice_calls,
    start_conversation,
)
from app.config import settings
from app.db import utc_now
from app.tms_client import TMSClient
from tests.test_reminder import ReminderDB


@pytest.fixture
def auto_voice_env(monkeypatch):
    monkeypatch.setattr(settings, "voice_no_reply_seconds", 60)
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest00000000000000000000000000")
    monkeypatch.setattr(settings, "twilio_auth_token", "test-auth-token")
    monkeypatch.setattr(settings, "twilio_from_number", "+15005550006")
    monkeypatch.setattr(settings, "public_base_url", "https://example.sslip.io")
    monkeypatch.setattr(settings, "demo_call_phone", "")


class MockAsyncTransport(httpx.AsyncBaseTransport):
    def __init__(self, handler):
        self.handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return self.handler(request)


@pytest.mark.asyncio
async def test_auto_voice_scheduled_and_placed_once_on_no_reply(auto_voice_env):
    db = ReminderDB()
    twilio_calls = []

    def twilio_handler(request: httpx.Request) -> httpx.Response:
        twilio_calls.append(str(request.url))
        return httpx.Response(201, json={"sid": "CA_AUTO_1", "status": "queued"})

    transport = MockAsyncTransport(twilio_handler)
    ndr = {
        "awb": "DLVAUTO01",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Wakefit",
        "cod_amount": 499,
        "customer": {"name": "Riya", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)
    conv = db["conversations"].docs[0]
    assert conv["voice_status"] == "scheduled"
    assert conv["voice_scheduled_at"] is not None

    # Before timer elapses -> 0 calls
    before = await process_due_voice_calls(db=db, now=utc_now(), transport=transport)
    assert before == 0
    assert len(twilio_calls) == 0

    # After timer elapses -> 1 call placed
    future = utc_now() + timedelta(seconds=65)
    after = await process_due_voice_calls(db=db, now=future, transport=transport)
    assert after == 1
    assert len(twilio_calls) == 1
    assert conv["voice_status"] == "calling"
    assert conv["call_sid"] == "CA_AUTO_1"
    assert conv["voice_idempotency_key"] == "voice-DLVAUTO01-noreply"

    # Running scheduler again -> still 0 extra calls (idempotent)
    again = await process_due_voice_calls(db=db, now=future + timedelta(seconds=30), transport=transport)
    assert again == 0
    assert len(twilio_calls) == 1


@pytest.mark.asyncio
async def test_auto_voice_cancelled_on_reply_and_stop_and_terminal(auto_voice_env):
    db = ReminderDB()
    twilio_calls = []

    def twilio_handler(request: httpx.Request) -> httpx.Response:
        twilio_calls.append(str(request.url))
        return httpx.Response(201, json={"sid": "CA_SHOULD_NOT_FIRE", "status": "queued"})

    transport = httpx.MockTransport(twilio_handler)

    # Case 1: customer replies (STOP)
    mock_tms = TMSClient(
        api_key="k",
        db=db,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"status": "ok"})),
    )
    c1, _ = await start_conversation(
        db=db,
        ndr={"awb": "DLVAUTO_REPLY", "reason_code": "CUSTOMER_NOT_REACHABLE", "customer": {"name": "A", "phone": "9876543210"}},
    )
    await handle_customer_message(db=db, conversation_id=c1, customer_text="STOP", tms_client=mock_tms)
    assert db["conversations"].docs[0]["voice_status"] == "cancelled"

    # Case 2: terminal status
    c2, _ = await start_conversation(
        db=db,
        ndr={"awb": "DLVAUTO_TERM", "reason_code": "CUSTOMER_NOT_REACHABLE", "customer": {"name": "B", "phone": "9876543211"}},
    )
    db["conversations"].docs[1]["status"] = "rescheduled"

    future = utc_now() + timedelta(seconds=120)
    count = await process_due_voice_calls(db=db, now=future, transport=transport)
    assert count == 0
    assert len(twilio_calls) == 0


@pytest.mark.asyncio
async def test_auto_voice_not_configured_does_not_crash(monkeypatch):
    monkeypatch.setattr(settings, "voice_no_reply_seconds", 60)
    monkeypatch.setattr(settings, "twilio_account_sid", "")
    monkeypatch.setattr(settings, "twilio_auth_token", "")
    monkeypatch.setattr(settings, "twilio_from_number", "")
    monkeypatch.setattr(settings, "demo_call_phone", "+919876543210")

    db = ReminderDB()
    await start_conversation(
        db=db,
        ndr={"awb": "DLVNOCFG", "reason_code": "CUSTOMER_NOT_REACHABLE", "customer": {"name": "C", "phone": "******1521"}},
    )
    conv = db["conversations"].docs[0]
    assert conv["voice_status"] == "not_configured"
    count = await process_due_voice_calls(db=db, now=utc_now() + timedelta(seconds=120))
    assert count == 0
