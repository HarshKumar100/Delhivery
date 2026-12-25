import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from bson import ObjectId
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.agent_service import (
    handle_customer_message,
    poll_new_ndrs,
    process_due_reminders,
    send_single_reminder,
    start_conversation,
)
from app.config import settings
from app.db import close_db, connect_db, get_db, is_db_connected
from app.tms_client import TMSClient, TMSError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("agent.main")


async def _reminder_scheduler_loop():
    """Background loop that checks for silent conversations due for their single reminder."""
    while True:
        try:
            db = get_db()
            if db is not None:
                await process_due_reminders(db=db)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Reminder scheduler iteration failed: %s", exc)
        await asyncio.sleep(20)


async def _ndr_polling_loop():
    """Background loop that polls TMS GET /v1/ndr for new failed deliveries."""
    while True:
        try:
            if settings.enable_ndr_polling:
                db = get_db()
                if db is not None:
                    summary = await poll_new_ndrs(db=db)
                    if summary.get("created"):
                        logger.info("NDR poll picked up %s new orders", summary["created"])
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("NDR polling iteration failed: %s", exc)
        interval = max(10, int(settings.ndr_poll_interval_seconds or 60))
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await connect_db()
    reminder_task = asyncio.create_task(_reminder_scheduler_loop())
    polling_task = asyncio.create_task(_ndr_polling_loop())
    try:
        yield
    finally:
        reminder_task.cancel()
        polling_task.cancel()
        for task in (reminder_task, polling_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        close_db()


app = FastAPI(
    title="Delhivery NDR Rescue Agent",
    version="1.0.0",
    lifespan=lifespan,
)


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class MessageRequest(BaseModel):
    text: str
    via_voice: bool = False


class InternalStartRequest(BaseModel):
    awb: str


def _require_db():
    db = get_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database connection is not available")
    return db


def _require_eval_enabled():
    if not settings.enable_eval_endpoints:
        raise HTTPException(status_code=404, detail="Not found")


async def _fetch_ndr_for_awb(tms: TMSClient, awb: str) -> dict[str, Any]:
    """Fetch NDR details for a given exact AWB from TMS, never returning another AWB's record."""
    try:
        ndr_resp = await tms.list_ndr(status="open", awb=awb)
        items = ndr_resp.get("items") or ndr_resp.get("data") or ndr_resp.get("ndr_events") or []
        for item in items:
            if item.get("awb") == awb:
                return item
        if ndr_resp.get("awb") == awb:
            return ndr_resp
    except TMSError as exc:
        logger.warning("GET /v1/ndr?awb=%s failed (%s), trying /v1/shipments/%s", awb, exc, awb)

    # Fallback: try closed NDRs or shipment endpoint for exact AWB
    try:
        ndr_closed = await tms.list_ndr(status="closed", awb=awb)
        items = ndr_closed.get("items") or ndr_closed.get("data") or ndr_closed.get("ndr_events") or []
        for item in items:
            if item.get("awb") == awb:
                return item
    except TMSError:
        pass

    shipment = await tms.get_shipment(awb)
    if not shipment or (shipment.get("awb") and shipment.get("awb") != awb):
        raise HTTPException(status_code=404, detail=f"Shipment/NDR not found for AWB {awb}")
    if "awb" not in shipment:
        shipment["awb"] = awb
    return shipment


@app.get("/health")
async def health_check() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "fastapi-agent",
        "db_connected": is_db_connected(),
    }


# ---- Eval Endpoints (gated by ENABLE_EVAL_ENDPOINTS) ----


@app.post("/api/eval/conversations")
async def eval_start_conversation(payload: EvalStartRequest) -> dict[str, Any]:
    _require_eval_enabled()
    db = _require_db()

    tms = TMSClient(api_key=payload.tms_api_key, db=db)
    try:
        ndr = await _fetch_ndr_for_awb(tms, payload.awb)
    except TMSError as exc:
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))

    conv_id, opening_text = await start_conversation(
        db=db,
        ndr=ndr,
        tms_api_key=payload.tms_api_key,
    )
    return {
        "conversation_id": conv_id,
        "messages": [{"text": opening_text}],
    }


@app.post("/api/eval/conversations/{conversation_id}/messages")
async def eval_send_message(conversation_id: str, payload: MessageRequest) -> dict[str, Any]:
    _require_eval_enabled()
    db = _require_db()

    try:
        replies = await handle_customer_message(
            db=db,
            conversation_id=conversation_id,
            customer_text=payload.text,
            via_voice=payload.via_voice,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"TMS write-back failed: {exc}")

    return {"messages": [{"text": text} for text in replies]}


# ---- Internal Endpoints for Express Website Backend ----


@app.post("/internal/ndr/sync")
async def internal_sync_new_ndrs() -> dict[str, Any]:
    """Sync newly created sandbox NDRs (from the tail pages of TMS feed) into MongoDB."""
    db = _require_db()
    if not settings.tms_api_key:
        return {"synced": 0, "latest_awb": None}

    tms = TMSClient(api_key=settings.tms_api_key, db=db)
    try:
        first_page = await tms.list_ndr(status="open", page=1, per_page=50)
    except TMSError as exc:
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))

    total = int(first_page.get("total") or 0)
    last_page = max(1, (total + 49) // 50)

    if last_page == 1:
        candidate_items = first_page.get("items") or first_page.get("data") or first_page.get("ndr_events") or []
    else:
        try:
            last_resp = await tms.list_ndr(status="open", page=last_page, per_page=50)
            candidate_items = last_resp.get("items") or last_resp.get("data") or last_resp.get("ndr_events") or []
        except TMSError:
            candidate_items = []

    synced = 0
    latest_awb: str | None = None
    for ndr in candidate_items:
        awb = ndr.get("awb", "")
        if not awb or not awb.startswith("DLVS") or awb.startswith("DLVSAMPLE"):
            continue
        latest_awb = awb
        existing = await db["conversations"].find_one({"awb": awb}, {"_id": 1})
        if not existing:
            await start_conversation(db=db, ndr=ndr, tms_api_key=settings.tms_api_key)
            synced += 1

    return {"synced": synced, "latest_awb": latest_awb}


@app.post("/internal/conversations/start")
async def internal_start_conversation(payload: InternalStartRequest) -> dict[str, Any]:
    db = _require_db()
    existing = await db["conversations"].find_one({"awb": payload.awb})
    if existing:
        return {
            "conversation_id": str(existing["_id"]),
            "awb": existing["awb"],
            "messages": [{"sender": m["sender"], "text": m["text"], "time": m["time"]} for m in existing.get("messages", [])],
        }

    tms = TMSClient(api_key=settings.tms_api_key, db=db)
    try:
        ndr = await _fetch_ndr_for_awb(tms, payload.awb)
    except TMSError as exc:
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))

    conv_id, opening_text = await start_conversation(db=db, ndr=ndr, tms_api_key=settings.tms_api_key)
    return {
        "conversation_id": conv_id,
        "awb": payload.awb,
        "messages": [{"sender": "agent", "text": opening_text}],
    }


@app.post("/internal/conversations/{conversation_id}/messages")
async def internal_send_message(conversation_id: str, payload: MessageRequest) -> dict[str, Any]:
    db = _require_db()
    if not ObjectId.is_valid(conversation_id):
        raise HTTPException(status_code=400, detail="Invalid conversation_id")

    try:
        replies = await handle_customer_message(
            db=db,
            conversation_id=conversation_id,
            customer_text=payload.text,
            via_voice=payload.via_voice,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"TMS error: {exc}")

    return {"messages": [{"sender": "agent", "text": text} for text in replies]}


@app.post("/internal/conversations/by-awb/{awb}/messages")
async def internal_send_message_by_awb(awb: str, payload: MessageRequest) -> dict[str, Any]:
    db = _require_db()
    existing = await db["conversations"].find_one({"awb": awb}, sort=[("created_at", -1)])
    if existing:
        conv_id = str(existing["_id"])
    else:
        tms = TMSClient(api_key=settings.tms_api_key, db=db)
        try:
            ndr = await _fetch_ndr_for_awb(tms, awb)
        except TMSError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
        conv_id, _ = await start_conversation(db=db, ndr=ndr, tms_api_key=settings.tms_api_key)

    try:
        replies = await handle_customer_message(
            db=db,
            conversation_id=conv_id,
            customer_text=payload.text,
        )
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"TMS error: {exc}")

    return {
        "conversation_id": conv_id,
        "messages": [{"sender": "agent", "text": text} for text in replies],
    }


@app.post("/internal/conversations/{conversation_id}/reminder")
async def internal_send_reminder(conversation_id: str) -> dict[str, Any]:
    db = _require_db()
    try:
        replies = await send_single_reminder(db=db, conversation_id=conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"messages": [{"sender": "agent", "text": text} for text in replies]}
