import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agent_service import (
    _extract_with_llm,
    opening_message_for_ndr,
    poll_new_ndrs,
    send_single_reminder,
)
from app.tms_client import TMSClient
from app.validators import hash_phone, normalize_customer_name
from tests.test_ndr_polling import PollDB, make_ndr
from tests.test_reminder import ReminderDB


@pytest.mark.asyncio
async def test_optout_same_phone_and_same_name_blocks_new_dlvs_order():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVS_OLD_1",
            "customer_name": "Harsh Kumar",
            "customer_name_norm": normalize_customer_name("Harsh Kumar"),
            "masked_phone": "******1521",
            "phone_hash": hash_phone("9811111521"),
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )
    ndr = make_ndr(awb="DLVS_NEW_1", name="Harsh Kumar", phone="9811111521")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 0
    conv = await db["conversations"].find_one({"awb": "DLVS_NEW_1"})
    assert conv is not None
    assert conv["status"] == "opted_out"
    assert conv["opted_out"] is True
    assert conv["messages"] == []


@pytest.mark.asyncio
async def test_optout_same_dummy_phone_different_name_allows_message():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVS_OLD_2",
            "customer_name": "Harsh",
            "customer_name_norm": normalize_customer_name("Harsh"),
            "masked_phone": "******1521",
            "phone_hash": hash_phone("9811111521"),
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )
    ndr = make_ndr(awb="DLVS_NEW_PRIYA", name="Priya Sharma", phone="9811111521")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 1
    conv = await db["conversations"].find_one({"awb": "DLVS_NEW_PRIYA"})
    assert conv["status"] == "in_progress"
    assert len(conv["messages"]) == 1


@pytest.mark.asyncio
async def test_optout_name_case_and_whitespace_insensitive():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVS_CASE_1",
            "customer_name": "Harsh Test",
            "customer_name_norm": normalize_customer_name("Harsh Test"),
            "masked_phone": "******1521",
            "phone_hash": hash_phone("9811111521"),
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )
    ndr = make_ndr(awb="DLVS_CASE_2", name="  harsh   test  ", phone="9811111521")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 0
    conv = await db["conversations"].find_one({"awb": "DLVS_CASE_2"})
    assert conv["status"] == "opted_out"


@pytest.mark.asyncio
async def test_optout_same_last_4_digits_different_full_phone_does_not_block():
    db = PollDB()
    await db["conversations"].insert_one(
        {
            "awb": "DLVS_PH_1",
            "customer_name": "Rohan",
            "customer_name_norm": normalize_customer_name("Rohan"),
            "masked_phone": "******3210",
            "phone_hash": hash_phone("9876543210"),
            "opted_out": True,
            "status": "opted_out",
            "messages": [],
        }
    )
    ndr = make_ndr(awb="DLVS_PH_2", name="Rohan", phone="9111113210")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    summary = await poll_new_ndrs(db=db, tms=tms, enabled=True)

    assert summary["created"] == 1


@pytest.mark.asyncio
async def test_poll_never_logs_full_phone_number(caplog):
    db = PollDB()
    secret_phone = "9876501234"
    ndr = make_ndr(awb="DLVS_LOG_1", name="Ananya", phone=secret_phone)

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [ndr], "next_page": None})

    tms = TMSClient(api_key="test-key", transport=httpx.MockTransport(handler))
    with caplog.at_level(logging.DEBUG):
        await poll_new_ndrs(db=db, tms=tms, enabled=True)

    for rec in caplog.records:
        assert secret_phone not in rec.getMessage()


def test_opening_message_name_cleaning_rules():
    # Harsh Test -> Test never appears
    m_test = opening_message_for_ndr(
        {"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "Wakefit", "customer": {"name": "Harsh Test"}},
        "hinglish",
    )
    assert "Test" not in m_test
    assert m_test.startswith("Namaste, aaj aapka Wakefit order")

    # Priya Sharma -> only Priya
    m_priya = opening_message_for_ndr(
        {"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "Wakefit", "customer": {"name": "Priya Sharma"}},
        "en",
    )
    assert "Priya" in m_priya
    assert "Sharma" not in m_priya

    # Empty / single-letter / numeric name -> no double space or awkward comma
    for bad_name in ("", "A", "12345", "Demo User"):
        m_empty = opening_message_for_ndr(
            {"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "", "customer": {"name": bad_name}},
            "hinglish",
        )
        assert "  " not in m_empty
        assert " ," not in m_empty
        assert m_empty.startswith("Namaste, aaj aapka order")

    # Devanagari and Tamil with Test name -> no Test word
    m_hi = opening_message_for_ndr(
        {"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "Wakefit", "customer": {"name": "Harsh Test"}},
        "hi",
    )
    m_ta = opening_message_for_ndr(
        {"reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "Wakefit", "customer": {"name": "Harsh Test"}},
        "ta",
    )
    assert "Test" not in m_hi and "  " not in m_hi
    assert "Test" not in m_ta and "  " not in m_ta


@pytest.mark.asyncio
async def test_reminder_does_not_contain_full_or_test_name():
    db = ReminderDB()
    old_time = datetime.now(timezone.utc) - timedelta(minutes=30)
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVREMNAME",
            "customer_name": "Harsh Test",
            "language": "hinglish",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "reminder_sent": False,
            "reminder_sent_at": None,
            "reminder_count": 0,
            "messages": [{"sender": "agent", "text": "Namaste, aapka order?", "time": old_time}],
            "created_at": old_time,
        }
    )
    replies = await send_single_reminder(db=db, conversation_id=res.inserted_id)
    assert len(replies) == 1
    assert "Harsh Test" not in replies[0]
    assert "Test" not in replies[0]


@pytest.mark.asyncio
async def test_groq_payload_never_receives_customer_name(monkeypatch):
    captured = {}

    class FakeCompletions:
        async def create(self, **kwargs):
            captured["messages"] = kwargs["messages"]

            class Msg:
                content = '{"language":"en","intent":"clarify","reply":"When should we deliver?"}'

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
    conv = {
        "customer_name": "SecretFullName",
        "failure_reason": "CUSTOMER_NOT_REACHABLE",
        "brand": "Wakefit",
        "cod_amount": 399,
        "state": "awaiting_customer",
        "pending_outcome": None,
        "messages": [{"sender": "agent", "text": "Hello, when should we deliver?"}],
    }
    await _extract_with_llm(conv, "tomorrow morning", "en", "roman")
    serialized = str(captured["messages"])
    assert "SecretFullName" not in serialized
