import asyncio
import html
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, quote

from bson import ObjectId
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel

from app.agent_service import (
    _oid,
    handle_customer_message,
    log_event,
    poll_new_ndrs,
    process_due_reminders,
    process_due_voice_calls,
    send_single_reminder,
    start_conversation,
    utc_now,
)
from app.config import settings
from app.db import close_db, connect_db, get_db, is_db_connected
from app.tms_client import TMSClient, TMSError
from app.voice_state_machine import handle_voice_turn
from app.twilio_voice import (
    build_gather_xml,
    build_greeting_text,
    build_say_hangup_xml,
    build_say_redirect_xml,
    normalize_spoken_pincode_digits,
    sanitize_for_speech,
    select_polly_voice,
)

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


async def _voice_call_scheduler_loop():
    """Background loop that triggers automatic outbound voice calls after no-reply timeout."""
    while True:
        try:
            if settings.enable_auto_voice_call:
                db = get_db()
                if db is not None:
                    await process_due_voice_calls(db=db)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Voice call scheduler iteration failed: %s", exc)
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await connect_db()
    reminder_task = asyncio.create_task(_reminder_scheduler_loop())
    polling_task = asyncio.create_task(_ndr_polling_loop())
    voice_task = asyncio.create_task(_voice_call_scheduler_loop())
    try:
        yield
    finally:
        reminder_task.cancel()
        polling_task.cancel()
        voice_task.cancel()
        for task in (reminder_task, polling_task, voice_task):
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


_TERMINAL_VOICE_STATUSES = {
    "rescheduled",
    "address_updated",
    "prepaid_switch",
    "rto_confirmed",
    "human_takeover",
    "opted_out",
    "completed",
}
_VOICE_MAX_TURNS = 14
_VOICE_POLL_WAIT_SEC = 0.5
_VOICE_MAX_WAITS = 8
_VOICE_JOBS: dict[str, asyncio.Task[str]] = {}


def _public_base_url(request: Request) -> str:
    configured = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    if host:
        return f"{proto}://{host}".rstrip("/")
    return "https://3-105-92-30.sslip.io"


def _mask_sid(sid: str) -> str:
    s = (sid or "").strip()
    if len(s) <= 8:
        return s or "-"
    return f"{s[:4]}...{s[-4:]}"


def _voice_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}{path}"


def _reprompt_gather_xml(base_url: str, awb: str, turn: int) -> str:
    action_url = _voice_url(base_url, f"/twilio/voice/respond?awb={quote(awb, safe='')}&turn={turn}")
    return build_gather_xml(
        "माफ़ कीजिए, मुझे आपकी बात ठीक से समझ नहीं आई। कृपया एक बार फिर बताइए, हम आपका ऑर्डर कब डिलीवर करें?",
        action_url=action_url,
        redirect_url=action_url,
    )


async def _parse_twilio_form(request: Request) -> dict[str, str]:
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    parsed = parse_qs(raw_body, keep_blank_values=True)
    return {k: (v[0] if v else "") for k, v in parsed.items()}


async def _get_or_create_voice_conversation(db: Any, awb: str) -> dict[str, Any] | None:
    conv = await db["conversations"].find_one({"awb": awb})
    if conv:
        return conv
    tms = TMSClient(db=db)
    ndr = await _fetch_ndr_for_awb(tms, awb)
    conv_id, _ = await start_conversation(db=db, ndr=ndr)
    return await db["conversations"].find_one({"_id": _oid(conv_id)})


async def _process_voice_turn(
    *,
    base_url: str,
    awb: str,
    turn: int,
    speech_result: str,
    confidence: float | None,
    call_sid: str,
) -> str:
    """Run deterministic voice slot-filling state machine and return TwiML XML."""
    db = _require_db()
    conv = await _get_or_create_voice_conversation(db, awb)
    if not conv:
        return _reprompt_gather_xml(base_url, awb, turn)

    reply_text, is_terminal, voice_lang = await handle_voice_turn(
        db=db,
        conv=conv,
        speech_result=speech_result,
        confidence=confidence,
        call_sid=call_sid,
    )

    spoken = sanitize_for_speech(reply_text)
    lang_tag = "ta-IN" if voice_lang == "ta" else "en-IN" if voice_lang == "en" else "hi-IN"

    if is_terminal or turn >= _VOICE_MAX_TURNS:
        if is_terminal:
            return build_say_hangup_xml(spoken, language=lang_tag)
        # Max turns reached without terminal confirmation -> polite escalation hangup
        await db["conversations"].update_one(
            {"_id": conv["_id"]},
            {
                "$set": {
                    "human_takeover": True,
                    "status": "human_takeover",
                    "call_outcome": "human_takeover",
                    "voice_status": "completed",
                    "call_status": "completed",
                    "call_ended_at": utc_now(),
                    "updated_at": utc_now(),
                }
            },
        )
        return build_say_hangup_xml(
            "हमारी टीम आपसे जल्द ही कॉल करके सहायता करेगी। धन्यवाद।",
            language="hi-IN",
        )

    next_url = _voice_url(base_url, f"/twilio/voice/respond?awb={quote(awb, safe='')}&turn={turn + 1}")
    return build_gather_xml(spoken, action_url=next_url, language=lang_tag)


@app.api_route("/twilio/voice/minimal", methods=["GET", "POST"])
async def twilio_voice_minimal(request: Request) -> Response:
    started = time.perf_counter()
    base_url = _public_base_url(request)
    action_url = _voice_url(base_url, "/twilio/voice/minimal/respond")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Gather input="speech" language="hi-IN" speechTimeout="auto" timeout="8" '
        f'actionOnEmptyResult="true" method="POST" action="{html.escape(action_url, quote=True)}">\n'
        '    <Say language="hi-IN">नमस्ते, यह आवाज़ टेस्ट है। कृपया कुछ बोलिए।</Say>\n'
        "  </Gather>\n"
        '  <Say language="hi-IN">कोई आवाज़ नहीं मिली। धन्यवाद।</Say>\n'
        "</Response>"
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info("Twilio hit /twilio/voice/minimal method=%s speech_len=0 status=200 elapsed_ms=%d", request.method, elapsed_ms)
    return Response(content=xml, media_type="application/xml", status_code=200)


@app.post("/twilio/voice/minimal/respond")
async def twilio_voice_minimal_respond(request: Request) -> Response:
    started = time.perf_counter()
    base_url = _public_base_url(request)
    action_url = _voice_url(base_url, "/twilio/voice/minimal/respond")
    form = await _parse_twilio_form(request)
    speech_result = (form.get("SpeechResult") or "").strip()
    call_sid = _mask_sid(form.get("CallSid") or "")

    if speech_result:
        say_line = f"आपने कहा, {html.escape(speech_result)}. कुछ और बोलिए।"
    else:
        say_line = "आवाज़ नहीं मिली। कृपया फिर से बोलिए।"

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Gather input="speech" language="hi-IN" speechTimeout="auto" timeout="8" '
        f'actionOnEmptyResult="true" method="POST" action="{html.escape(action_url, quote=True)}">\n'
        f'    <Say language="hi-IN">{say_line}</Say>\n'
        "  </Gather>\n"
        '  <Say language="hi-IN">कोई आवाज़ नहीं मिली। धन्यवाद।</Say>\n'
        "</Response>"
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    logger.info(
        "Twilio hit /twilio/voice/minimal/respond method=POST call_sid=%s speech_len=%d status=200 elapsed_ms=%d",
        call_sid,
        len(speech_result),
        elapsed_ms,
    )
    return Response(content=xml, media_type="application/xml", status_code=200)


@app.api_route("/twilio/voice", methods=["GET", "POST"])
async def twilio_voice_entry(request: Request) -> Response:
    started = time.perf_counter()
    base_url = _public_base_url(request)
    try:
        form = await _parse_twilio_form(request) if request.method == "POST" else {}
        awb = (request.query_params.get("awb") or form.get("awb") or "").strip()
        call_sid = (form.get("CallSid") or request.query_params.get("CallSid") or "").strip()
        if not awb:
            xml = build_say_hangup_xml(
                "माफ़ कीजिए, ऑर्डर की जानकारी नहीं मिल पाई। हमारी टीम आपसे जल्द संपर्क करेगी। धन्यवाद।"
            )
            logger.info("Twilio hit /twilio/voice method=%s awb=- call_sid=%s speech_len=0 status=200 elapsed_ms=%d", request.method, _mask_sid(call_sid), int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        db = _require_db()
        conv = await _get_or_create_voice_conversation(db, awb)
        if not conv:
            xml = build_say_hangup_xml(
                "माफ़ कीजिए, ऑर्डर की जानकारी नहीं मिल पाई। हमारी टीम आपसे जल्द संपर्क करेगी। धन्यवाद।"
            )
            logger.info("Twilio hit /twilio/voice method=%s awb=%s call_sid=%s speech_len=0 status=200 elapsed_ms=%d", request.method, awb, _mask_sid(call_sid), int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        if call_sid:
            await db["conversations"].update_one(
                {"_id": conv["_id"]},
                {"$set": {"call_sid": call_sid, "call_status": "in-progress", "updated_at": utc_now()}},
            )

        greeting = build_greeting_text(conv.get("customer_name"), conv.get("brand"), conv.get("failure_reason"))
        action_url = _voice_url(base_url, f"/twilio/voice/respond?awb={quote(awb, safe='')}&turn=1")
        xml = build_gather_xml(greeting, action_url=action_url)
        logger.info("Twilio hit /twilio/voice method=%s awb=%s call_sid=%s speech_len=0 status=200 elapsed_ms=%d", request.method, awb, _mask_sid(call_sid), int((time.perf_counter() - started) * 1000))
        return Response(content=xml, media_type="application/xml", status_code=200)
    except Exception as exc:
        logger.exception("Twilio /twilio/voice error: %s", exc)
        xml = build_say_hangup_xml(
            "माफ़ कीजिए, अभी तकनीकी दिक्कत आ रही है। हमारी टीम आपसे जल्द संपर्क करेगी। धन्यवाद।"
        )
        logger.info("Twilio hit /twilio/voice method=%s status=200 elapsed_ms=%d (fallback)", request.method, int((time.perf_counter() - started) * 1000))
        return Response(content=xml, media_type="application/xml", status_code=200)


@app.post("/twilio/voice/respond")
async def twilio_voice_respond(request: Request) -> Response:
    started = time.perf_counter()
    base_url = _public_base_url(request)
    awb = (request.query_params.get("awb") or "").strip()
    try:
        turn = int(request.query_params.get("turn") or "1")
    except ValueError:
        turn = 1

    speech_len = 0
    call_sid = ""
    try:
        form = await _parse_twilio_form(request)
        awb = (awb or form.get("awb") or "").strip()
        speech_result = (form.get("SpeechResult") or "").strip()
        speech_len = len(speech_result)
        confidence_raw = (form.get("Confidence") or "").strip()
        call_sid = (form.get("CallSid") or "").strip()

        confidence: float | None = None
        if confidence_raw:
            try:
                confidence = float(confidence_raw)
            except ValueError:
                confidence = None

        if not awb:
            xml = build_say_hangup_xml(
                "माफ़ कीजिए, ऑर्डर की जानकारी नहीं मिल पाई। हमारी टीम आपसे जल्द संपर्क करेगी। धन्यवाद।"
            )
            logger.info("Twilio hit /twilio/voice/respond method=POST awb=- turn=%d call_sid=%s speech_len=%d status=200 elapsed_ms=%d", turn, _mask_sid(call_sid), speech_len, int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        db = _require_db()
        conv = await _get_or_create_voice_conversation(db, awb)
        if not conv:
            xml = _reprompt_gather_xml(base_url, awb, turn)
            logger.info("Twilio hit /twilio/voice/respond method=POST awb=%s turn=%d call_sid=%s speech_len=%d status=200 elapsed_ms=%d", awb, turn, _mask_sid(call_sid), speech_len, int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        conv_id = str(conv["_id"])

        if not speech_result:
            empty_count = int(conv.get("voice_empty_count") or 0) + 1
            if empty_count <= 2:
                await db["conversations"].update_one(
                    {"_id": conv["_id"]},
                    {"$set": {"voice_empty_count": empty_count, "updated_at": utc_now()}},
                )
                reprompt = (
                    "माफ़ कीजिए, मुझे आपकी आवाज़ सुनाई नहीं दी। "
                    "कृपया बताइए, हम आपका ऑर्डर कब डिलीवर करें या क्या पते में कोई बदलाव है?"
                )
                next_url = _voice_url(base_url, f"/twilio/voice/respond?awb={quote(awb, safe='')}&turn={turn + 1}")
                xml = build_gather_xml(reprompt, action_url=next_url)
                logger.info("Twilio hit /twilio/voice/respond method=POST awb=%s turn=%d call_sid=%s speech_len=0 status=200 elapsed_ms=%d", awb, turn, _mask_sid(call_sid), int((time.perf_counter() - started) * 1000))
                return Response(content=xml, media_type="application/xml", status_code=200)

            now = utc_now()
            await db["conversations"].update_one(
                {"_id": conv["_id"]},
                {
                    "$set": {
                        "voice_empty_count": empty_count,
                        "call_outcome": "no_input",
                        "call_status": "completed",
                        "call_ended_at": now,
                        "human_takeover": True,
                        "status": "human_takeover",
                        "updated_at": now,
                        **({"call_sid": call_sid} if call_sid else {}),
                    }
                },
            )
            await log_event(
                db,
                awb=awb,
                conversation_id=conv_id,
                event_type="voice_no_input",
                details={"empty_count": empty_count, "call_sid": _mask_sid(call_sid)},
            )
            xml = build_say_hangup_xml(
                "माफ़ कीजिए, आपकी आवाज़ नहीं मिल पाई। हमारी टीम आपसे जल्द ही कॉल करके संपर्क करेगी। धन्यवाद।"
            )
            logger.info("Twilio hit /twilio/voice/respond method=POST awb=%s turn=%d call_sid=%s speech_len=0 status=200 elapsed_ms=%d (no_input)", awb, turn, _mask_sid(call_sid), int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        job_id = uuid.uuid4().hex[:12]
        task = asyncio.create_task(
            _process_voice_turn(
                base_url=base_url,
                awb=awb,
                turn=turn,
                speech_result=speech_result,
                confidence=confidence,
                call_sid=call_sid,
            )
        )
        _VOICE_JOBS[job_id] = task

        wait_url = _voice_url(
            base_url,
            f"/twilio/voice/wait?awb={quote(awb, safe='')}&turn={turn}&job={job_id}&w=1",
        )
        xml = build_say_redirect_xml("एक सेकंड, मैं चेक करके बताती हूँ।", wait_url, method="GET")
        logger.info("Twilio hit /twilio/voice/respond method=POST awb=%s turn=%d call_sid=%s speech_len=%d status=200 elapsed_ms=%d (redirect_wait)", awb, turn, _mask_sid(call_sid), speech_len, int((time.perf_counter() - started) * 1000))
        return Response(content=xml, media_type="application/xml", status_code=200)
    except Exception as exc:
        logger.exception("Twilio /twilio/voice/respond error: %s", exc)
        xml = _reprompt_gather_xml(base_url, awb or "unknown", turn)
        logger.info("Twilio hit /twilio/voice/respond method=POST awb=%s turn=%d call_sid=%s speech_len=%d status=200 elapsed_ms=%d (error_reprompt)", awb or "-", turn, _mask_sid(call_sid), speech_len, int((time.perf_counter() - started) * 1000))
        return Response(content=xml, media_type="application/xml", status_code=200)


@app.api_route("/twilio/voice/wait", methods=["GET", "POST"])
async def twilio_voice_wait(request: Request) -> Response:
    started = time.perf_counter()
    base_url = _public_base_url(request)
    awb = (request.query_params.get("awb") or "").strip()
    job_id = (request.query_params.get("job") or "").strip()
    try:
        turn = int(request.query_params.get("turn") or "1")
    except ValueError:
        turn = 1
    try:
        wait_num = int(request.query_params.get("w") or "1")
    except ValueError:
        wait_num = 1

    try:
        task = _VOICE_JOBS.get(job_id)
        if task is None:
            xml = _reprompt_gather_xml(base_url, awb, turn)
            logger.info("Twilio hit /twilio/voice/wait method=%s awb=%s turn=%d w=%d speech_len=0 status=200 elapsed_ms=%d (job_missing)", request.method, awb or "-", turn, wait_num, int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)

        try:
            xml = await asyncio.wait_for(asyncio.shield(task), timeout=_VOICE_POLL_WAIT_SEC)
            _VOICE_JOBS.pop(job_id, None)
            logger.info("Twilio hit /twilio/voice/wait method=%s awb=%s turn=%d w=%d speech_len=0 status=200 elapsed_ms=%d (ready)", request.method, awb or "-", turn, wait_num, int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)
        except asyncio.TimeoutError:
            if wait_num >= _VOICE_MAX_WAITS:
                _VOICE_JOBS.pop(job_id, None)
                xml = _reprompt_gather_xml(base_url, awb, turn)
                logger.info("Twilio hit /twilio/voice/wait method=%s awb=%s turn=%d w=%d speech_len=0 status=200 elapsed_ms=%d (max_waits)", request.method, awb or "-", turn, wait_num, int((time.perf_counter() - started) * 1000))
                return Response(content=xml, media_type="application/xml", status_code=200)
            next_wait_url = _voice_url(
                base_url,
                f"/twilio/voice/wait?awb={quote(awb, safe='')}&turn={turn}&job={job_id}&w={wait_num + 1}",
            )
            xml = build_say_redirect_xml("बस एक पल और, जानकारी चेक हो रही है।", next_wait_url, method="GET")
            logger.info("Twilio hit /twilio/voice/wait method=%s awb=%s turn=%d w=%d speech_len=0 status=200 elapsed_ms=%d (still_waiting)", request.method, awb or "-", turn, wait_num, int((time.perf_counter() - started) * 1000))
            return Response(content=xml, media_type="application/xml", status_code=200)
    except Exception as exc:
        logger.exception("Twilio /twilio/voice/wait error: %s", exc)
        _VOICE_JOBS.pop(job_id, None)
        xml = _reprompt_gather_xml(base_url, awb or "unknown", turn)
        logger.info("Twilio hit /twilio/voice/wait method=%s awb=%s turn=%d w=%d speech_len=0 status=200 elapsed_ms=%d (error_reprompt)", request.method, awb or "-", turn, wait_num, int((time.perf_counter() - started) * 1000))
        return Response(content=xml, media_type="application/xml", status_code=200)


@app.post("/twilio/voice/status")
async def twilio_voice_status(request: Request) -> dict[str, str]:
    try:
        form = await _parse_twilio_form(request)
        call_sid = (form.get("CallSid") or "").strip()
        call_status = (form.get("CallStatus") or "").strip()
        duration_raw = (form.get("CallDuration") or "").strip()
        logger.info("Twilio voice status CallSid=%s CallStatus=%s CallDuration=%s", call_sid or "-", call_status or "-", duration_raw or "-")

        if call_sid and is_db_connected():
            db = get_db()
            update_fields: dict[str, Any] = {"updated_at": utc_now()}
            if call_status:
                update_fields["call_status"] = call_status
            if duration_raw.isdigit():
                update_fields["call_duration"] = int(duration_raw)
            if call_status in {"completed", "busy", "no-answer", "failed", "canceled"}:
                update_fields["call_ended_at"] = utc_now()
                update_fields["voice_status"] = "completed" if call_status == "completed" else call_status
            await db["conversations"].update_one({"call_sid": call_sid}, {"$set": update_fields})
    except Exception as exc:
        logger.exception("Twilio /twilio/voice/status error: %s", exc)
    return {"status": "ok"}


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


@app.post("/internal/sandbox/ndr")
async def internal_create_demo_ndr() -> dict[str, Any]:
    """Create a fresh unique sandbox NDR and start a clean conversation for a visitor."""
    db = _require_db()
    ndr: dict[str, Any] | None = None
    if settings.tms_api_key:
        tms = TMSClient(api_key=settings.tms_api_key, db=db, timeout=4.0, max_retries=1)
        try:
            ndr = await tms.create_sandbox_ndr(
                reason_code="CUSTOMER_NOT_REACHABLE",
                language="hinglish",
                customer_name="Priya",
            )
        except TMSError as exc:
            logger.warning("TMS sandbox NDR create failed (%s); using local demo NDR fallback", exc)

    if not ndr or not str(ndr.get("awb") or "").strip():
        ndr = {
            "awb": f"DLVDEMO{uuid.uuid4().hex[:6].upper()}",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "brand": "Wakefit",
            "cod_amount": 399,
            "customer": {"name": "Priya", "phone": "******1521", "preferred_language": "hinglish"},
            "address": {"city": "Pune"},
        }

    awb = str(ndr["awb"]).strip()
    conv_id, _opening = await start_conversation(db=db, ndr=ndr, tms_api_key=settings.tms_api_key)
    return {"awb": awb, "conversation_id": conv_id}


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
