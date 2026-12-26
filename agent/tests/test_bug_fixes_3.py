import re
import httpx
import pytest
from fastapi import HTTPException

from app import main as main_module
from app.agent_service import handle_customer_message, opening_message_for_ndr, start_conversation
from app.tms_client import TMSClient
from app.validators import contains_internal_field_names, contains_iso_date
from tests.test_idempotency_and_human_date import QueryableDB


def test_opening_messages_clean_across_all_reasons_and_languages():
    reasons = ["ADDRESS_ISSUE", "CUSTOMER_NOT_REACHABLE", "CUSTOMER_REFUSED", "COD_NOT_READY"]
    languages = ["hinglish", "hi", "en", "ta", "tanglish"]

    for reason in reasons:
        for lang in languages:
            ndr = {
                "awb": "DLVTEST123",
                "reason_code": reason,
                "brand": "boAt",
                "cod_amount": 499,
                "customer": {"name": "Harsh"},
            }
            msg = opening_message_for_ndr(ndr, lang)
            assert not contains_iso_date(msg), f"ISO date in {lang}/{reason}: {msg}"
            assert not contains_internal_field_names(msg), f"Office word in {lang}/{reason}: {msg}"
            assert "DLVTEST123" not in msg, f"AWB leaked in {lang}/{reason}: {msg}"


@pytest.mark.asyncio
async def test_address_issue_accepts_capital_kal_subah_bhej_do_and_reschedules(monkeypatch):
    from datetime import datetime
    from app import agent_service
    from app.validators import IST, resolve_reattempt_date as orig_resolve

    monkeypatch.setattr(
        agent_service,
        "resolve_reattempt_date",
        lambda **kw: orig_resolve(**{**kw, "now_ist": datetime(2026, 12, 29, 10, 0, tzinfo=IST)}),
    )
    writes = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reattempt"):
            writes.append(request.url.path)
            return httpx.Response(200, json={"status": "scheduled"})
        if request.method == "GET":
            return httpx.Response(200, json={"awb": "DLVKAL1"})
        return httpx.Response(404)

    db = QueryableDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLVKAL1",
        "reason_code": "ADDRESS_ISSUE",
        "brand": "Wakefit",
        "cod_amount": 399,
        "customer": {"name": "Harsh", "phone": "9876543210", "preferred_language": "en"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    # Order language was 'en', customer writes Hinglish with capital K -> reply must be Hinglish confirm
    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="Kal subah bhej do", tms_client=tms)
    assert len(r1) == 1
    assert "subah" in r1[0].lower()
    assert "sahi hai" in r1[0].lower()
    assert not contains_iso_date(r1[0])

    r2 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="Haan sahi hai", tms_client=tms)
    assert len(r2) == 1
    assert len(writes) == 1
    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["status"] == "rescheduled"
    assert conv["language"] == "hinglish"


@pytest.mark.asyncio
async def test_clock_time_10_baje_and_night_11_baje(monkeypatch):
    from datetime import datetime
    from app import agent_service
    from app.validators import IST, resolve_reattempt_date as orig_resolve

    monkeypatch.setattr(
        agent_service,
        "resolve_reattempt_date",
        lambda **kw: orig_resolve(**{**kw, "now_ist": datetime(2026, 12, 29, 10, 0, tzinfo=IST)}),
    )
    writes = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reattempt"):
            writes.append(request.url.path)
            return httpx.Response(200, json={"status": "scheduled"})
        return httpx.Response(200, json={"awb": "DLVCLK1"})

    db = QueryableDB()
    tms = TMSClient(api_key="k", base_url="https://fake.tms", db=db, transport=httpx.MockTransport(handler))
    ndr = {
        "awb": "DLVCLK1",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "Plum",
        "cod_amount": 299,
        "customer": {"name": "Aman", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="kal 10 baje bhej do", tms_client=tms)
    assert "subah" in r1[0].lower()
    assert "10 baje ke aas paas" in r1[0].lower()

    # Night request on fresh conversation must be politely refused with zero TMS writes
    conv_id2, _ = await start_conversation(db=db, ndr={**ndr, "awb": "DLVNIGHT1"})
    r_night = await handle_customer_message(db=db, conversation_id=conv_id2, customer_text="kal raat 11 baje", tms_client=tms)
    assert "raat" in r_night[0].lower() or "night" in r_night[0].lower()
    assert len(writes) == 0


@pytest.mark.asyncio
async def test_fallback_never_repeats_identical_text_twice():
    db = QueryableDB()
    ndr = {
        "awb": "DLVREP1",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "boAt",
        "cod_amount": 500,
        "customer": {"name": "Rohan", "phone": "9876543210", "preferred_language": "hinglish"},
    }
    conv_id, _ = await start_conversation(db=db, ndr=ndr)

    r1 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="haan")
    r2 = await handle_customer_message(db=db, conversation_id=conv_id, customer_text="haan")
    assert r1[0] != r2[0]


@pytest.mark.asyncio
async def test_fetch_ndr_for_awb_never_returns_wrong_awb():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            # Simulate TMS returning another AWB when queried AWB is missing
            return httpx.Response(200, json={"items": [{"awb": "DLV_OTHER_CUSTOMER"}]})
        return httpx.Response(404, json={"error": "not found"})

    tms = TMSClient(api_key="k", base_url="https://fake.tms", transport=httpx.MockTransport(handler))
    with pytest.raises(Exception):
        await main_module._fetch_ndr_for_awb(tms, "DLV_REQUESTED_MISSING")
