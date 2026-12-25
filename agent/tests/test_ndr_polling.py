import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agent_service import poll_new_ndrs
from app.tms_client import TMSClient
from app.validators import contains_internal_field_names, contains_iso_date, hash_phone, normalize_customer_name


class PollCollection:
    def __init__(self):
        self.docs = []
        self._counter = 1

    async def insert_one(self, doc):
        doc = dict(doc)
        if "_id" not in doc:
            doc["_id"] = f"id-{self._counter}"
            self._counter += 1
        self.docs.append(doc)

        class Res:
            inserted_id = doc["_id"]

        return Res()

    def _matches(self, d, query):
        for k, v in query.items():
            if d.get(k) != v:
                return False
        return True

    async def find_one(self, query, _proj=None):
        for d in self.docs:
            if self._matches(d, query):
                return d
        return None

    def find(self, query):
        return [d for d in self.docs if self._matches(d, query)]

    async def update_one(self, query, update):
        doc = await self.find_one(query)

        class UpdateRes:
            modified_count = 1 if doc else 0

        if not doc:
            return UpdateRes()
        for k, v in update.get("$set", {}).items():
            doc[k] = v
        for k, v in update.get("$push", {}).items():
            doc.setdefault(k, []).append(v)
        return UpdateRes()


class PollDB:
    def __init__(self):
        self.cols = {
            "conversations": PollCollection(),
            "events": PollCollection(),
            "ndr_claims": PollCollection(),
            "poll_state": PollCollection(),
        }

    def __getitem__(self, name):
        return self.cols.setdefault(name, PollCollection())


def make_ndr(
    *,
    awb: str,
    ndr_id: str = "NDR-1",
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    language: str = "hinglish",
    name: str = "Harsh",
    phone: str = "9876543210",
    attempted_at: str | None = None,
):
    if attempted_at is None:
        attempted_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "Wakefit",
        "reason_code": reason_code,
        "courier_remark": "Phone switched off",
        "attempt_no": 1,
        "attempted_at": attempted_at,
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {"name": name, "phone": phone, "preferred_language": language},
        "address": {"line1": "Flat 101", "city": "Pune", "pincode": "411021"},
        "items": [{"sku": "WF-1", "name": "Pillow", "qty": 1}],
    }


@pytest.mark.asyncio
async def test_poll_finds_one_new_ndr_creates_conversation_and_opening_message():
    db = PollDB()
    ndr = make_ndr(awb="DLVPOLL001")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 1
    assert len(db["conversations"].docs) == 1
    conv = db["conversations"].docs[0]
    assert conv["awb"] == "DLVPOLL001"
    assert len(conv["messages"]) == 1
    assert conv["messages"][0]["sender"] == "agent"
    assert conv["reach_time_min"] is not None
    assert conv["reach_time_min"] < 30

    event_types = [e["event_type"] for e in db["events"].docs]
    assert "ndr_picked_up" in event_types
    assert "message_sent" in event_types


@pytest.mark.asyncio
async def test_poll_twice_with_same_ndr_does_not_create_duplicate():
    db = PollDB()
    ndr = make_ndr(awb="DLVPOLL002")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    first = await poll_new_ndrs(db=db, tms=tms, enabled=True)
    second = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert first["created"] == 1
    assert second["created"] == 0
    assert len(db["conversations"].docs) == 1
    assert len(db["conversations"].docs[0]["messages"]) == 1


@pytest.mark.asyncio
async def test_concurrent_polls_create_only_one_conversation():
    db = PollDB()
    ndr = make_ndr(awb="DLVPOLL003")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    res1, res2 = await asyncio.gather(
        poll_new_ndrs(db=db, tms=tms, enabled=True),
        poll_new_ndrs(db=db, tms=tms, enabled=True),
    )

    assert res1["created"] + res2["created"] == 1
    assert len(db["conversations"].docs) == 1


@pytest.mark.asyncio
async def test_poll_paginates_120_ndrs_across_3_pages():
    db = PollDB()
    all_ndrs = [make_ndr(awb=f"DLVPAGE{i:03d}", ndr_id=f"NDR-{i}") for i in range(120)]
    pages_called = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        per_page = int(request.url.params.get("per_page", "50"))
        pages_called.append(page)
        start = (page - 1) * per_page
        chunk = all_ndrs[start : start + per_page]
        next_page = page + 1 if start + per_page < len(all_ndrs) else None
        return httpx.Response(200, json={"items": chunk, "next_page": next_page})

    tms = TMSClient(
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        max_requests_per_minute=0,
    )
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert pages_called == [1, 2, 3]
    assert summary["created"] == 120
    assert len(db["conversations"].docs) == 120


@pytest.mark.asyncio
async def test_poll_retries_500_and_does_not_crash():
    db = PollDB()
    ndr = make_ndr(awb="DLVPOLL500")
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(500, json={"error": "flaky"})
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        base_backoff=0.01,
        max_retries=3,
    )
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert attempts["n"] == 2
    assert summary["created"] == 1
    assert summary["errors"] == 0


@pytest.mark.asyncio
async def test_poll_respects_rate_limit(monkeypatch):
    db = PollDB()
    ndr = make_ndr(awb="DLVPOLLRATE")
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("app.tms_client.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        max_requests_per_minute=2,
    )
    # Pre-fill 2 recent timestamps so the 3rd call must wait
    await tms._throttle()
    await tms._throttle()
    await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert len(slept) >= 1
    assert slept[0] > 0


@pytest.mark.asyncio
async def test_poll_skips_message_for_previously_opted_out_customer():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVOLDOPT",
            "customer_name": "Harsh",
            "customer_name_norm": normalize_customer_name("Harsh"),
            "masked_phone": "******3210",
            "phone_hash": hash_phone("9876543210"),
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )
    ndr = make_ndr(awb="DLVNEWOPT", phone="9876543210")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 0
    new_conv = await db["conversations"].find_one({"awb": "DLVNEWOPT"})
    assert new_conv is not None
    assert new_conv["status"] == "opted_out"
    assert new_conv["opted_out"] is True
    assert new_conv["messages"] == []


@pytest.mark.asyncio
async def test_poll_does_not_reopen_already_resolved_conversation():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVRES001",
            "status": "rescheduled",
            "opted_out": False,
            "messages": [{"sender": "agent", "text": "Done"}],
        }
    )
    ndr = make_ndr(awb="DLVRES001")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 0
    conv = await db["conversations"].find_one({"awb": "DLVRES001"})
    assert conv["status"] == "rescheduled"
    assert len(conv["messages"]) == 1


@pytest.mark.asyncio
async def test_poll_opening_message_is_clean_and_matches_reason_and_language():
    db = PollDB()
    ndrs = [
        make_ndr(awb="DLVMSG1", ndr_id="N1", reason_code="ADDRESS_ISSUE", language="hinglish"),
        make_ndr(awb="DLVMSG2", ndr_id="N2", reason_code="CUSTOMER_NOT_REACHABLE", language="en"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": ndrs, "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    await poll_new_ndrs(db=db, tms=tms, enabled=True)

    c1 = await db["conversations"].find_one({"awb": "DLVMSG1"})
    c2 = await db["conversations"].find_one({"awb": "DLVMSG2"})
    m1 = c1["messages"][0]["text"]
    m2 = c2["messages"][0]["text"]

    for msg in (m1, m2):
        assert not contains_internal_field_names(msg)
        assert not contains_iso_date(msg)
        assert "awb" not in msg.lower()
        assert "slot" not in msg.lower()
        assert "re-attempt" not in msg.lower()

    assert "address" in m1.lower()
    assert "deliver" in m2.lower()


@pytest.mark.asyncio
async def test_poll_disabled_by_flag_makes_no_tms_calls():
    db = PollDB()
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, json={"items": [], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=False)

    assert called["n"] == 0
    assert summary["created"] == 0


@pytest.mark.asyncio
async def test_poll_catches_new_order_on_last_page_and_page_1():
    db = PollDB()
    # Pretend previous poll reached resume_page=5
    await db["poll_state"].insert_one({"_id": "tms_ndr_poll", "resume_page": 5})

    newest_first_p1 = make_ndr(awb="DLVP1NEW", ndr_id="N-P1")
    oldest_last_p5 = make_ndr(awb="DLVP5NEW", ndr_id="N-P5")
    pages_called = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        pages_called.append(page)
        if page == 1:
            return httpx.Response(200, json={"data": [newest_first_p1], "next_page": 2})
        if page == 5:
            return httpx.Response(200, json={"data": [oldest_last_p5], "next_page": None})
        return httpx.Response(200, json={"data": [], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert pages_called == [1, 5]
    assert summary["created"] == 2
    assert await db["conversations"].find_one({"awb": "DLVP1NEW"}) is not None
    assert await db["conversations"].find_one({"awb": "DLVP5NEW"}) is not None


@pytest.mark.asyncio
async def test_poll_advances_when_page_fills_and_new_page_is_created():
    db = PollDB()
    await db["poll_state"].insert_one({"_id": "tms_ndr_poll", "resume_page": 41})

    p41_items = [make_ndr(awb=f"DLVE4711{i:05d}", ndr_id=f"S-{i}") for i in range(50)]
    p42_new = make_ndr(awb="DLVS_PAGE42_NEW", ndr_id="N-42")

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            return httpx.Response(200, json={"data": p41_items, "next_page": 2})
        if page == 41:
            return httpx.Response(200, json={"data": p41_items, "next_page": 42})
        if page == 42:
            return httpx.Response(200, json={"data": [p42_new], "next_page": None})
        return httpx.Response(200, json={"data": [], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 1
    assert await db["conversations"].find_one({"awb": "DLVS_PAGE42_NEW"}) is not None
    state = await db["poll_state"].find_one({"_id": "tms_ndr_poll"})
    assert state["resume_page"] == 42


@pytest.mark.asyncio
async def test_poll_skips_seeded_sample_orders_so_ops_is_not_flooded():
    db = PollDB()
    sample1 = make_ndr(awb="DLVE471100001", ndr_id="S-1")
    sample2 = make_ndr(awb="DLVSAMPLE0002", ndr_id="S-2")
    real_new = make_ndr(awb="DLVS_REAL_001", ndr_id="R-1")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [sample1, sample2, real_new], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 1
    assert len(db["conversations"].docs) == 1
    assert db["conversations"].docs[0]["awb"] == "DLVS_REAL_001"


@pytest.mark.asyncio
async def test_poll_after_restart_resumes_from_db_and_creates_no_duplicates():
    db = PollDB()
    ndr = make_ndr(awb="DLVS_RESTART_1", ndr_id="R-RESTART")

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        if page in (1, 41):
            return httpx.Response(200, json={"data": [ndr], "next_page": None})
        return httpx.Response(200, json={"data": [], "next_page": None})

    # First run before restart
    tms1 = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    await db["poll_state"].insert_one({"_id": "tms_ndr_poll", "resume_page": 41})
    s1 = await poll_new_ndrs(db=db, tms=tms1, enabled=True)

    # Simulated server restart: brand new TMSClient instance, same MongoDB
    tms2 = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    s2 = await poll_new_ndrs(db=db, tms=tms2, enabled=True)

    assert s1["created"] == 1
    assert s2["created"] == 0
    assert len(db["conversations"].docs) == 1
