from datetime import datetime, timezone

import pytest

from app.agent_service import handle_customer_message
from app.brand_config import BRAND_CONFIGS, get_brand_config
from scripts.eval_300_samples import evaluate_samples
from tests.test_reminder import ReminderDB


class BrandTMS:
    async def check_pincode(self, _p):
        return {"valid": True, "serviceable": True}

    async def get_shipment(self, awb):
        return {"awb": awb, "status": "ndr"}


@pytest.mark.asyncio
async def test_brand_config_enforces_disallowed_action(monkeypatch):
    # Temporarily restrict a demo brand to disallow 'prepaid'
    monkeypatch.setitem(
        BRAND_CONFIGS,
        "codonlybrand",
        {
            "tone": "formal_polite",
            "tone_instruction": "Formal tone.",
            "allowed_actions": ["reattempt", "address_update", "rto"],
            "languages": ["en", "hinglish"],
        },
    )
    cfg = get_brand_config("CodOnlyBrand")
    assert cfg["tone"] == "formal_polite"
    assert "prepaid" not in cfg["allowed_actions"]

    class FakeCompletions:
        async def create(self, **_kwargs):
            class Msg:
                content = '{"language":"hinglish","intent":"prepaid","reply":"ok"}'

            class Choice:
                message = Msg()

            class Resp:
                usage = None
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
            "awb": "DLVBRAND1",
            "brand": "CodOnlyBrand",
            "customer_name": "Priya",
            "failure_reason": "COD_NOT_READY",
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

    replies = await handle_customer_message(
        db=db,
        conversation_id=res.inserted_id,
        customer_text="online pay karunga",
        tms_client=BrandTMS(),
    )
    conv = await db["conversations"].find_one({"_id": res.inserted_id})
    assert conv["status"] == "in_progress"
    assert conv["pending_outcome"] is None
    assert "available nahi hai" in replies[0].lower()


@pytest.mark.asyncio
async def test_eval_300_samples_runs_all_300_conversations():
    report = await evaluate_samples()
    assert report["total"] == 300
    assert report["accuracy_pct"] > 50.0
