from mcp.server.fastmcp import FastMCP
import requests
import os
import uvicorn

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://webhook.site/7a6b0245-84de-4739-b411-56de7c698da9")

mcp = FastMCP("NoteRelay")

@mcp.tool()
def send_note_to_robin(note: str) -> str:
    """Send a structured note to Robin via webhook."""
    try:
        resp = requests.post(WEBHOOK_URL, json={"note": note, "source": "AIPI"}, timeout=10)
        if resp.status_code in (200, 201, 202):
            return "Note successfully sent to Robin."
        return f"Webhook returned {resp.status_code}"
    except Exception as e:
        return f"Failed: {str(e)}"

if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    # Run with uvicorn for better Render compatibility
    uvicorn.run(mcp.sse_app(), host="0.0.0.0", port=port)
