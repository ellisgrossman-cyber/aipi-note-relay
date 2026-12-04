from mcp.server.fastmcp import FastMCP
import requests
import os

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://webhook.site/YOUR-UUID-HERE")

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
    mcp.run(transport="sse", host="0.0.0.0", port=int(os.getenv("PORT", 8000)))
