"""
Safe manual cleanup script for removing old test conversations and their timeline events
from MongoDB before a live demo.

Never runs automatically. Never modifies .env, config files, or TMS state.
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import dns.resolver
from dotenv import load_dotenv
from pymongo import MongoClient
import os


def connect_sync_db():
    env_path = Path(__file__).resolve().parent.parent / ".env"
    load_dotenv(env_path)
    uri = os.getenv("MONGODB_URI", "")
    if not uri:
        raise RuntimeError("MONGODB_URI is not set in agent/.env")

    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["1.1.1.1", "1.0.0.1"]

    client = MongoClient(uri, serverSelectionTimeoutMS=10000)
    client.admin.command("ping")
    db = client.get_default_database() if client.get_default_database() is not None else client["delhivery_ndr"]
    return client, db


def select_target_conversations(
    db: Any,
    *,
    older_than: str | None = None,
    keep_last: int | None = None,
    customer_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Select conversations matching the requested cleanup filter without modifying DB."""
    if older_than:
        cutoff = datetime.strptime(older_than.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        cursor = db["conversations"].find({"created_at": {"$lt": cutoff}})
        return list(cursor)

    if customer_names:
        cursor = db["conversations"].find({"customer_name": {"$in": customer_names}})
        return list(cursor)

    if keep_last is not None:
        all_docs = list(db["conversations"].find({}))
        all_docs.sort(key=lambda d: d.get("created_at") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return all_docs[max(0, keep_last):]

    raise ValueError("Specify at least one filter: --older-than, --keep-last, or --customer-name")


def run_cleanup(
    db: Any,
    *,
    older_than: str | None = None,
    keep_last: int | None = None,
    customer_names: list[str] | None = None,
    confirm_delete: bool = False,
    assume_yes: bool = False,
) -> dict[str, int]:
    targets = select_target_conversations(
        db,
        older_than=older_than,
        keep_last=keep_last,
        customer_names=customer_names,
    )

    total_before = len(list(db["conversations"].find({})))
    print(f"\nFound {len(targets)} conversation(s) matching cleanup filter (total in DB: {total_before}):")
    for doc in targets:
        dt = doc.get("created_at")
        dt_str = dt.isoformat() if hasattr(dt, "isoformat") else str(dt)
        print(
            f"  - AWB: {doc.get('awb')} | Customer: {doc.get('customer_name') or 'Unknown'} "
            f"| Status: {doc.get('status')} | Date: {dt_str}"
        )

    if not confirm_delete:
        print("\n[DRY RUN] No conversations or events were deleted.")
        return {"matched": len(targets), "deleted_conversations": 0, "deleted_events": 0, "remaining": total_before}

    if not targets:
        print("\nNothing to delete.")
        return {"matched": 0, "deleted_conversations": 0, "deleted_events": 0, "remaining": total_before}

    if not assume_yes:
        ans = input(f"\nType 'DELETE {len(targets)}' to permanently remove these from MongoDB: ").strip()
        if ans != f"DELETE {len(targets)}":
            print("Aborted. Nothing was deleted.")
            return {"matched": len(targets), "deleted_conversations": 0, "deleted_events": 0, "remaining": total_before}

    conv_ids = [doc["_id"] for doc in targets]
    conv_id_strs = [str(cid) for cid in conv_ids]

    res_conv = db["conversations"].delete_many({"_id": {"$in": conv_ids}})
    res_ev = db["events"].delete_many({"conversation_id": {"$in": conv_id_strs}})
    res_ai = db["ai_calls"].delete_many({"conversation_id": {"$in": conv_id_strs}})
    remaining = len(list(db["conversations"].find({})))

    print(
        f"\nDeleted {res_conv.deleted_count} conversation(s), {res_ev.deleted_count} event(s), "
        f"and {res_ai.deleted_count} AI call record(s). Remaining conversations: {remaining}."
    )
    return {
        "matched": len(targets),
        "deleted_conversations": res_conv.deleted_count,
        "deleted_events": res_ev.deleted_count,
        "deleted_ai_calls": res_ai.deleted_count,
        "remaining": remaining,
    }


def main():
    parser = argparse.ArgumentParser(description="Safely clean old test conversations from MongoDB.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--older-than", help="Delete conversations created before YYYY-MM-DD (UTC)")
    group.add_argument("--keep-last", type=int, help="Keep only the newest N conversations")
    group.add_argument("--customer-name", action="append", help="Delete conversations for this customer_name")

    parser.add_argument("--dry-run", action="store_true", help="Preview matching records without deleting")
    parser.add_argument("--confirm-delete", action="store_true", help="Actually delete matching records")
    parser.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt")

    args = parser.parse_args()
    client, db = connect_sync_db()
    try:
        run_cleanup(
            db,
            older_than=args.older_than,
            keep_last=args.keep_last,
            customer_names=args.customer_name,
            confirm_delete=args.confirm_delete and not args.dry_run,
            assume_yes=args.yes,
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
