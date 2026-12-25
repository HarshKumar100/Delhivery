from datetime import datetime, timedelta, timezone

import pytest

from app.agent_service import (
    handle_customer_message,
    process_due_reminders,
    send_single_reminder,
    start_conversation,
)
from app.validators import contains_internal_field_names, contains_iso_date


class QueryableReminderCollection:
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
            if "." in k:
                parent, child = k.split(".", 1)
                doc.setdefault(parent, {})[child] = v
            else:
                doc[k] = v
        for k, v in update.get("$push", {}).items():
            doc.setdefault(k, []).append(v)
        return UpdateRes()


class ReminderDB:
    def __init__(self):
        self.cols = {
            "conversations": QueryableReminderCollection(),
            "events": QueryableReminderCollection(),
        }

    def __getitem__(self, name):
        return self.cols.setdefault(name, QueryableReminderCollection())


def _sample_ndr(awb="DLVREM1", lang="hinglish"):
    return {
        "awb": awb,
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "brand": "boAt",
        "cod_amount": 499,
        "customer": {"name": "Harsh", "phone": "9876543210", "preferred_language": lang},
    }


@pytest.mark.asyncio
async def test_no_reply_time_passed_sends_exactly_one_reminder_and_creates_timeline_event():
    db = ReminderDB()
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    conv_id, opening = await start_conversation(db=db, ndr=_sample_ndr("DLVR1", "hinglish"))
    await db["conversations"].update_one({"_id": conv_id}, {"$set": {"created_at": t0}})

    # Before delay -> 0 reminders
    sent_early = await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=5))
    assert sent_early == 0

    # After delay -> 1 reminder sent
    sent = await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=16))
    assert sent == 1

    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["reminder_sent"] is True
    assert conv["reminder_count"] == 1
    assert conv["reminder_sent_at"] is not None
    assert len(conv["messages"]) == 2
    reminder_text = conv["messages"][1]["text"]
    assert reminder_text != opening
    assert not contains_iso_date(reminder_text)
    assert not contains_internal_field_names(reminder_text)

    # Timeline event created
    ev_types = [e["event_type"] for e in db["events"].docs]
    assert "reminder_sent" in ev_types


@pytest.mark.asyncio
async def test_reminder_task_runs_again_or_server_restart_never_sends_second_reminder():
    db = ReminderDB()
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    conv_id, _ = await start_conversation(db=db, ndr=_sample_ndr("DLVR2", "hi"))
    await db["conversations"].update_one({"_id": conv_id}, {"$set": {"created_at": t0}})

    assert await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=16)) == 1
    # Run background task again
    assert await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=30)) == 0
    # Direct call simulating restart when reminder_sent_at is already saved
    r2 = await send_single_reminder(db=db, conversation_id=conv_id, now=t0 + timedelta(minutes=45))
    assert r2 == []

    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["reminder_count"] == 1
    assert len(conv["messages"]) == 2
    assert not contains_iso_date(conv["messages"][1]["text"])
    assert not contains_internal_field_names(conv["messages"][1]["text"])


@pytest.mark.asyncio
async def test_customer_replied_before_reminder_gets_no_reminder():
    db = ReminderDB()
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    conv_id, _ = await start_conversation(db=db, ndr=_sample_ndr("DLVR3", "en"))
    await db["conversations"].update_one({"_id": conv_id}, {"$set": {"created_at": t0}})

    await handle_customer_message(db=db, conversation_id=conv_id, customer_text="Tomorrow morning")
    sent = await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=20))
    assert sent == 0
    conv = await db["conversations"].find_one({"_id": conv_id})
    assert conv["reminder_sent"] is False
    assert conv["reminder_count"] == 0


@pytest.mark.asyncio
async def test_opted_out_resolved_and_human_takeover_get_no_reminder():
    db = ReminderDB()
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)

    c_opt, _ = await start_conversation(db=db, ndr=_sample_ndr("DLVR4", "en"))
    await db["conversations"].update_one({"_id": c_opt}, {"$set": {"created_at": t0, "opted_out": True, "status": "opted_out"}})

    c_res, _ = await start_conversation(db=db, ndr=_sample_ndr("DLVR5", "en"))
    await db["conversations"].update_one({"_id": c_res}, {"$set": {"created_at": t0, "status": "rescheduled", "outcome": {"action": "reattempt"}}})

    c_hum, _ = await start_conversation(db=db, ndr=_sample_ndr("DLVR6", "en"))
    await db["conversations"].update_one({"_id": c_hum}, {"$set": {"created_at": t0, "human_takeover": True, "status": "human_takeover"}})

    assert await process_due_reminders(db=db, delay_minutes=15, now=t0 + timedelta(minutes=20)) == 0
    for cid in (c_opt, c_res, c_hum):
        assert await send_single_reminder(db=db, conversation_id=cid) == []
