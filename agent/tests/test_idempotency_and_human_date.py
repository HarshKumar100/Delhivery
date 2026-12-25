from datetime import datetime, timedelta, timezone
import re

import httpx
import pytest

from app.agent_service import (
    _confirmation_prompt,
    _execute_tms_write,
    _success_message,
    handle_customer_message,
    start_conversation,
)
from app.tms_client import TMSClient
from app.validators import contains_iso_date, format_human_date, sanitize_outgoing_reply

IST = timezone(timedelta(hours=5, minutes=30))


class QueryableCollection:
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

    async def find_one(self, query, _proj=None):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return d
        return None

    def find(self, query):
        matched = []
        for d in self.docs:
            ok = True
            for k, v in query.items():
                if isinstance(v, dict) and "$in" in v:
                    if d.get(k) not in v["$in"]:
                        ok = False
                        break
                elif d.get(k) != v:
                    ok = False
                    break
            if ok:
                matched.append(d)
        return matched

    async def update_one(self, query, update):
        doc = await self.find_one(query)
        if not doc:
            return
        for k, v in update.get("$set", {}).items():
            if "." in k:
                parent, child = k.split(".", 1)
                doc.setdefault(parent, {})[child] = v
            else:
                doc[k] = v
        for k, v in update.get("$push", {}).items():
            doc.setdefault(k, []).append(v)


class QueryableDB:
    def __init__(self):
        self.cols = {"conversations": QueryableCollection(), "events": QueryableCollection()}

    def __getitem__(self, name):
        return self.cols[name]


# ---- FIX 1 TESTS: Idempotency Cases A, B, C, D ----


@pytest.mark.asyncio
async def test_case_a_confirm_twice_in_same_conversation_writes_once():
    write_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reattempt"):
            write_calls["count"] += 1
            return httpx.Response(200, json={"status": "scheduled"})
        if request.method == "GET" and "/v1/shipments/" in request.url.path:
            return httpx.Response(200, json={"awb": "DLVA1"})
        return httpx.Response(404)

    db = QueryableDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLVA1",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "boAt",
        "cod_amount": 500,
        "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)
    # Put conversation into awaiting_confirmation with pending reattempt
    await db["conversations"].update_one(
        {"_id": conv_id},
        {"$set": {"state": "awaiting_confirmation", "pending_outcome": {"action": "reattempt", "date": "2026-12-25", "slot": "morning"}}},
    )

    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="haan sahi hai", tms_client=tms)
    assert write_calls["count"] == 1
    assert "2026-" not in r1[0]

    # Second confirmation in same conversation must NOT call TMS again
    r2 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="haan sahi hai", tms_client=tms)
    assert write_calls["count"] == 1
    assert "pehle hi" in r2[0].lower() or "already" in r2[0].lower()


@pytest.mark.asyncio
async def test_case_b_same_awb_new_conversation_same_outcome_skips_second_write():
    write_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reattempt"):
            write_calls["count"] += 1
            return httpx.Response(200, json={"status": "scheduled"})
        if request.method == "GET" and "/v1/shipments/" in request.url.path:
            return httpx.Response(200, json={"awb": "DLVB1"})
        return httpx.Response(404)

    db = QueryableDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLVB1",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Plum",
        "cod_amount": 399,
        "customer": {"name": "Anita", "phone": "9123456789", "preferred_language": "en"},
    }

    conv1, _ = await start_conversation(db=db, ndr=ndr)
    outcome = {"action": "reattempt", "date": "2026-12-25", "slot": "morning"}
    status1, _, skipped1 = await _execute_tms_write(db=db, tms=tms, conv_id=conv1, awb="DLVB1", outcome=outcome)
    await db["conversations"].update_one({"_id": conv1}, {"$set": {"status": status1, "outcome": outcome}})
    assert skipped1 is False
    assert write_calls["count"] == 1

    # New conversation for same AWB and same date+slot -> skipped!
    conv2, _ = await start_conversation(db=db, ndr=ndr)
    status2, _, skipped2 = await _execute_tms_write(db=db, tms=tms, conv_id=conv2, awb="DLVB1", outcome=outcome)
    assert skipped2 is True
    assert status2 == "rescheduled"
    assert write_calls["count"] == 1

    # Different date for same AWB -> genuine change, allowed!
    diff_outcome = {"action": "reattempt", "date": "2026-12-26", "slot": "evening"}
    status3, _, skipped3 = await _execute_tms_write(db=db, tms=tms, conv_id=conv2, awb="DLVB1", outcome=diff_outcome)
    assert skipped3 is False
    assert write_calls["count"] == 2


@pytest.mark.asyncio
async def test_case_c_lost_response_checks_tms_state_and_avoids_duplicate():
    post_calls = {"count": 0}
    seen_keys = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reattempt"):
            post_calls["count"] += 1
            seen_keys.append(request.headers.get("Idempotency-Key"))
            raise httpx.ReadTimeout("Response lost after TMS applied write")
        if request.method == "GET" and "/v1/shipments/DLVC1" in request.url.path:
            # TMS already has the reattempt applied
            return httpx.Response(200, json={"awb": "DLVC1", "reattempt": {"date": "2026-12-25", "slot": "morning"}})
        return httpx.Response(404)

    db = QueryableDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler), base_backoff=0.01)
    res = await tms.schedule_reattempt(awb="DLVC1", date="2026-12-25", slot="morning", conversation_id="c-lost")
    assert res["reattempt"]["date"] == "2026-12-25"
    assert post_calls["count"] == 1
    assert seen_keys == ["delhivery-c-lost-DLVC1-reattempt-2026-12-25-morning"]


# ---- FIX 2 TESTS: Human Date & Slot Language ----


def test_human_date_and_slot_templates_no_iso_no_office_words():
    today = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
    assert format_human_date("2026-12-25", "hinglish", now_ist=today) == "kal, 25 December"
    assert format_human_date("2026-12-25", "hi", now_ist=today) == "कल, 25 दिसंबर"
    assert format_human_date("2026-12-25", "en", now_ist=today) == "tomorrow, 25 December"
    assert format_human_date("2026-12-25", "ta", now_ist=today) == "நாளை, 25 டிசம்பர்"

    outcome = {"action": "reattempt", "date": "2026-12-25", "slot": "morning"}

    hinglish_confirm = _confirmation_prompt(outcome, "hinglish")
    assert not contains_iso_date(hinglish_confirm)
    assert "slot" not in hinglish_confirm.lower()
    assert "re-attempt" not in hinglish_confirm.lower()
    assert "subah" in hinglish_confirm.lower()
    assert "25 december" in hinglish_confirm.lower()

    hi_confirm = _confirmation_prompt(outcome, "hi")
    assert not contains_iso_date(hi_confirm)
    assert not re.search(r"[A-Za-z]", hi_confirm)  # Fully Devanagari except numbers

    en_confirm = _confirmation_prompt(outcome, "en")
    assert not contains_iso_date(en_confirm)
    assert "morning slot" not in en_confirm.lower()
    assert "25 december" in en_confirm.lower()

    success_msg = _success_message(outcome, "hinglish")
    assert not contains_iso_date(success_msg)
    assert "25 december" in success_msg.lower()


def test_outgoing_guard_blocks_iso_date_line1_and_reattempt():
    for bad in (
        "Delivery scheduled for 2026-12-25.",
        "Please share your line1 address.",
        "We will schedule a re-attempt tomorrow morning slot.",
    ):
        safe = sanitize_outgoing_reply(bad, "hinglish")
        assert not contains_iso_date(safe)
        assert "line1" not in safe.lower()
        assert "re-attempt" not in safe.lower()
        assert "slot" not in safe.lower()
