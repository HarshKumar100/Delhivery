import httpx
import pytest

from app.tms_client import TMSClient, TMSError


class FakeCollection:
    def __init__(self):
        self.docs = {}

    async def find_one(self, query, _proj=None):
        return self.docs.get(query.get("_id"))

    async def update_one(self, query, update):
        doc = self.docs.setdefault(query.get("_id"), {"_id": query.get("_id"), "idempotency_keys": {}})
        for field, val in update.get("$set", {}).items():
            if field.startswith("idempotency_keys."):
                action = field.split(".", 1)[1]
                doc.setdefault("idempotency_keys", {})[action] = val

    async def insert_one(self, doc):
        self.docs[len(self.docs) + 1] = doc


class FakeDB:
    def __init__(self):
        self.collections = {
            "conversations": FakeCollection(),
            "events": FakeCollection(),
        }

    def __getitem__(self, name):
        return self.collections[name]


@pytest.mark.asyncio
async def test_retry_on_5xx_and_reuse_same_idempotency_key():
    seen_keys = []
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"awb": "DLV123"})
        attempts["count"] += 1
        seen_keys.append(request.headers.get("Idempotency-Key"))
        if attempts["count"] < 3:
            return httpx.Response(503, json={"error": "temporary outage"})
        return httpx.Response(200, json={"status": "scheduled", "awb": "DLV123"})

    db = FakeDB()
    client = TMSClient(
        api_key="test-key",
        base_url="https://fake.tms",
        db=db,
        transport=httpx.MockTransport(handler),
        base_backoff=0.01,
        max_retries=4,
    )

    result = await client.schedule_reattempt(
        awb="DLV123",
        date="2026-12-25",
        slot="morning",
        note="Customer confirmed",
        conversation_id="conv-1",
    )

    assert result["status"] == "scheduled"
    assert attempts["count"] == 3
    assert len(set(seen_keys)) == 1
    assert seen_keys[0] == "delhivery-conv-1-DLV123-reattempt-2026-12-25-morning"
    # Verify key was saved in DB before/during call
    saved_doc = await db["conversations"].find_one({"_id": "conv-1"})
    assert saved_doc["idempotency_keys"]["reattempt-2026-12-25-morning"] == "delhivery-conv-1-DLV123-reattempt-2026-12-25-morning"


@pytest.mark.asyncio
async def test_idempotency_on_lost_response_timeout():
    """Simulate TMS succeeding on first write, dropping response (ReadTimeout), then returning deduped result."""
    seen_keys = []
    backend_store = {}
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"awb": "DLV999"})
        calls["count"] += 1
        key = request.headers.get("Idempotency-Key")
        seen_keys.append(key)
        if calls["count"] == 1:
            # TMS actually processed the write, then connection timed out
            backend_store[key] = {"reattempt_count": 1}
            raise httpx.ReadTimeout("Response lost")
        # Second call with same key must NOT create a duplicate
        return httpx.Response(200, json=backend_store[key])

    db = FakeDB()
    client = TMSClient(
        api_key="test-key",
        base_url="https://fake.tms",
        db=db,
        transport=httpx.MockTransport(handler),
        base_backoff=0.01,
        max_retries=3,
    )

    res = await client.schedule_reattempt(
        awb="DLV999",
        date="2026-12-25",
        slot="evening",
        conversation_id="conv-999",
    )
    assert res["reattempt_count"] == 1
    assert calls["count"] == 2
    assert seen_keys == ["delhivery-conv-999-DLV999-reattempt-2026-12-25-evening", "delhivery-conv-999-DLV999-reattempt-2026-12-25-evening"]


@pytest.mark.asyncio
async def test_429_respects_retry_after():
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"}, json={"error": "rate_limited"})
        return httpx.Response(200, json={"serviceable": True, "city": "Mumbai"})

    client = TMSClient(
        api_key="test-key",
        base_url="https://fake.tms",
        transport=httpx.MockTransport(handler),
        base_backoff=0.01,
    )
    res = await client.check_pincode("400013")
    assert res["serviceable"] is True
    assert calls["count"] == 2


@pytest.mark.asyncio
async def test_pagination_iter_all_ndr():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        if page == "1":
            return httpx.Response(200, json={"items": [{"awb": "A1"}, {"awb": "A2"}], "next_page": 2})
        return httpx.Response(200, json={"items": [{"awb": "A3"}], "next_page": None})

    client = TMSClient(
        api_key="test-key",
        base_url="https://fake.tms",
        transport=httpx.MockTransport(handler),
    )
    items = await client.iter_all_ndr(status="open", per_page=2)
    assert [x["awb"] for x in items] == ["A1", "A2", "A3"]


@pytest.mark.asyncio
async def test_4xx_raises_without_retry():
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(400, json={"error": "invalid pincode"})

    client = TMSClient(
        api_key="test-key",
        base_url="https://fake.tms",
        transport=httpx.MockTransport(handler),
        max_retries=3,
    )
    with pytest.raises(TMSError) as exc_info:
        await client.check_pincode("00000")
    assert exc_info.value.status_code == 400
    assert calls["count"] == 1
