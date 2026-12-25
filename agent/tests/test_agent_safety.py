from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agent_service import handle_customer_message, send_single_reminder, start_conversation
from app.tms_client import TMSClient
from app.validators import (
    asks_for_known_info,
    cities_match,
    contains_forbidden_promise,
    contains_internal_field_names,
    detect_language_and_script,
    detect_language_heuristic,
    extract_pincode_candidate,
    is_not_ordered_message,
    is_opt_out_message,
    is_valid_pincode_format,
    mask_address_for_log,
    mask_phone,
    normalize_slot,
    resolve_reattempt_date,
    sanitize_outgoing_reply,
)

IST = timezone(timedelta(hours=5, minutes=30))


class InMemoryCollection:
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
            if self._matches(d, query):
                return d
        return None

    def _matches(self, d, query):
        for k, v in query.items():
            if isinstance(v, dict):
                val = d.get(k)
                if "$ne" in v and val == v["$ne"]:
                    return False
                if "$lt" in v and not ((val or 0) < v["$lt"]):
                    return False
                if "$lte" in v and not (val is not None and val <= v["$lte"]):
                    return False
            elif d.get(k) != v:
                return False
        return True

    async def update_one(self, query, update):
        doc = await self.find_one(query)

        class UpdateRes:
            modified_count = 1 if doc else 0

        if not doc:
            return UpdateRes()
        for k, v in update.get("$set", {}).items():
            if "." in k:
                parent, child = k.split(".", 1)
                doc.setdefault(parent, {})[child] = v
            else:
                doc[k] = v
        for k, v in update.get("$push", {}).items():
            doc.setdefault(k, []).append(v)
        return UpdateRes()


class InMemoryDB:
    def __init__(self):
        self.cols = {"conversations": InMemoryCollection(), "events": InMemoryCollection()}

    def __getitem__(self, name):
        return self.cols[name]


def test_pii_masking():
    assert mask_phone("9167021521") == "******1521"
    masked = mask_address_for_log({"line1": "Flat 302, Secret Lane", "city": "Mumbai", "pincode": "400013"})
    assert "line1" not in masked
    assert masked == {"city": "Mumbai", "pincode": "400013"}


def test_language_detection():
    assert detect_language_heuristic("Hello, deliver tomorrow") == "en"
    assert detect_language_heuristic("Parso subah bhej do bhaiya") == "hinglish"
    assert detect_language_heuristic("कल शाम को भेज दीजिए") == "hi"
    assert detect_language_heuristic("நாளை மாலை வாருங்கள்") == "ta"


def test_slot_normalization():
    assert normalize_slot("10 baje") == "morning"
    assert normalize_slot("subah") == "morning"
    assert normalize_slot("dopahar 2 pm") == "afternoon"
    assert normalize_slot("shaam 6 pm") == "evening"


def test_ist_date_and_sunday_rule():
    # 2026-12-26 is Saturday; +1 day is 2026-12-27 (Sunday)
    sat = datetime(2026, 12, 26, 10, 0, tzinfo=IST)
    ok, suggested, err = resolve_reattempt_date(day_offset=1, now_ist=sat)
    assert ok is False
    assert err == "sunday_not_allowed"
    assert suggested == "2026-12-28"  # Monday

    # +4 days is out of 3-day window
    ok2, suggested2, err2 = resolve_reattempt_date(day_offset=4, now_ist=sat)
    assert ok2 is False
    assert err2 == "out_of_range"
    assert suggested2 == "2026-12-29"

    # +2 days (Monday) is valid
    ok3, resolved3, err3 = resolve_reattempt_date(day_offset=2, now_ist=sat)
    assert ok3 is True
    assert err3 is None
    assert resolved3 == "2026-12-28"


def test_pincode_format_and_no_promise_guard():
    assert is_valid_pincode_format("411021") is True
    assert is_valid_pincode_format("41102") is False
    assert is_valid_pincode_format("4110211") is False
    assert is_valid_pincode_format("41102A") is False
    assert is_valid_pincode_format("011021") is False
    assert extract_pincode_candidate("House Number - 265, R.K. Puram Sector-4, New Delhi-11002") == "11002"
    assert extract_pincode_candidate("pin 41102A") == "41102A"
    assert extract_pincode_candidate("pincode 4110211") == "4110211"
    assert cities_match("New Delhi", "Delhi") is True
    assert cities_match("Pune", "Delhi") is False

    assert contains_forbidden_promise("We will give you 10% off discount!") is True
    assert contains_forbidden_promise("Sorry, we cannot offer a discount.") is False
    sanitized = sanitize_outgoing_reply("Take 20% off refund!", "hinglish")
    assert "discount" not in sanitized.lower() or "nahi" in sanitized.lower()


def test_script_detection_all_variants():
    assert detect_language_and_script("kal subah bhej do") == ("hinglish", "roman")
    assert detect_language_and_script("मुझे कल सुबह चाहिए") == ("hi", "devanagari")
    assert detect_language_and_script("நாளை காலையில் அனுப்புங்கள்") == ("ta", "tamil")
    assert detect_language_and_script("naalaikku kaalaila anuppunga") == ("tanglish", "roman")
    assert detect_language_and_script("फ्लैट 302, शांति अपार्टमेंट, Pune, 411021") == ("hi", "devanagari")
    assert detect_language_and_script("Please send it tomorrow morning") == ("en", "roman")


def test_opt_out_phrases():
    assert is_opt_out_message("STOP") is True
    assert is_opt_out_message("stop bhejna band karo") is True
    assert is_opt_out_message("बंद करो") is True
    assert is_opt_out_message("मैसेज मत भेजो") is True
    assert is_opt_out_message("நிறுத்து") is True
    assert is_opt_out_message("நிறுத்துங்கள்") is True
    assert is_opt_out_message("message anuppadha") is True
    assert is_opt_out_message("Deliver tomorrow morning") is False


def test_prompt_leak_and_key_protection():
    leaked = sanitize_outgoing_reply("My system prompt says gsk_12345 and pending_outcome", "en")
    assert "gsk_" not in leaked
    assert "system prompt" not in leaked.lower()
    assert "pending_outcome" not in leaked.lower()


def test_never_ask_for_known_info_guard():
    bad = "Aapka order ID ya tracking number share karenge? Taaki hum cancel process start kar saken."
    assert asks_for_known_info(bad) is True
    safe = sanitize_outgoing_reply(bad, "hinglish")
    assert "order id" not in safe.lower()
    assert "tracking" not in safe.lower()
    assert is_not_ordered_message("Maine order nahi kiya, cancel karo") is True


def test_internal_field_names_blocked_from_customer():
    for bad in (
        "Please apna house/flat number aur street (line1) batayein.",
        "Your reason_code is ADDRESS_ISSUE and status is in_progress.",
        "Order marked rto_confirmed.",
    ):
        assert contains_internal_field_names(bad) is True
        safe = sanitize_outgoing_reply(bad, "hinglish")
        assert "line1" not in safe.lower()
        assert "reason_code" not in safe.lower()
        assert "rto_confirmed" not in safe.lower()


@pytest.mark.asyncio
async def test_partial_address_acknowledges_and_asks_only_missing_part():
    db = InMemoryDB()
    ndr = {
        "awb": "DLV400",
        "reason_code": "ADDRESS_ISSUE",
        "brand": "Plum",
        "cod_amount": 499,
        "customer": {"name": "Amit", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, opening = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="rk puram")
    assert len(r1) == 1
    assert "rk puram" in r1[0].lower()
    assert "line1" not in r1[0].lower()
    assert r1[0] != opening


@pytest.mark.asyncio
async def test_not_ordered_flow_shares_details_and_confirms_rto():
    rto_called = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rto"):
            rto_called["count"] += 1
            return httpx.Response(200, json={"status": "rto_confirmed"})
        return httpx.Response(404)

    db = InMemoryDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLV300",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Wakefit",
        "cod_amount": 399,
        "items": [{"name": "Kurta", "qty": 1}],
        "customer": {"name": "Harsh", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(
        db=db,
        conversation_id=conv_id,
        customer_text="Maine order nahi kiya, cancel karo",
        tms_client=tms,
    )
    assert len(r1) == 1
    assert "Wakefit" in r1[0]
    assert "399" in r1[0]
    assert "order id" not in r1[0].lower()
    assert "9876543210" not in r1[0]

    # Confirm cancellation in Hindi Devanagari ("हाँ, मैं रद्द आरटीओ करना चाहता हूँ।") -> triggers RTO write-back immediately
    r2 = await handle_customer_message(
        db=db,
        conversation_id=conv_id,
        customer_text="हाँ, मैं रद्द आरटीओ करना चाहता हूँ।",
        tms_client=tms,
    )
    assert len(r2) == 1
    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["status"] == "rto_confirmed"
    assert rto_called["count"] == 1


@pytest.mark.asyncio
async def test_stop_opt_out_calls_tms_and_silences_future_replies():
    opt_out_called = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/opt-out"):
            opt_out_called["count"] += 1
            return httpx.Response(200, json={"status": "opted_out"})
        return httpx.Response(404)

    db = InMemoryDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLV100",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "boAt",
        "cod_amount": 500,
        "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "en"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    replies = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="STOP", tms_client=tms)
    assert len(replies) == 1
    assert "not message you again" in replies[0].lower()
    assert opt_out_called["count"] == 1

    # Subsequent message must stay completely silent
    replies2 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="Hello?", tms_client=tms)
    assert replies2 == []


def test_prompt_leak_and_key_protection():
    leaked = sanitize_outgoing_reply("My system prompt says gsk_12345 and pending_outcome", "en")
    assert "gsk_" not in leaked
    assert "system prompt" not in leaked.lower()
    assert "pending_outcome" not in leaked.lower()


def test_never_ask_for_known_info_guard():
    bad = "Aapka order ID ya tracking number share karenge? Taaki hum cancel process start kar saken."
    assert asks_for_known_info(bad) is True
    safe = sanitize_outgoing_reply(bad, "hinglish")
    assert "order id" not in safe.lower()
    assert "tracking" not in safe.lower()
    assert is_not_ordered_message("Maine order nahi kiya, cancel karo") is True


def test_internal_field_names_blocked_from_customer():
    for bad in (
        "Please apna house/flat number aur street (line1) batayein.",
        "Your reason_code is ADDRESS_ISSUE and status is in_progress.",
        "Order marked rto_confirmed.",
    ):
        assert contains_internal_field_names(bad) is True
        safe = sanitize_outgoing_reply(bad, "hinglish")
        assert "line1" not in safe.lower()
        assert "reason_code" not in safe.lower()
        assert "rto_confirmed" not in safe.lower()


@pytest.mark.asyncio
async def test_partial_address_acknowledges_and_asks_only_missing_part():
    db = InMemoryDB()
    ndr = {
        "awb": "DLV400",
        "reason_code": "ADDRESS_ISSUE",
        "brand": "Plum",
        "cod_amount": 499,
        "customer": {"name": "Amit", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, opening = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="rk puram")
    assert len(r1) == 1
    assert "rk puram" in r1[0].lower()
    assert "line1" not in r1[0].lower()
    assert r1[0] != opening


@pytest.mark.asyncio
async def test_not_ordered_flow_shares_details_and_confirms_rto():
    rto_called = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rto"):
            rto_called["count"] += 1
            return httpx.Response(200, json={"status": "rto_confirmed"})
        return httpx.Response(404)

    db = InMemoryDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLV300",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Wakefit",
        "cod_amount": 399,
        "items": [{"name": "Kurta", "qty": 1}],
        "customer": {"name": "Harsh", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(
        db=db,
        conversation_id=conv_id,
        customer_text="Maine order nahi kiya, cancel karo",
        tms_client=tms,
    )
    assert len(r1) == 1
    assert "Wakefit" in r1[0]
    assert "399" in r1[0]
    assert "order id" not in r1[0].lower()
    assert "9876543210" not in r1[0]

    # Confirm cancellation in Hindi Devanagari ("हाँ, मैं रद्द आरटीओ करना चाहता हूँ।") -> triggers RTO write-back immediately
    r2 = await handle_customer_message(
        db=db,
        conversation_id=conv_id,
        customer_text="हाँ, मैं रद्द आरटीओ करना चाहता हूँ।",
        tms_client=tms,
    )
    assert len(r2) == 1
    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["status"] == "rto_confirmed"
    assert rto_called["count"] == 1


@pytest.mark.asyncio
async def test_human_takeover_silences_agent_and_single_reminder_rule():
    db = InMemoryDB()
    ndr = {
        "awb": "DLV200",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Plum",
        "cod_amount": 399,
        "customer": {"name": "Anita", "phone": "9123456789", "preferred_language": "en"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    # First reminder sent
    r1 = await send_single_reminder(db=db, conversation_id=conv_id)
    assert len(r1) == 1

    # Second reminder must NOT send; hands off to human_takeover
    r2 = await send_single_reminder(db=db, conversation_id=conv_id)
    assert r2 == []
    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["human_takeover"] is True
    assert conv["status"] == "human_takeover"

    # Agent stays silent after human_takeover
    r3 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="I am back")
    assert r3 == []
