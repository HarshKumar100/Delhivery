import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.agent_service import handle_customer_message
from scripts.cleanup_test_data import run_cleanup
from tests.test_reminder import ReminderDB


class CostTMS:
    async def check_pincode(self, pincode: str):
        return {"valid": True, "serviceable": True}

    async def schedule_reattempt(self, **kwargs):
        return {"status": "ok"}

    async def get_shipment(self, awb: str):
        return {"awb": awb, "status": "ndr"}


def _run_node_metrics(conversations, ai_calls, pricing):
    repo_root = Path(__file__).resolve().parents[2]
    calc_path = (repo_root / "server" / "src" / "utils" / "metricsCalculator.js").as_uri()
    payload = json.dumps({"conversations": conversations, "aiCalls": ai_calls, "pricing": pricing}, default=str)
    script = (
        f"import {{ computeMetrics }} from '{calc_path}';"
        f"const data = {payload};"
        f"console.log(JSON.stringify(computeMetrics(data.conversations, data.aiCalls, data.pricing)));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


@pytest.mark.asyncio
async def test_groq_call_recorded_with_tokens_model_and_no_pii(monkeypatch):
    class FakeUsage:
        prompt_tokens = 420
        completion_tokens = 65

    class FakeCompletions:
        async def create(self, **_kwargs):
            class Msg:
                content = '{"language":"hinglish","intent":"reattempt","date":"tomorrow","slot":"morning","reply":"Ok"}'

            class Choice:
                message = Msg()

            class Resp:
                usage = FakeUsage()
                choices = [Choice()]

            return Resp()

    class FakeChat:
        completions = FakeCompletions()

    class FakeGroq:
        chat = FakeChat()

    monkeypatch.setattr("app.agent_service._get_groq_client", lambda: FakeGroq())
    db = ReminderDB()
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVCOST001",
            "customer_name": "Priya",
            "failure_reason": "CUSTOMER_NOT_REACHABLE",
            "language": "hinglish",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "cost_tracked": True,
            "state": "awaiting_customer",
            "pending_outcome": None,
            "messages": [],
            "created_at": datetime.now(timezone.utc),
        }
    )

    secret_phone = "9876543210"
    secret_addr = "Flat 302, Shanti Apartments"
    await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text=f"Kal subah bhej do, {secret_addr}, {secret_phone}",
        tms_client=CostTMS(),
    )

    calls = db["ai_calls"].docs
    assert len(calls) == 1
    c = calls[0]
    assert c["conversation_id"] == res.inserted_id
    assert c["awb"] == "DLVCOST001"
    assert c["model"] == "openai/gpt-oss-120b"
    assert c["input_tokens"] == 420
    assert c["output_tokens"] == 65
    assert c["tokens_known"] is True
    assert c["success"] is True

    serialized = str(c)
    assert secret_phone not in serialized
    assert secret_addr not in serialized
    assert "prompt" not in c
    assert "customer_text" not in c


@pytest.mark.asyncio
async def test_failed_groq_call_recorded_and_does_not_crash_chat(monkeypatch):
    class FailingCompletions:
        async def create(self, **_kwargs):
            raise RuntimeError("Groq timeout")

    class FakeChat:
        completions = FailingCompletions()

    class FakeGroq:
        chat = FakeChat()

    monkeypatch.setattr("app.agent_service._get_groq_client", lambda: FakeGroq())
    db = ReminderDB()
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVCOSTFAIL1",
            "customer_name": "Rohan",
            "failure_reason": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "cost_tracked": True,
            "state": "awaiting_customer",
            "pending_outcome": None,
            "messages": [],
            "created_at": datetime.now(timezone.utc),
        }
    )

    replies = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="Hello please help",
        tms_client=CostTMS(),
    )
    assert len(replies) == 1
    assert len(db["ai_calls"].docs) == 1
    assert db["ai_calls"].docs[0]["success"] is False
    assert db["ai_calls"].docs[0]["tokens_known"] is False
    assert db["ai_calls"].docs[0]["input_tokens"] is None


@pytest.mark.asyncio
async def test_post_optout_duplicate_does_not_call_groq_or_double_count(monkeypatch):
    called = {"n": 0}

    class FakeCompletions:
        async def create(self, **_kwargs):
            called["n"] += 1
            raise AssertionError("Groq should not be called after opt-out")

    class FakeChat:
        completions = FakeCompletions()

    class FakeGroq:
        chat = FakeChat()

    monkeypatch.setattr("app.agent_service._get_groq_client", lambda: FakeGroq())
    db = ReminderDB()
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVCOSTOPTOUT",
            "customer_name": "Harsh",
            "failure_reason": "CUSTOMER_NOT_REACHABLE",
            "language": "hinglish",
            "script": "roman",
            "status": "opted_out",
            "human_takeover": False,
            "opted_out": True,
            "cost_tracked": True,
            "state": "closed",
            "messages": [],
            "created_at": datetime.now(timezone.utc),
        }
    )

    replies = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="hello?",
        tms_client=CostTMS(),
    )
    assert replies == []
    assert called["n"] == 0
    assert len(db["ai_calls"].docs) == 0


def test_cost_calculation_rescued_rto_unconfigured_and_old_chats():
    pricing = {
        "usdToInr": 85,
        "models": {
            "GROQ_PRICE_LLAMA_3_3_70B_VERSATILE": {"inUsd": 0.59, "outUsd": 0.79},
        },
    }
    convs = [
        {"_id": "old-1", "status": "rescheduled", "cost_tracked": False},
        {"_id": "c-1", "status": "rescheduled", "cost_tracked": True},
        {"_id": "c-2", "status": "rto_confirmed", "cost_tracked": True},
    ]
    ai_calls = [
        {"conversation_id": "c-1", "model": "llama-3.3-70b-versatile", "input_tokens": 1000, "output_tokens": 200},
        {"conversation_id": "c-2", "model": "llama-3.3-70b-versatile", "input_tokens": 1000, "output_tokens": 200},
    ]

    m = _run_node_metrics(convs, ai_calls, pricing)
    # Total tokens = 2000 input, 400 output
    # USD = (2000/1e6)*0.59 + (400/1e6)*0.79 = 0.00118 + 0.000316 = 0.001496
    # INR = 0.001496 * 85 = 0.12716
    assert m["price_configured"] is True
    assert m["total_ai_calls"] == 2
    assert m["total_tokens"] == 2400
    assert abs(m["total_cost_inr"] - 0.1272) < 0.001
    assert m["cost_tracked_count"] == 2
    assert m["untracked_count"] == 1
    assert m["tracked_resolved_count"] == 2
    # RTO is resolved but NOT rescued -> rescued denominator is 1 (c-1 only)
    assert m["tracked_rescued_count"] == 1
    assert abs(m["cost_per_rescued_inr"] - 0.13) < 0.01

    # No rescued chat -> dash (null), not 0
    m_no_rescued = _run_node_metrics(
        [{"_id": "c-2", "status": "rto_confirmed", "cost_tracked": True}],
        [{"conversation_id": "c-2", "model": "llama-3.3-70b-versatile", "input_tokens": 1000, "output_tokens": 200}],
        pricing,
    )
    assert m_no_rescued["cost_per_rescued_inr"] is None

    # Price not configured -> price_configured=False, cost fields null (not 0)
    m_no_price = _run_node_metrics(convs, ai_calls, {"usdToInr": 0, "models": {}})
    assert m_no_price["price_configured"] is False
    assert m_no_price["total_cost_inr"] is None
    assert m_no_price["cost_per_rescued_inr"] is None
    assert m_no_price["total_ai_calls"] == 2


def test_per_model_pricing_unpriced_calls_and_recalculation():
    pricing_v1 = {
        "usdToInr": 85,
        "models": {
            "GROQ_PRICE_LLAMA_3_3_70B_VERSATILE": {"inUsd": 0.59, "outUsd": 0.79},
            "GROQ_PRICE_OPENAI_GPT_OSS_120B": {"inUsd": 0.33, "outUsd": 0.71},
            # qwen/qwen3.8-27b intentionally omitted (unpriced)
        },
    }
    convs = [{"_id": "c-1", "status": "rescheduled", "cost_tracked": True}]
    ai_calls = [
        {"conversation_id": "c-1", "model": "llama-3.3-70b-versatile", "input_tokens": 1_000_000, "output_tokens": 0},
        {"conversation_id": "c-1", "model": "openai/gpt-oss-120b", "input_tokens": 1_000_000, "output_tokens": 0},
        {"conversation_id": "c-1", "model": "qwen/qwen3.8-27b", "input_tokens": 500_000, "output_tokens": 100_000},
    ]

    m1 = _run_node_metrics(convs, ai_calls, pricing_v1)
    # 0.59 + 0.33 = $0.92 * 85 = 78.2 INR; qwen call is unpriced (not counted in cost, counted in unpriced_calls)
    assert m1["priced_calls"] == 2
    assert m1["unpriced_calls"] == 1
    assert abs(m1["total_cost_inr"] - 78.2) < 0.01

    # Changing price recalculates old ai_calls at the new rate
    pricing_v2 = {
        "usdToInr": 85,
        "models": {
            "GROQ_PRICE_LLAMA_3_3_70B_VERSATILE": {"inUsd": 1.00, "outUsd": 1.00},
            "GROQ_PRICE_OPENAI_GPT_OSS_120B": {"inUsd": 0.33, "outUsd": 0.71},
        },
    }
    m2 = _run_node_metrics(convs, ai_calls, pricing_v2)
    # 1.00 + 0.33 = $1.33 * 85 = 113.05 INR
    assert abs(m2["total_cost_inr"] - 113.05) < 0.01


@pytest.mark.asyncio
async def test_fallback_model_records_fallback_model_name_for_pricing(monkeypatch):
    class FakeUsage:
        prompt_tokens = 300
        completion_tokens = 50

    class FallbackCompletions:
        async def create(self, **kwargs):
            if kwargs["model"] == "openai/gpt-oss-120b":
                raise RuntimeError("model_not_found")

            class Msg:
                content = '{"language":"en","intent":"clarify","reply":"When should we deliver?"}'

            class Choice:
                message = Msg()

            class Resp:
                usage = FakeUsage()
                choices = [Choice()]

            return Resp()

    class FakeChat:
        completions = FallbackCompletions()

    class FakeGroq:
        chat = FakeChat()

    monkeypatch.setattr("app.agent_service._get_groq_client", lambda: FakeGroq())
    db = ReminderDB()
    res = await db["conversations"].insert_one(
        {
            "awb": "DLVFALLBACKCOST",
            "customer_name": "Priya",
            "failure_reason": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
            "script": "roman",
            "status": "in_progress",
            "human_takeover": False,
            "opted_out": False,
            "cost_tracked": True,
            "state": "awaiting_customer",
            "pending_outcome": None,
            "messages": [],
            "created_at": datetime.now(timezone.utc),
        }
    )

    await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="hello",
        tms_client=CostTMS(),
    )
    # First attempt failed (no tokens), second attempt succeeded on openai/gpt-oss-20b with tokens
    assert len(db["ai_calls"].docs) == 2
    assert db["ai_calls"].docs[0]["model"] == "openai/gpt-oss-120b"
    assert db["ai_calls"].docs[0]["success"] is False
    assert db["ai_calls"].docs[1]["model"] == "openai/gpt-oss-20b"
    assert db["ai_calls"].docs[1]["success"] is True

    # Pricing applies openai/gpt-oss-20b rate ($0.17/$0.36), NOT primary model rate
    pricing = {
        "usdToInr": 85,
        "models": {
            "GROQ_PRICE_OPENAI_GPT_OSS_120B": {"inUsd": 10.0, "outUsd": 10.0},
            "GROQ_PRICE_OPENAI_GPT_OSS_20B": {"inUsd": 0.17, "outUsd": 0.36},
        },
    }
    m = _run_node_metrics(
        [{"_id": res.inserted_id, "status": "rescheduled", "cost_tracked": True}],
        db["ai_calls"].docs,
        pricing,
    )
    expected_usd = (300 / 1_000_000) * 0.17 + (50 / 1_000_000) * 0.36
    assert abs(m["total_cost_inr"] - expected_usd * 85) < 0.001


def test_cleanup_removes_ai_calls_for_deleted_conversations():
    class SyncCol:
        def __init__(self, docs=None):
            self.docs = list(docs or [])

        def find(self, query):
            if not query:
                return list(self.docs)
            out = []
            for d in self.docs:
                ok = True
                for k, v in query.items():
                    if isinstance(v, dict) and "$lt" in v:
                        if not (d.get(k) < v["$lt"]):
                            ok = False
                    elif d.get(k) != v:
                        ok = False
                if ok:
                    out.append(d)
            return out

        def delete_many(self, query):
            ids = set((query.get("_id") or query.get("conversation_id") or {}).get("$in", []))
            field = "_id" if "_id" in query else "conversation_id"
            before = len(self.docs)
            self.docs = [d for d in self.docs if d.get(field) not in ids]
            deleted = before - len(self.docs)

            class Res:
                deleted_count = deleted

            return Res()

    class SyncDB:
        def __init__(self):
            old_dt = datetime(2026, 12, 1, tzinfo=timezone.utc)
            new_dt = datetime(2026, 12, 25, tzinfo=timezone.utc)
            self.cols = {
                "conversations": SyncCol(
                    [
                        {"_id": "c-old", "awb": "DLVOLD", "status": "rescheduled", "created_at": old_dt},
                        {"_id": "c-new", "awb": "DLVNEW", "status": "rescheduled", "created_at": new_dt},
                    ]
                ),
                "events": SyncCol([{"conversation_id": "c-old"}, {"conversation_id": "c-new"}]),
                "ai_calls": SyncCol([{"conversation_id": "c-old"}, {"conversation_id": "c-new"}]),
            }

        def __getitem__(self, name):
            return self.cols[name]

    db = SyncDB()
    res = run_cleanup(db, older_than="2026-12-15", confirm_delete=True, assume_yes=True)
    assert res["deleted_conversations"] == 1
    assert res["deleted_ai_calls"] == 1
    assert len(db["ai_calls"].docs) == 1
    assert db["ai_calls"].docs[0]["conversation_id"] == "c-new"


def test_primary_model_is_gpt_oss_120b_and_llama_removed_from_fallback():
    from app.agent_service import FALLBACK_GROQ_MODELS, GROQ_MODEL

    assert GROQ_MODEL == "openai/gpt-oss-120b"
    assert "llama-3.3-70b-versatile" not in FALLBACK_GROQ_MODELS
    assert FALLBACK_GROQ_MODELS == ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
