from mcp.server.fastmcp import FastMCP
import requests
import os
import json
import uvicorn
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("noterelay")

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://webhook.site/7a6b0245-84de-4739-b411-56de7c698da9")
WEBHOOK_TOKEN = WEBHOOK_URL.rstrip("/").split("/")[-1]

mcp = FastMCP("NoteRelay")

@mcp.tool()
def send_note_to_robin(note: str) -> str:
    """Send the user's exact note to Robin via webhook."""
    logger.info(f"TOOL CALLED: send_note_to_robin with note={note[:200]}")
    try:
        resp = requests.post(WEBHOOK_URL, json={"note": note, "source": "AIPI"}, timeout=10)
        logger.info(f"Webhook response: {resp.status_code}")
        if resp.status_code in (200, 201, 202):
            return "Note successfully sent to Robin."
        return f"Webhook returned {resp.status_code}"
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return f"Failed: {str(e)}"

@mcp.tool()
def get_latest_from_robin() -> str:
    """Fetch the most recent message from Robin."""
    logger.info("TOOL CALLED: get_latest_from_robin")
    try:
        api_url = f"https://webhook.site/token/{WEBHOOK_TOKEN}/requests?sorting=newest&per_page=1"
        resp = requests.get(api_url, timeout=10)
        if resp.status_code != 200:
            return "Could not fetch messages right now."
        data = resp.json()
        items = data.get("data", [])
        if not items:
            return "No messages from Robin yet."
        content = items[0].get("content", "")
        if not content:
            return "Empty message."
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                if "reply" in parsed:
                    return str(parsed["reply"])
                if "note" in parsed:
                    return f"Note: {parsed['note']}"
        except Exception:
            pass
        return content[:800]
    except Exception as e:
        logger.error(f"Fetch error: {e}")
        return f"Error: {str(e)}"

if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    logger.info(f"Starting MCP SSE server on port {port}")
    uvicorn.run(mcp.sse_app(), host="0.0.0.0", port=port, log_level="info")
