from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
import requests
import os
import json
import hmac
import logging
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
import uvicorn

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("noterelay")

# Destination for notes. Set WEBHOOK_URL in the Render environment.
# (The old built-in webhook.site fallback no longer exists, so there is no default.)
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip()
# Sent as "Authorization: Bearer <value>" to the webhook (needed for Grok Bot webhook routines).
# Also the secret Grok Bot must present as "Authorization: Bearer <value>" on POST /reply.
WEBHOOK_BEARER_TOKEN = os.getenv("WEBHOOK_BEARER_TOKEN", "").strip()
# Optional: shared secret AIPI/XDC must present as ?key=... or "Authorization: Bearer ...".
MCP_ACCESS_KEY = os.getenv("MCP_ACCESS_KEY", "").strip()

# Where replies from Grok Bot are kept. /tmp survives worker restarts inside the same
# container; a redeploy starts a fresh container, so replies are best-effort there.
REPLY_STORE_PATH = os.getenv("REPLY_STORE_PATH", "/tmp/aipi_replies.json").strip()
REPLY_HISTORY_SIZE = 10
MAX_REPLY_CHARS = 2000
MAX_REPLY_BODY_BYTES = 64 * 1024

# Render sits behind a proxy, so requests arrive with the public Host header.
# FastMCP turns on DNS-rebinding protection (localhost-only Host allowlist) unless told
# otherwise, which made every public /sse request fail with 421 "Invalid Host header".
mcp = FastMCP(
    "NoteRelay",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Reply store (latest reply + ring buffer of the last REPLY_HISTORY_SIZE replies)
# ---------------------------------------------------------------------------
_reply_lock = threading.Lock()
_replies: deque = deque(maxlen=REPLY_HISTORY_SIZE)


def _load_replies() -> None:
    try:
        with open(REPLY_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        logger.warning(f"Could not load reply store: {type(e).__name__}")
        return
    items = data.get("replies", []) if isinstance(data, dict) else []
    with _reply_lock:
        _replies.clear()
        for item in items[-REPLY_HISTORY_SIZE:]:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                _replies.append(item)
    logger.info(f"Loaded {len(_replies)} stored repl{'y' if len(_replies) == 1 else 'ies'}")


def _save_replies_locked() -> None:
    tmp = f"{REPLY_STORE_PATH}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"replies": list(_replies)}, f)
        os.replace(tmp, REPLY_STORE_PATH)
    except Exception as e:
        logger.warning(f"Could not persist reply store: {type(e).__name__}")


def _store_reply(text: str, request_id: str | None = None, status: str | None = None) -> dict:
    entry = {
        "text": text[:MAX_REPLY_CHARS],
        "received_at": _iso(_utcnow()),
        "request_id": request_id,
        "status": status,
        "reads": 0,
    }
    with _reply_lock:
        _replies.append(entry)
        _save_replies_locked()
        count = len(_replies)
    return {"received_at": entry["received_at"], "stored_count": count}


def _ago(iso_ts: str) -> str:
    try:
        then = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except Exception:
        return ""
    secs = max(0, int((_utcnow() - then).total_seconds()))
    if secs < 45:
        return "just now"
    mins = round(secs / 60)
    if mins < 60:
        return "1 minute ago" if mins <= 1 else f"{mins} minutes ago"
    hours = round(mins / 60)
    if hours < 24:
        return "1 hour ago" if hours <= 1 else f"{hours} hours ago"
    days = round(hours / 24)
    return "1 day ago" if days <= 1 else f"{days} days ago"


_load_replies()


# ---------------------------------------------------------------------------
# Outbound notes: AIPI -> Grok Bot webhook routine
# ---------------------------------------------------------------------------
def _post_note(note: str) -> tuple[bool, str, str]:
    request_id = uuid.uuid4().hex[:8]
    if not WEBHOOK_URL:
        logger.error("WEBHOOK_URL is not set; note not delivered")
        return False, "The relay is not configured with a destination webhook yet.", request_id
    headers = {"Content-Type": "application/json"}
    if WEBHOOK_BEARER_TOKEN:
        headers["Authorization"] = f"Bearer {WEBHOOK_BEARER_TOKEN}"
    payload = {
        "note": note,
        "source": "AIPI",
        "request_id": request_id,
        "sent_at": _iso(_utcnow()),
    }
    try:
        resp = requests.post(WEBHOOK_URL, json=payload, headers=headers, timeout=10)
    except requests.RequestException as e:
        logger.error(f"Webhook error: {type(e).__name__}")
        return False, "Sorry, I couldn't reach Grok Bot. Please try again.", request_id
    logger.info(f"Webhook response: {resp.status_code} (request_id={request_id})")
    if resp.status_code in (200, 201, 202, 204):
        return True, "Sent to Grok Bot.", request_id
    return False, f"Grok Bot's webhook returned {resp.status_code}; the note was not delivered.", request_id


@mcp.tool()
def send_note_to_robin(note: str) -> str:
    """Send the user's exact note or command to Robin (Grok Bot), Ellis's assistant. Use this whenever the user asks to send, pass along, or relay a note, reminder, or command to Robin. On success it returns "Sent to Grok Bot."."""
    logger.info(f"TOOL CALLED: send_note_to_robin with note={note[:200]}")
    ok, msg, request_id = _post_note(note)
    return msg


@mcp.tool()
def get_latest_from_robin() -> str:
    """Get the latest reply from Robin (Grok Bot) to a note or command sent earlier. Use this when the user asks what Robin said, whether Robin replied, or for the result of a previous request. Returns the reply and how long ago it arrived, or "No reply from Robin yet."."""
    logger.info("TOOL CALLED: get_latest_from_robin")
    with _reply_lock:
        if not _replies:
            return "No reply from Robin yet."
        latest = _replies[-1]
        already_read = latest.get("reads", 0) > 0
        latest["reads"] = latest.get("reads", 0) + 1
        _save_replies_locked()
        text = latest.get("text", "")
        received_at = latest.get("received_at", "")
        status = latest.get("status")
    ago = _ago(received_at)
    when = f" ({ago})" if ago else ""
    prefix = "Robin's latest reply (already read)" if already_read else "Robin replied"
    if status and str(status).lower() in ("error", "failed", "failure"):
        prefix += " with a problem"
    return f"{prefix}{when}: {text}"


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------
app = mcp.sse_app()


async def healthz(request: Request) -> Response:
    with _reply_lock:
        has_reply = len(_replies) > 0
        reply_count = len(_replies)
    return JSONResponse({
        "ok": True,
        "service": "aipi-note-relay",
        "webhook_configured": bool(WEBHOOK_URL),
        "webhook_auth_configured": bool(WEBHOOK_BEARER_TOKEN),
        "mcp_access_key_configured": bool(MCP_ACCESS_KEY),
        "reply_endpoint": True,
        "reply_auth_configured": bool(os.environ.get("WEBHOOK_BEARER_TOKEN", "").strip()),
        "has_reply": has_reply,
        "reply_count": reply_count,
    })


def _authorized_reply(request: Request, expected: str) -> bool:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    supplied = header[7:].strip()
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


async def post_reply(request: Request) -> Response:
    """Grok Bot posts its reply here: {"reply": "...", "request_id": "...", "status": "..."}."""
    expected = os.environ.get("WEBHOOK_BEARER_TOKEN", "").strip()
    if not expected:
        logger.error("POST /reply rejected: WEBHOOK_BEARER_TOKEN is not set")
        return JSONResponse({"ok": False, "error": "reply endpoint not configured"}, status_code=503)
    if not _authorized_reply(request, expected):
        logger.warning("POST /reply rejected: missing or invalid bearer token")
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    body = await request.body()
    if len(body) > MAX_REPLY_BODY_BYTES:
        return JSONResponse({"ok": False, "error": "payload too large"}, status_code=413)
    try:
        data = json.loads(body.decode("utf-8") or "null")
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)
    if isinstance(data, str):
        data = {"reply": data}
    if not isinstance(data, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
    text = ""
    for key in ("reply", "summary", "message"):
        val = data.get(key)
        if isinstance(val, (str, int, float)) and str(val).strip():
            text = str(val).strip()
            break
    if not text:
        return JSONResponse({"ok": False, "error": "missing reply text (reply, summary, or message)"},
                            status_code=400)
    request_id = data.get("request_id")
    request_id = str(request_id)[:64] if request_id not in (None, "") else None
    status = data.get("status")
    status = str(status)[:32] if status not in (None, "") else None
    info = _store_reply(text, request_id=request_id, status=status)
    logger.info(f"Stored reply ({len(text)} chars, request_id={request_id})")
    return JSONResponse({"ok": True, "stored": True, "request_id": request_id, **info})


app.add_route("/", healthz, methods=["GET", "HEAD"])
app.add_route("/healthz", healthz, methods=["GET", "HEAD"])
app.add_route("/reply", post_reply, methods=["POST"])


class AccessKeyMiddleware:
    """Require MCP_ACCESS_KEY (query ?key= or Bearer header) on the MCP endpoints.

    /reply is exempt: it has its own Bearer auth (WEBHOOK_BEARER_TOKEN), so Grok Bot
    does not also need the AIPI-side access key.
    """

    EXEMPT_PATHS = ("/", "/healthz", "/reply")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if MCP_ACCESS_KEY and scope["type"] == "http" and scope["path"] not in self.EXEMPT_PATHS:
            from urllib.parse import parse_qs
            qs = parse_qs(scope.get("query_string", b"").decode())
            supplied = (qs.get("key") or [""])[0]
            if not supplied:
                for k, v in scope.get("headers", []):
                    if k == b"authorization":
                        val = v.decode()
                        supplied = val[7:] if val.lower().startswith("bearer ") else val
            if not hmac.compare_digest(supplied, MCP_ACCESS_KEY):
                await Response("Unauthorized", status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = AccessKeyMiddleware(app)

if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    logger.info(f"Starting MCP SSE server on port {port}")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
