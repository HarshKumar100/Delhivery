import logging
from datetime import datetime, timezone

import httpx
import pytest

from app.agent_service import handle_customer_message, poll_new_ndrs
from app.tms_client import TMSClient
from app.validators import (
    hash_phone,
    legacy_unsalted_phone_hash,
    normalize_customer_name,
    redact_pii_for_llm,
)
from tests.test_ndr_polling import PollDB, make_ndr
from tests.test_reminder import ReminderDB


class PrivacyTMS:
    def __init__(self, serviceable: bool = True):
        self.serviceable = serviceable
        self.calls = []

    async def check_pincode(self, pincode: str):
        self.calls.append(("pincode", pincode, {}))
        return {"valid": True, "serviceable": self.serviceable}

    async def update_address(self, **kwargs):
        self.calls.append(("address", kwargs.get("awb"), kwargs))
        return {"status": "ok"}

    async def get_shipment(self, awb: str):
        return {"awb": awb, "status": "ndr"}


def _mock_groq(monkeypatch, *, intent="address_update", reply="Ok"):
    captured_calls = []

    class FakeCompletions:
        async def create(self, **kwargs):
            captured_calls.append(kwargs["messages"])

            class Msg:
                content = (
                    f'{{"language":"hinglish","intent":"{intent}",'
                    f'"date":null,"slot":null,"line1":null,"landmark":null,'
                    f'"city":null,"pincode":null,"reply":"{reply}"}}'
                )

            class Choice:
                message = Msg()

            class Resp:
                choices = [Choice()]

            return Resp()

    class FakeChat:
        completions = FakeCompletions()

    class FakeGroq:
        chat = FakeChat()

    monkeypatch.setattr("app.agent_service._get_groq_client", lambda: FakeGroq())
    return captured_calls


@pytest.mark.asyncio
async def test_groq_never_receives_address_phone_name_awb_or_history_address(monkeypatch, caplog):
    captured = _mock_groq(monkeypatch, intent="address_update")
    db = ReminderDB()
    tms = PrivacyTMS(serviceable=True)

    res = await db["conversations"].insert_one(
        {
            "awb": "DLVPRIVACY01",
            "customer_name": "Priya Sharma",
            "failure_reason": "ADDRESS_ISSUE",
            "language": "hinglish",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "state": "awaiting_customer",
            "pending_outcome": None,
            "messages": [
                {
                    "sender": "customer",
                    "text": "Earlier I lived at Flat 101, Sunshine Towers, near Metro Station, Pune, 411021",
                    "time": datetime.now(timezone.utc),
                },
                {
                    "sender": "agent",
                    "text": "Namaste Priya, aaj aapke Wakefit order (DLVPRIVACY01) deliver nahi ho paya.",
                    "time": datetime.now(timezone.utc),
                },
            ],
            "created_at": datetime.now(timezone.utc),
        }
    )

    with caplog.at_level(logging.DEBUG):
        replies = await handle_customer_message(
            db=db,
            conversation_id=res.inserted_id,
            customer_text="Flat 302, Shanti Apartments, near SBI ATM, Pune, 411021, mera number 9876543210 hai",
            tms_client=tms,
        )

    assert len(captured) >= 1
    payload_str = str(captured[0])
    # Groq must NOT see flat, building, landmark, full phone, name, AWB, or old history address
    for forbidden in (
        "Flat 302",
        "Shanti Apartments",
        "SBI ATM",
        "Flat 101",
        "Sunshine Towers",
        "Metro Station",
        "9876543210",
        "Priya",
        "Sharma",
        "DLVPRIVACY01",
    ):
        assert forbidden not in payload_str, f"Leaked {forbidden} to Groq!"

    # Customer DOES see full confirmation address built by Python
    assert "Flat 302, Shanti Apartments" in replies[0]
    assert "SBI ATM" in replies[0]
    assert "411021" in replies[0]

    # Confirming saves full address to TMS, and next Groq call (if any) still doesn't leak PendingOutcome address
    replies2 = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="haan sahi hai",
        tms_client=tms,
    )
    assert len(tms.calls) >= 2  # pincode check + address write
    addr_call = [c for c in tms.calls if c[0] == "address"][0]
    assert "Flat 302" in addr_call[2]["line1"]
    assert "SBI ATM" in addr_call[2]["landmark"]
    assert addr_call[2]["pincode"] == "411021"
    assert any("update" in r.lower() or "ho gaya" in r.lower() for r in replies2)

    # Logs must never contain full phone or flat/building
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "9876543210" not in msg
        assert "Shanti Apartments" not in msg


@pytest.mark.asyncio
async def test_partial_address_city_mismatch_and_bad_pincode_in_python(monkeypatch):
    _mock_groq(monkeypatch, intent="address_update")
    db = ReminderDB()
    tms = PrivacyTMS(serviceable=True)
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVADDRCHK1",
            "customer_name": "Rohan",
            "failure_reason": "ADDRESS_ISSUE",
            "language": "hinglish",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "state": "awaiting_customer",
            "pending_outcome": None,
            "messages": [],
            "created_at": datetime.now(timezone.utc),
        }
    )

    # 1. Partial address -> asks for missing part
    r1 = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="Flat 302, Shanti Apartments",
        tms_client=tms,
    )
    assert "landmark" in r1[0].lower() or "pincode" in r1[0].lower()

    # 2. Invalid 5-digit pincode -> rejected
    r2 = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="near SBI ATM, Pune, 41102",
        tms_client=tms,
    )
    assert "6" in r2[0]

    # 3. City/pincode mismatch (Pune + 110001 Delhi) -> asks confirmation
    r3 = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="Pune, 110001",
        tms_client=tms,
    )
    assert "pune" in r3[0].lower() and "delhi" in r3[0].lower()


def test_redact_pii_example_format():
    raw = "Flat 302, Shanti Apartments, near SBI ATM, Pune, 411021, mera number 9876543210 hai"
    sanitized = redact_pii_for_llm(raw)
    assert "Flat 302" not in sanitized
    assert "Shanti Apartments" not in sanitized
    assert "SBI ATM" not in sanitized
    assert "9876543210" not in sanitized
    assert "[PHONE]" in sanitized
    assert "[ADDRESS]" in sanitized


def test_phone_hash_requires_secret_and_never_uses_unsalted_fallback():
    with pytest.raises(ValueError):
        hash_phone("9876543210", secret="")
    with pytest.raises(ValueError):
        hash_phone("9876543210", secret="change-me-to-a-random-secret")

    salted = hash_phone("9876543210", secret="my-real-secret")
    unsalted = legacy_unsalted_phone_hash("9876543210")
    assert salted != unsalted
    assert len(salted) == 64


@pytest.mark.asyncio
async def test_legacy_unsalted_optout_is_still_blocked_and_migrated():
    db = PollDB()
    legacy_h = legacy_unsalted_phone_hash("9811111521")
    old_res = await db["conversations"].insert_one(
        {
            "awb": "DLV_LEGACY_OPT",
            "customer_name": "Ananya Verma",
            "customer_name_norm": normalize_customer_name("Ananya Verma"),
            "masked_phone": "******1521",
            "phone_hash": legacy_h,
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )

    ndr_same = make_ndr(awb="DLVS_AFTER_MIG", name="Ananya Verma", phone="9811111521")
    ndr_diff = make_ndr(awb="DLVS_DIFF_CUST", name="Kabir Mehta", phone="9811111521")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr_same, ndr_diff], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    # Same name + legacy opt-out must stay blocked; different name must proceed
    assert summary["created"] == 1
    blocked = await db["conversations"].find_one({"awb": "DLVS_AFTER_MIG"})
    allowed = await db["conversations"].find_one({"awb": "DLVS_DIFF_CUST"})
    assert blocked["status"] == "opted_out"
    assert blocked["messages"] == []
    assert allowed["status"] == "in_progress"
    assert len(allowed["messages"]) == 1

    # Old record was migrated to salted HMAC hash
    old_doc = await db["conversations"].find_one({"_id": old_res.inserted_id})
    assert old_doc["phone_hash"] == hash_phone("9811111521")


def test_redaction_preserves_multilingual_scripts():
    from app.validators import detect_language_and_script

    samples = [
        ("kal subah bhej do, Flat 302, 9876543210", "hinglish", "roman"),
        ("मुझे कल सुबह चाहिए, मेरा नंबर 9876543210", "hi", "devanagari"),
        ("நாளை காலையில் அனுப்புங்கள், 9876543210", "ta", "tamil"),
        ("naalaikku kaalaila anuppunga, Flat 12, 9876543210", "tanglish", "roman"),
    ]
    for raw, exp_lang, exp_script in samples:
        sanitized = redact_pii_for_llm(raw)
        assert "9876543210" not in sanitized
        assert "Flat" not in sanitized
        assert "[PHONE]" in sanitized
        lang, script = detect_language_and_script(sanitized)
        assert lang == exp_lang
        assert script == exp_script
