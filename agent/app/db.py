import logging
from datetime import datetime, timezone
from typing import Any

import dns.resolver
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.config import settings

logger = logging.getLogger("agent.db")

# Use Cloudflare DNS to avoid local ISP SRV lookup failures for mongodb+srv://
dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
dns.resolver.default_resolver.nameservers = ["1.1.1.1", "1.0.0.1"]

CONVERSATION_STATUSES = {
    "in_progress",
    "rescheduled",
    "address_updated",
    "prepaid_switch",
    "rto_confirmed",
    "opted_out",
    "human_takeover",
}

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def connect_db() -> AsyncIOMotorDatabase | None:
    global _client, _db

    uri = settings.mongodb_uri
    if not uri or "PASTE_YOUR_MONGODB_ATLAS_URI_HERE" in uri:
        logger.error("MONGODB_URI is missing or still a placeholder in agent/.env")
        return None

    try:
        _client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10000)
        await _client.admin.command("ping")
        db_name = _client.get_default_database().name if _client.get_default_database() is not None else "delhivery_ndr"
        _db = _client[db_name]
        await _ensure_indexes(_db)
        logger.info("Connected to MongoDB Atlas (%s)", db_name)
        return _db
    except Exception as exc:
        logger.error("Failed to connect to MongoDB Atlas: %s", exc)
        _client = None
        _db = None
        return None


async def _ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    await db["conversations"].create_index("awb")
    await db["conversations"].create_index("status")
    await db["conversations"].create_index("failure_reason")
    await db["conversations"].create_index("language")
    await db["events"].create_index("awb")
    await db["events"].create_index("conversation_id")
    await db["events"].create_index("created_at")
    await db["ndr_claims"].create_index("awb", unique=True)
    await db["ndr_claims"].create_index("dedupe_key", unique=True)
    await db["ai_calls"].create_index("conversation_id")
    await db["ai_calls"].create_index("awb")
    await db["ai_calls"].create_index("created_at")


def close_db() -> None:
    global _client, _db
    if _client is not None:
        _client.close()
        _client = None
        _db = None
        logger.info("Closed MongoDB connection")


def get_db() -> AsyncIOMotorDatabase | None:
    return _db


def is_db_connected() -> bool:
    return _db is not None


def build_conversation_doc(
    *,
    awb: str,
    failure_reason: str,
    customer_name: str = "",
    customer_name_norm: str = "",
    masked_phone: str = "",
    phone_hash: str = "",
    language: str = "en",
    script: str = "roman",
    ndr_id: str = "",
    ndr_dedupe_key: str = "",
    brand: str = "",
    cod_amount: float = 0,
    items: list[dict[str, Any]] | None = None,
    courier_remark: str = "",
    tms_api_key: str = "",
    failed_attempt_at: datetime | None = None,
    first_contacted_at: datetime | None = None,
    reach_time_min: float | None = None,
) -> dict[str, Any]:
    """Create a conversation document matching the shared Mongoose schema."""
    now = utc_now()
    return {
        "awb": awb,
        "ndr_id": ndr_id,
        "ndr_dedupe_key": ndr_dedupe_key,
        "brand": brand,
        "cod_amount": cod_amount,
        "items": items or [],
        "customer_name": customer_name,
        "customer_name_norm": customer_name_norm,
        "masked_phone": masked_phone,
        "phone_hash": phone_hash,
        "failure_reason": failure_reason,
        "courier_remark": courier_remark,
        "language": language,
        "script": script,
        "status": "in_progress",
        "human_takeover": False,
        "opted_out": False,
        "reminder_sent": False,
        "reminder_sent_at": None,
        "reminder_count": 0,
        "failed_attempt_at": failed_attempt_at,
        "first_contacted_at": first_contacted_at or now,
        "reach_time_min": reach_time_min,
        "state": "awaiting_customer",
        "pending_outcome": None,
        "messages": [],
        "outcome": None,
        "idempotency_keys": {},
        "tms_api_key": tms_api_key,
        "cost_tracked": True,
        "created_at": now,
        "updated_at": now,
    }


def build_event_doc(
    *,
    awb: str,
    conversation_id: str,
    event_type: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create an event document matching the shared Mongoose schema."""
    return {
        "awb": awb,
        "conversation_id": str(conversation_id),
        "event_type": event_type,
        "details": details or {},
        "created_at": utc_now(),
    }


def build_ai_call_doc(
    *,
    conversation_id: str,
    awb: str,
    model: str,
    purpose: str = "intent_and_reply",
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    success: bool = True,
    error_type: str = "",
) -> dict[str, Any]:
    """Create a PII-free AI call cost/token record matching the shared Mongoose AiCall schema."""
    tokens_known = input_tokens is not None and output_tokens is not None
    return {
        "conversation_id": str(conversation_id),
        "awb": awb,
        "model": model,
        "purpose": purpose,
        "input_tokens": int(input_tokens) if input_tokens is not None else None,
        "output_tokens": int(output_tokens) if output_tokens is not None else None,
        "tokens_known": tokens_known,
        "success": bool(success),
        "error_type": error_type,
        "created_at": utc_now(),
    }
