from datetime import datetime, timezone

import httpx
import pytest

from app.tms_client import TMSClient
from app.voice_state_machine import handle_voice_turn
from tests.test_agent_safety import InMemoryDB


def _mock_tms(db):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/pincodes/411038":
            return httpx.Response(200, json={"pincode": "411038", "serviceable": True, "city": "Pune"})
        if path == "/v1/pincodes/999999":
            return httpx.Response(200, json={"pincode": "999999", "serviceable": False, "city": ""})
        if path.startswith("/v1/shipments/") and request.method == "GET":
            return httpx.Response(200, json={"awb": "DLVSM01", "status": "NDR"})
        if path.startswith("/v1/shipments/"):
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    return TMSClient(api_key="k", db=db, transport=httpx.MockTransport(handler))


def _make_conv(awb="DLVSM01"):
    return {
        "_id": f"id-{awb}",
        "awb": awb,
        "status": "in_progress",
        "cod_amount": 399,
        "customer_name": "Aarav",
        "brand": "Wakefit",
        "messages": [],
    }


@pytest.mark.asyncio
async def test_voice_sm_a_reschedule_flow():
    db = InMemoryDB()
    tms = _mock_tms(db)
    conv = _make_conv("DLVSM_A")
    await db["conversations"].insert_one(conv)

    # 1. Customer gives date only -> must ask slot, NOT hang up
    r1, term1, _ = await handle_voice_turn(db=db, conv=conv, speech_result="parso deliver kar dena", tms_client=tms)
    assert not term1
    assert "सुबह" in r1 and "शाम" in r1
    conv = db["conversations"].docs[0]

    # 2. Customer gives slot -> must ask summary confirm, NOT hang up
    r2, term2, _ = await handle_voice_turn(db=db, conv=conv, speech_result="subah", tms_client=tms)
    assert not term2
    assert "सही है" in r2
    conv = db["conversations"].docs[0]

    # 3. Explicit confirmation -> rescheduled + hangup
    r3, term3, _ = await handle_voice_turn(db=db, conv=conv, speech_result="haan", tms_client=tms)
    assert term3 is True
    conv = db["conversations"].docs[0]
    assert conv["status"] == "rescheduled"
    assert conv["voice_state"]["final_confirmed"] is True


@pytest.mark.asyncio
async def test_voice_sm_b_address_flow():
    db = InMemoryDB()
    tms = _mock_tms(db)
    conv = _make_conv("DLVSM_B")
    await db["conversations"].insert_one(conv)

    steps = [
        ("pate mein badlaav hai", False, "घर नंबर"),
        ("Flat 402 Sai Residency", False, "एरिया"),
        ("Kothrud, Pune", False, "पिनकोड"),
        ("411038", False, "4 1 1 0 3 8"),
        ("haan", False, "पूरा पता सही है"),
        ("haan", False, "किस दिन"),
        ("parso", False, "सुबह"),
        ("shaam", False, "क्या यह सब सही है"),
        ("haan", True, "कन्फर्म"),
    ]
    for speech, exp_term, expected_substr in steps:
        conv = db["conversations"].docs[0]
        reply, term, _ = await handle_voice_turn(db=db, conv=conv, speech_result=speech, tms_client=tms)
        assert term is exp_term, f"At '{speech}', expected term={exp_term}, got {term} with reply={reply}"
        assert expected_substr in reply, f"At '{speech}', expected '{expected_substr}' in '{reply}'"

    conv = db["conversations"].docs[0]
    assert conv["status"] == "address_updated"
    assert conv["voice_state"]["pincode"] == "411038"
    assert conv["voice_state"]["slot"] == "evening"
    assert conv["voice_state"]["address_confirmed"] is True
    assert conv["voice_state"]["final_confirmed"] is True


@pytest.mark.asyncio
async def test_voice_sm_c_bad_and_unserviceable_pincode():
    db = InMemoryDB()
    tms = _mock_tms(db)
    conv = _make_conv("DLVSM_C")
    await db["conversations"].insert_one(conv)

    for speech in ("pate mein badlaav hai", "Flat 10", "Baner Pune"):
        conv = db["conversations"].docs[0]
        await handle_voice_turn(db=db, conv=conv, speech_result=speech, tms_client=tms)

    # Short pincode 1234 -> rejected politely
    conv = db["conversations"].docs[0]
    r_bad, t_bad, _ = await handle_voice_turn(db=db, conv=conv, speech_result="1234", tms_client=tms)
    assert not t_bad
    assert "6" in r_bad

    # Unserviceable pincode 999999 -> rejected politely
    conv = db["conversations"].docs[0]
    r_unsvc, t_unsvc, _ = await handle_voice_turn(db=db, conv=conv, speech_result="999999", tms_client=tms)
    assert not t_unsvc
    assert "999999" in r_unsvc
    assert db["conversations"].docs[0]["voice_state"]["pincode"] == ""


@pytest.mark.asyncio
async def test_voice_sm_d_sunday_refused_and_offers_parso():
    db = InMemoryDB()
    tms = _mock_tms(db)
    conv = _make_conv("DLVSM_D")
    await db["conversations"].insert_one(conv)

    # 2026-12-26 is Saturday, so "kal" is Sunday 2026-12-27
    r1, t1, _ = await handle_voice_turn(db=db, conv=conv, speech_result="kal delivery kar do", tms_client=tms)
    assert not t1
    assert "रविवार" in r1

    # Customer accepts parso -> asks slot
    conv = db["conversations"].docs[0]
    r2, t2, _ = await handle_voice_turn(db=db, conv=conv, speech_result="haan", tms_client=tms)
    assert not t2
    assert "सुबह" in r2 and "शाम" in r2

    # Customer picks slot -> summary confirm
    conv = db["conversations"].docs[0]
    r3, t3, _ = await handle_voice_turn(db=db, conv=conv, speech_result="subah", tms_client=tms)
    assert not t3
    assert "सही है" in r3

    # Customer confirms -> rescheduled + hangup
    conv = db["conversations"].docs[0]
    r4, t4, _ = await handle_voice_turn(db=db, conv=conv, speech_result="haan", tms_client=tms)
    assert t4 is True
    assert db["conversations"].docs[0]["status"] == "rescheduled"
