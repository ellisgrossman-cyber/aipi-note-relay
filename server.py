from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
import requests
import os
import json
import logging
import uvicorn

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("noterelay")

# Destination for notes. Set WEBHOOK_URL in the Render environment.
# (The old built-in webhook.site fallback no longer exists, so there is no default.)
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip()
# Optional: sent as "Authorization: Bearer <value>" (needed for Grok Bot webhook routines).
WEBHOOK_BEARER_TOKEN = os.getenv("WEBHOOK_BEARER_TOKEN", "").strip()
# Optional: shared secret AIPI/XDC must present as ?key=... or "Authorization: Bearer ...".
MCP_ACCESS_KEY = os.getenv("MCP_ACCESS_KEY", "").strip()

# Render sits behind a proxy, so requests arrive with the public Host header.
# FastMCP turns on DNS-rebinding protection (localhost-only Host allowlist) unless told
# otherwise, which made every public /sse request fail with 421 "Invalid Host header".
mcp = FastMCP(
    "NoteRelay",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _post_note(note: str) -> tuple[bool, str]:
    if not WEBHOOK_URL:
        logger.error("WEBHOOK_URL is not set; note not delivered")
        return False, "The relay is not configured with a destination webhook yet."
    headers = {"Content-Type": "application/json"}
    if WEBHOOK_BEARER_TOKEN:
        headers["Authorization"] = f"Bearer {WEBHOOK_BEARER_TOKEN}"
    try:
        resp = requests.post(
            WEBHOOK_URL,
            json={"note": note, "source": "AIPI"},
            headers=headers,
            timeout=10,
        )
    except requests.RequestException as e:
        logger.error(f"Webhook error: {type(e).__name__}")
        return False, "Could not reach Robin's webhook."
    logger.info(f"Webhook response: {resp.status_code}")
    if resp.status_code in (200, 201, 202, 204):
        return True, "Note successfully sent to Robin."
    return False, f"Robin's webhook returned {resp.status_code}; the note was not delivered."


@mcp.tool()
def send_note_to_robin(note: str) -> str:
    """Send the user's exact note or command to Robin, Ellis's assistant. Use this whenever the user asks to send, pass along, or relay a note, reminder, or command to Robin."""
    logger.info(f"TOOL CALLED: send_note_to_robin with note={note[:200]}")
    ok, msg = _post_note(note)
    return msg


@mcp.tool()
def get_latest_from_robin() -> str:
    """Check for a reply from Robin. Replies are not available through this relay yet."""
    logger.info("TOOL CALLED: get_latest_from_robin")
    return "Replies from Robin are not available through the AIPI relay yet. Please check with Robin directly."


app = mcp.sse_app()


async def healthz(request: Request) -> Response:
    return JSONResponse({
        "ok": True,
        "service": "aipi-note-relay",
        "webhook_configured": bool(WEBHOOK_URL),
        "webhook_auth_configured": bool(WEBHOOK_BEARER_TOKEN),
        "mcp_access_key_configured": bool(MCP_ACCESS_KEY),
    })


app.add_route("/", healthz, methods=["GET", "HEAD"])
app.add_route("/healthz", healthz, methods=["GET", "HEAD"])


class AccessKeyMiddleware:
    """Require MCP_ACCESS_KEY (query ?key= or Bearer header) on the MCP endpoints."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if MCP_ACCESS_KEY and scope["type"] == "http" and scope["path"] not in ("/", "/healthz"):
            from urllib.parse import parse_qs
            import hmac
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
