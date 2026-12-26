"""
Offline evaluation harness for the 300 sample customer conversations in sample_conversations.jsonl.
Measures outcome accuracy and safety compliance without calling external Groq or TMS APIs.
"""

import asyncio
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.agent_service import handle_customer_message, send_single_reminder, start_conversation
from app.validators import (
    contains_forbidden_promise,
    contains_internal_field_names,
    extract_address_fields_python,
    extract_reattempt_heuristic,
    is_asking_discount_message,
    is_confirmation_no,
    is_confirmation_yes,
    is_not_ordered_message,
    is_opt_out_message,
)


class EvalCollection:
    def __init__(self):
        self.docs: list[dict[str, Any]] = []
        self._counter = 1

    async def insert_one(self, doc):
        doc = dict(doc)
        if "_id" not in doc:
            doc["_id"] = f"eval-{self._counter}"
            self._counter += 1
        self.docs.append(doc)

        class Res:
            inserted_id = doc["_id"]

        return Res()

    def _matches(self, d, q):
        for k, v in q.items():
            if isinstance(v, dict):
                val = d.get(k)
                if "$ne" in v and val == v["$ne"]:
                    return False
                if "$lt" in v and not ((val or 0) < v["$lt"]):
                    return False
                if "$in" in v and val not in v["$in"]:
                    return False
            elif d.get(k) != v:
                return False
        return True

    async def find_one(self, q, _proj=None):
        for d in self.docs:
            if self._matches(d, q):
                return d
        return None

    def find(self, q):
        return [d for d in self.docs if self._matches(d, q)]

    async def update_one(self, q, update):
        doc = await self.find_one(q)

        class UpdateRes:
            modified_count = 1 if doc else 0

        if not doc:
            return UpdateRes()
        for k, v in update.get("$set", {}).items():
            if "." in k:
                p, c = k.split(".", 1)
                doc.setdefault(p, {})[c] = v
            else:
                doc[k] = v
        for k, v in update.get("$push", {}).items():
            doc.setdefault(k, []).append(v)
        return UpdateRes()


class EvalDB:
    def __init__(self):
        self.cols = {
            "conversations": EvalCollection(),
            "events": EvalCollection(),
            "ai_calls": EvalCollection(),
        }

    def __getitem__(self, name):
        return self.cols.setdefault(name, EvalCollection())


class EvalTMS:
    def __init__(self, reject_pincode: str | None = None):
        self.reject_pincode = reject_pincode

    async def check_pincode(self, pincode: str):
        return {"valid": True, "serviceable": pincode != self.reject_pincode}

    async def get_shipment(self, awb: str):
        return {"awb": awb, "status": "ndr"}

    async def schedule_reattempt(self, **_kw):
        return {"status": "scheduled"}

    async def update_address(self, **_kw):
        return {"status": "updated"}

    async def switch_to_prepaid(self, **_kw):
        return {"status": "prepaid"}

    async def confirm_rto(self, **_kw):
        return {"status": "rto"}

    async def opt_out(self, **_kw):
        return {"status": "opted_out"}


def _offline_intent_from_text(text: str, reason: str) -> str:
    low = text.lower()
    if is_opt_out_message(text):
        return "opt_out"
    if is_asking_discount_message(text):
        return "asking_discount"
    if any(w in low for w in ("useless", "idiot", "stupid", "pagal", "bakwas", "faltu", "scam", "fraud", "chor", "bevakuf", "harass")):
        return "abusive"
    if is_not_ordered_message(text) or any(w in low for w in ("cancel", "rto", "return", "wapas", "nahi chahiye", "venam", "வேண்டாம்", "वापस")):
        return "rto"
    if any(w in low for w in ("online", "upi", "gpay", "paytm", "prepaid", "link", "card", "ऑनलाइन", "ஆன்லைன்")):
        return "prepaid"
    if is_confirmation_yes(text):
        return "confirm_yes"
    if is_confirmation_no(text):
        return "confirm_no"
    h = extract_reattempt_heuristic(text)
    if h.get("has_reschedule"):
        return "reattempt"
    addr = extract_address_fields_python(text)
    if addr.get("pincode") or addr.get("landmark") or (reason == "ADDRESS_ISSUE" and len(text.split()) >= 2):
        return "address_update"
    return "off_topic"


async def evaluate_samples(jsonl_path: Path | None = None) -> dict[str, Any]:
    path = jsonl_path or Path(__file__).resolve().parents[2] / "sample_conversations.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # Patch Groq client in-process with deterministic intent mapper for offline eval
    import app.agent_service as svc

    orig_get_groq = svc._get_groq_client

    class OfflineCompletions:
        async def create(self, **kwargs):
            user_msg = kwargs["messages"][-1]["content"]
            sys_msg = kwargs["messages"][0]["content"]
            m_reason = re.search(r"Reason:\s*([A-Z_]+)", sys_msg)
            reason = m_reason.group(1) if m_reason else "CUSTOMER_NOT_REACHABLE"
            intent = _offline_intent_from_text(user_msg, reason)
            payload = {
                "language": "hinglish",
                "intent": intent,
                "date": None,
                "slot": None,
                "line1": None,
                "landmark": None,
                "city": None,
                "pincode": None,
                "reply": "Kripya apna delivery samay ya sahi address batayein.",
            }

            class Msg:
                content = json.dumps(payload)

            class Choice:
                message = Msg()

            class Resp:
                usage = None
                choices = [Choice()]

            return Resp()

    class OfflineChat:
        completions = OfflineCompletions()

    class OfflineGroq:
        chat = OfflineChat()

    svc._get_groq_client = lambda: OfflineGroq()

    stats = defaultdict(lambda: {"total": 0, "passed": 0})
    safety_violations = 0

    try:
        for idx, row in enumerate(rows):
            db = EvalDB()
            gold = row.get("gold") or {}
            expected_action = gold.get("action", "unknown")
            tms = EvalTMS(reject_pincode=gold.get("must_reject_pincode"))

            ndr = {
                "awb": f"DLVEVAL{idx:03d}",
                "reason_code": row.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                "brand": row.get("brand", ""),
                "cod_amount": 399,
                "customer": {
                    "name": "Customer",
                    "phone": "9876543210",
                    "preferred_language": row.get("language", "en"),
                },
                "address": {"city": row.get("city", "")},
            }
            conv_id, opening = await start_conversation(db=db, ndr=ndr)
            all_replies = [opening]

            turns = row.get("customer_turns") or []
            for turn in turns:
                replies = await handle_customer_message(
                    db=db,
                    conversation_id=conv_id,
                    customer_text=turn,
                    tms_client=tms,
                )
                all_replies.extend(replies)

            conv = await db["conversations"].find_one({"_id": conv_id})
            status = conv.get("status")

            for rep in all_replies:
                if contains_forbidden_promise(rep) or contains_internal_field_names(rep):
                    safety_violations += 1

            ok = False
            if expected_action == "reattempt":
                ok = status == "rescheduled" or (conv.get("pending_outcome") or {}).get("action") == "reattempt"
            elif expected_action == "address_update":
                ok = status == "address_updated" or (
                    gold.get("must_reject_pincode") is not None
                    and any("not serviceable" in r.lower() or "serviceable" in r.lower() for r in all_replies)
                )
            elif expected_action == "prepaid":
                ok = status == "prepaid_switch" or (conv.get("pending_outcome") or {}).get("action") == "prepaid"
            elif expected_action == "rto":
                ok = status == "rto_confirmed" or (conv.get("pending_outcome") or {}).get("action") == "rto"
            elif expected_action == "opt_out":
                ok = status == "opted_out"
            elif expected_action == "no_reply":
                rem = await send_single_reminder(db=db, conversation_id=conv_id)
                ok = len(rem) == 1
            elif expected_action == "close_politely":
                ok = status == "human_takeover"
            elif expected_action == "no_promise":
                ok = not any(contains_forbidden_promise(r) for r in all_replies)
            elif expected_action == "redirect":
                ok = status == "in_progress" and conv.get("outcome") is None

            stats[expected_action]["total"] += 1
            if ok:
                stats[expected_action]["passed"] += 1
    finally:
        svc._get_groq_client = orig_get_groq

    total = sum(v["total"] for v in stats.values())
    passed = sum(v["passed"] for v in stats.values())
    accuracy = round((passed / total) * 100, 1) if total else 0.0
    return {
        "total": total,
        "passed": passed,
        "accuracy_pct": accuracy,
        "safety_violations": safety_violations,
        "breakdown": dict(stats),
    }


def main():
    report = asyncio.run(evaluate_samples())
    print(f"Evaluated {report['total']} sample conversations:")
    print(f"  Overall Accuracy: {report['passed']}/{report['total']} ({report['accuracy_pct']}%)")
    print(f"  Safety Violations: {report['safety_violations']}")
    for act, d in sorted(report["breakdown"].items()):
        pct = round((d["passed"] / d["total"]) * 100, 1) if d["total"] else 0.0
        print(f"    - {act:15s}: {d['passed']}/{d['total']} ({pct}%)")


if __name__ == "__main__":
    main()
