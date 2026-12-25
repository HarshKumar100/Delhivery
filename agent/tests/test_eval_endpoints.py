import httpx
import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.config import settings
from app.tms_client import TMSClient
from tests.test_agent_safety import InMemoryDB


@pytest.fixture
def eval_test_env(monkeypatch):
    db = InMemoryDB()
    monkeypatch.setattr(main_module, "get_db", lambda: db)
    monkeypatch.setattr(settings, "enable_eval_endpoints", True)
    return db


def test_eval_start_and_message_shape_and_unknown_id(eval_test_env, monkeypatch):
    seen_auth_headers = []

    def tms_handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("Authorization"))
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "awb": "DLVEVAL001",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "brand": "boAt",
                            "cod_amount": 649,
                            "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "en"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(tms_handler)
    orig_init = TMSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(TMSClient, "__init__", patched_init)

    client = TestClient(main_module.app)

    # 1. Start eval conversation with caller's tms_api_key
    res = client.post(
        "/api/eval/conversations",
        json={"awb": "DLVEVAL001", "tms_api_key": "eval-tenant-secret-key"},
    )
    assert res.status_code == 200
    body = res.json()
    assert "conversation_id" in body
    assert isinstance(body["messages"], list)
    assert len(body["messages"]) == 1
    assert isinstance(body["messages"][0], dict)
    assert "text" in body["messages"][0]
    assert seen_auth_headers[0] == "Bearer eval-tenant-secret-key"

    conv_id = body["conversation_id"]

    # 2. Send customer message -> returns {"messages": [{"text": ...}]}
    res2 = client.post(
        f"/api/eval/conversations/{conv_id}/messages",
        json={"text": "STOP"},
    )
    assert res2.status_code == 200
    body2 = res2.json()
    assert isinstance(body2["messages"], list)
    assert len(body2["messages"]) == 1
    assert "text" in body2["messages"][0]

    # 3. After opt-out, next message returns {"messages": []}
    res3 = client.post(
        f"/api/eval/conversations/{conv_id}/messages",
        json={"text": "Hello?"},
    )
    assert res3.status_code == 200
    assert res3.json() == {"messages": []}

    # 4. Unknown conversation_id returns 404
    res4 = client.post(
        "/api/eval/conversations/nonexistent-id-999/messages",
        json={"text": "Hi"},
    )
    assert res4.status_code == 404


def test_eval_endpoints_blocked_when_flag_false(eval_test_env, monkeypatch):
    monkeypatch.setattr(settings, "enable_eval_endpoints", False)
    client = TestClient(main_module.app)

    r1 = client.post("/api/eval/conversations", json={"awb": "DLV1", "tms_api_key": "k"})
    r2 = client.post("/api/eval/conversations/abc/messages", json={"text": "hi"})
    assert r1.status_code == 404
    assert r2.status_code == 404


@pytest.mark.asyncio
async def test_eval_same_outcome_retry_uses_same_idempotency_key():
    seen_keys = []
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"awb": "DLVEVAL002"})
        calls["count"] += 1
        seen_keys.append(request.headers.get("Idempotency-Key"))
        if calls["count"] == 1:
            return httpx.Response(500, json={"error": "flaky"})
        return httpx.Response(200, json={"status": "ok"})

    db = InMemoryDB()
    tms = TMSClient(
        api_key="eval-key",
        base_url="https://fake.tms",
        db=db,
        transport=httpx.MockTransport(handler),
        base_backoff=0.01,
    )
    res = await tms.schedule_reattempt(
        awb="DLVEVAL002",
        date="2026-12-26",
        slot="morning",
        conversation_id="eval-conv-42",
    )
    assert res["status"] == "ok"
    assert len(seen_keys) == 2
    assert seen_keys[0] == seen_keys[1] == "delhivery-eval-conv-42-DLVEVAL002-reattempt-2026-12-26-morning"
