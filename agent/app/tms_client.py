import asyncio
import logging
import random
import time
from collections import deque
from typing import Any

import httpx
from bson import ObjectId

from app.config import settings
from app.db import build_event_doc

logger = logging.getLogger("agent.tms")


class TMSError(Exception):
    """Raised when the TMS API returns an unrecoverable error or exhausts retries."""

    def __init__(self, message: str, status_code: int | None = None, detail: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class TMSClient:
    """Async client for Delhivery's flaky TMS API with throttling, retries, and idempotency."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        db: Any = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        max_retries: int = 5,
        base_backoff: float = 0.4,
        max_requests_per_minute: int = 28,
    ) -> None:
        self.api_key = api_key if api_key is not None else settings.tms_api_key
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.db = db
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.max_requests_per_minute = max_requests_per_minute
        self._transport = transport
        self._request_timestamps: deque[float] = deque()
        self._throttle_lock = asyncio.Lock()

    async def _throttle(self) -> None:
        """Client-side sliding-window rate limiter to stay under 30 req/min."""
        if self.max_requests_per_minute <= 0:
            return

        async with self._throttle_lock:
            now = time.monotonic()
            window_start = now - 60.0
            while self._request_timestamps and self._request_timestamps[0] < window_start:
                self._request_timestamps.popleft()

            if len(self._request_timestamps) >= self.max_requests_per_minute:
                sleep_for = 60.0 - (now - self._request_timestamps[0]) + 0.05
                if sleep_for > 0:
                    logger.info("Rate limit throttle: sleeping %.2fs", sleep_for)
                    await asyncio.sleep(sleep_for)

            self._request_timestamps.append(time.monotonic())

    async def _log_retry_event(
        self,
        *,
        awb: str | None,
        conversation_id: str | None,
        attempt: int,
        reason: str,
        delay: float,
    ) -> None:
        if self.db is None or not awb or not conversation_id:
            return
        try:
            doc = build_event_doc(
                awb=awb,
                conversation_id=conversation_id,
                event_type="tms_write_retried",
                details={"attempt": attempt, "reason": reason, "delay_seconds": round(delay, 2)},
            )
            await self.db["events"].insert_one(doc)
        except Exception as exc:
            logger.warning("Failed to log tms_write_retried event: %s", exc)

    async def get_or_create_idempotency_key(
        self,
        *,
        awb: str,
        action: str,
        outcome_sig: str = "",
        conversation_id: str | None = None,
    ) -> str:
        """
        Return a deterministic idempotency key for (conversation_id, awb, action, outcome_sig)
        and persist it in MongoDB BEFORE making the write call so retries reuse the exact same key,
        while a genuine change (e.g. different date/slot) gets a distinct key.
        """
        sig = outcome_sig or action
        safe_sig = sig.replace(" ", "_").replace(":", "-")
        stable_key = (
            f"delhivery-{conversation_id}-{awb}-{safe_sig}"
            if conversation_id
            else f"delhivery-{awb}-{safe_sig}"
        )
        field_key = f"idempotency_keys.{safe_sig}"

        if self.db is not None and conversation_id:
            try:
                query_id: Any = ObjectId(conversation_id) if ObjectId.is_valid(conversation_id) else conversation_id
                existing = await self.db["conversations"].find_one(
                    {"_id": query_id},
                    {field_key: 1},
                )
                saved = (existing or {}).get("idempotency_keys", {}).get(safe_sig)
                if saved:
                    return saved

                await self.db["conversations"].update_one(
                    {"_id": query_id},
                    {"$set": {field_key: stable_key}},
                )
            except Exception as exc:
                logger.warning("Could not persist idempotency key in MongoDB: %s", exc)

        return stable_key

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        awb: str | None = None,
        conversation_id: str | None = None,
        verify_applied_fn: Any = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{self.base_url}{path}"
        last_error: Exception | None = None

        async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
            for attempt in range(self.max_retries + 1):
                if attempt > 0 and verify_applied_fn is not None:
                    try:
                        already_applied = await verify_applied_fn()
                        if already_applied is not None:
                            logger.info("TMS state already reflects write for %s; skipping duplicate retry", awb)
                            return already_applied
                    except Exception:
                        pass
                await self._throttle()
                try:
                    response = await client.request(
                        method,
                        url,
                        json=json_body,
                        params=params,
                        headers=headers,
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = exc
                    if attempt >= self.max_retries:
                        break
                    delay = self.base_backoff * (2**attempt) + random.uniform(0, 0.25 * (2**attempt))
                    logger.warning("TMS %s %s network/timeout error (%s), retry %d in %.2fs", method, path, exc, attempt + 1, delay)
                    await self._log_retry_event(
                        awb=awb,
                        conversation_id=conversation_id,
                        attempt=attempt + 1,
                        reason=type(exc).__name__,
                        delay=delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                if response.status_code == 429:
                    if attempt >= self.max_retries:
                        raise TMSError("TMS rate limit exceeded (429)", status_code=429, detail=response.text)
                    retry_after_raw = response.headers.get("Retry-After", "2")
                    try:
                        delay = max(float(retry_after_raw), 0.1)
                    except ValueError:
                        delay = 2.0
                    logger.warning("TMS 429 rate limit on %s %s, sleeping %.2fs", method, path, delay)
                    await self._log_retry_event(
                        awb=awb,
                        conversation_id=conversation_id,
                        attempt=attempt + 1,
                        reason="429_rate_limit",
                        delay=delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                if response.status_code >= 500:
                    if attempt >= self.max_retries:
                        raise TMSError(
                            f"TMS server error {response.status_code}",
                            status_code=response.status_code,
                            detail=response.text,
                        )
                    delay = self.base_backoff * (2**attempt) + random.uniform(0, 0.25 * (2**attempt))
                    logger.warning("TMS %d on %s %s, retry %d in %.2fs", response.status_code, method, path, attempt + 1, delay)
                    await self._log_retry_event(
                        awb=awb,
                        conversation_id=conversation_id,
                        attempt=attempt + 1,
                        reason=f"http_{response.status_code}",
                        delay=delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                if response.status_code >= 400:
                    try:
                        detail = response.json()
                    except Exception:
                        detail = response.text
                    raise TMSError(
                        f"TMS client error {response.status_code}: {detail}",
                        status_code=response.status_code,
                        detail=detail,
                    )

                if not response.content:
                    return {}
                return response.json()

        raise TMSError(f"TMS request failed after {self.max_retries} retries: {last_error}")

    # ---- Read endpoints ----

    async def list_ndr(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return await self._request("GET", "/v1/ndr", params=params)

    async def iter_all_ndr(self, *, status: str = "open", per_page: int = 50) -> list[dict[str, Any]]:
        """Paginate through GET /v1/ndr until next_page is null."""
        all_items: list[dict[str, Any]] = []
        page: int | None = 1
        while page is not None:
            data = await self.list_ndr(status=status, page=page, per_page=per_page)
            items = data.get("items") or data.get("data") or data.get("ndr_events") or []
            all_items.extend(items)
            page = data.get("next_page")
        return all_items

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/shipments/{awb}")

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/pincodes/{pincode}")

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str = "CUSTOMER_NOT_REACHABLE",
        language: str = "hinglish",
        customer_name: str = "Priya",
    ) -> dict[str, Any]:
        """Create a fresh unique NDR in the Delhivery TMS sandbox."""
        return await self._request(
            "POST",
            "/v1/sandbox/ndr",
            json={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )

    # ---- Write endpoints (always idempotent) ----

    async def schedule_reattempt(
        self,
        *,
        awb: str,
        date: str,
        slot: str,
        note: str = "",
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        outcome_sig = f"reattempt-{date}-{slot}"
        key = await self.get_or_create_idempotency_key(
            awb=awb, action="reattempt", outcome_sig=outcome_sig, conversation_id=conversation_id
        )

        async def _verify_reattempt():
            ship = await self.get_shipment(awb)
            if self.shipment_has_outcome(ship, {"action": "reattempt", "date": date, "slot": slot}):
                return ship
            return None

        return await self._request(
            "POST",
            f"/v1/shipments/{awb}/reattempt",
            json_body={"date": date, "slot": slot, "note": note},
            idempotency_key=key,
            awb=awb,
            conversation_id=conversation_id,
            verify_applied_fn=_verify_reattempt,
        )

    async def update_address(
        self,
        *,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        outcome_sig = f"address_update-{pincode}"
        key = await self.get_or_create_idempotency_key(
            awb=awb, action="address_update", outcome_sig=outcome_sig, conversation_id=conversation_id
        )
        return await self._request(
            "POST",
            f"/v1/shipments/{awb}/address",
            json_body={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key=key,
            awb=awb,
            conversation_id=conversation_id,
        )

    async def switch_to_prepaid(
        self,
        *,
        awb: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        key = await self.get_or_create_idempotency_key(
            awb=awb, action="prepaid_switch", outcome_sig="prepaid_switch", conversation_id=conversation_id
        )
        return await self._request(
            "POST",
            f"/v1/shipments/{awb}/payment-mode",
            json_body={"mode": "prepaid"},
            idempotency_key=key,
            awb=awb,
            conversation_id=conversation_id,
        )

    async def confirm_rto(
        self,
        *,
        awb: str,
        reason: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        key = await self.get_or_create_idempotency_key(
            awb=awb, action="rto", outcome_sig="rto", conversation_id=conversation_id
        )
        return await self._request(
            "POST",
            f"/v1/shipments/{awb}/rto",
            json_body={"reason": reason},
            idempotency_key=key,
            awb=awb,
            conversation_id=conversation_id,
        )

    async def opt_out(
        self,
        *,
        awb: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        key = await self.get_or_create_idempotency_key(
            awb=awb, action="opt_out", outcome_sig="opt_out", conversation_id=conversation_id
        )
        return await self._request(
            "POST",
            f"/v1/shipments/{awb}/opt-out",
            json_body={},
            idempotency_key=key,
            awb=awb,
            conversation_id=conversation_id,
        )

    @staticmethod
    def shipment_has_outcome(shipment: dict[str, Any] | None, outcome: dict[str, Any]) -> bool:
        """Check if a TMS shipment response already reflects the given outcome."""
        if not shipment or not isinstance(shipment, dict):
            return False
        action = outcome.get("action")
        if action == "reattempt":
            reattempt = shipment.get("reattempt") or {}
            if reattempt.get("date") == outcome.get("date") and reattempt.get("slot") == outcome.get("slot"):
                return True
            for item in shipment.get("timeline") or []:
                if (
                    isinstance(item, dict)
                    and item.get("date") == outcome.get("date")
                    and item.get("slot") == outcome.get("slot")
                ):
                    return True
        elif action == "address_update":
            addr = shipment.get("address") or {}
            if (
                addr.get("pincode") == outcome.get("pincode")
                and addr.get("line1") == outcome.get("line1")
            ):
                return True
        elif action == "prepaid":
            if str(shipment.get("payment_mode", "")).lower() == "prepaid":
                return True
        elif action == "rto":
            if "rto" in str(shipment.get("status", "")).lower():
                return True
        return False

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str = "en",
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/sandbox/ndr",
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
