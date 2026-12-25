from datetime import datetime, timedelta, timezone

from scripts.cleanup_test_data import run_cleanup


class SyncInMemoryCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def find(self, query):
        matched = []
        for d in self.docs:
            ok = True
            for k, v in query.items():
                if isinstance(v, dict) and "$lt" in v:
                    if not (d.get(k) and d.get(k) < v["$lt"]):
                        ok = False
                        break
                elif isinstance(v, dict) and "$in" in v:
                    if d.get(k) not in v["$in"]:
                        ok = False
                        break
                elif d.get(k) != v:
                    ok = False
                    break
            if ok:
                matched.append(d)
        return matched

    def delete_many(self, query):
        ids = set(query.get("_id", {}).get("$in", []))
        conv_ids = set(query.get("conversation_id", {}).get("$in", []))
        before = len(self.docs)
        if ids:
            self.docs = [d for d in self.docs if d.get("_id") not in ids]
        elif conv_ids:
            self.docs = [d for d in self.docs if d.get("conversation_id") not in conv_ids]
        deleted = before - len(self.docs)

        class Res:
            deleted_count = deleted

        return Res()


class SyncInMemoryDB:
    def __init__(self, convs, events):
        self.cols = {
            "conversations": SyncInMemoryCollection(convs),
            "events": SyncInMemoryCollection(events),
        }

    def __getitem__(self, name):
        return self.cols.setdefault(name, SyncInMemoryCollection([]))


def test_cleanup_dry_run_deletes_nothing():
    now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    convs = [
        {"_id": "1", "awb": "AWB1", "customer_name": "Old", "status": "rto_confirmed", "created_at": now - timedelta(days=2)},
        {"_id": "2", "awb": "AWB2", "customer_name": "New", "status": "rescheduled", "created_at": now},
    ]
    events = [
        {"_id": "e1", "conversation_id": "1", "event_type": "ndr_received"},
        {"_id": "e2", "conversation_id": "2", "event_type": "ndr_received"},
    ]
    db = SyncInMemoryDB(convs, events)

    summary = run_cleanup(db, keep_last=1, confirm_delete=False)
    assert summary["matched"] == 1
    assert summary["deleted_conversations"] == 0
    assert summary["remaining"] == 2
    assert len(db["conversations"].docs) == 2
    assert len(db["events"].docs) == 2


def test_cleanup_deletes_only_matching_old_conversations_and_keeps_recent():
    now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    convs = [
        {"_id": "1", "awb": "AWB_OLD", "customer_name": "Harsh Test", "status": "rto_confirmed", "created_at": datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)},
        {"_id": "2", "awb": "AWB_NEW", "customer_name": "Priya", "status": "rescheduled", "created_at": now},
    ]
    events = [
        {"_id": "e1", "conversation_id": "1", "event_type": "ndr_received"},
        {"_id": "e2", "conversation_id": "2", "event_type": "ndr_received"},
    ]
    db = SyncInMemoryDB(convs, events)

    summary = run_cleanup(db, older_than="2026-12-24", confirm_delete=True, assume_yes=True)
    assert summary["deleted_conversations"] == 1
    assert summary["deleted_events"] == 1
    assert summary["remaining"] == 1
    assert db["conversations"].docs[0]["awb"] == "AWB_NEW"
    assert db["events"].docs[0]["conversation_id"] == "2"
