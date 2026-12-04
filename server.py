from mcp.server.fastmcp import FastMCP
import requests
import os
import uvicorn
import json

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://webhook.site/7a6b0245-84de-4739-b411-56de7c698da9")
WEBHOOK_TOKEN = WEBHOOK_URL.split("/")[-1]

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

@mcp.tool()
def get_latest_from_robin() -> str:
    """Fetch the most recent message/reply intended for the AIPI from Robin."""
    try:
        # webhook.site API to list recent requests
        api_url = f"https://webhook.site/token/{WEBHOOK_TOKEN}/requests?sorting=newest"
        resp = requests.get(api_url, timeout=10)
        if resp.status_code != 200:
            return "Could not fetch messages right now."
        data = resp.json()
        requests_list = data.get("data", [])
        if not requests_list:
            return "No messages from Robin yet."
        # Look for the newest one that looks like a Robin reply (or just the newest)
        latest = requests_list[0]
        content = latest.get("content", "")
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict) and "reply" in parsed:
                return parsed["reply"]
            if isinstance(parsed, dict) and "note" in parsed:
                return f"Note: {parsed['note']}"
        except:
            pass
        return content[:500] if content else "Empty message."
    except Exception as e:
        return f"Error fetching message: {str(e)}"

if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(mcp.sse_app(), host="0.0.0.0", port=port)
