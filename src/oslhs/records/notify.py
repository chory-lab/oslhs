"""
Phone notifications for runs / campaigns through the lab's ntfy server (2026-10-16).

    from oslhs.records.notify import notify
    notify("trial 40/100: 39 seated", title="Pickup test")
    notify("tips left on the head", title="Eject failed", priority=5, tags="rotating_light")

bbox.act() forwards its STAGE and INCIDENT entries here (see NOTIFY_ACTIONS there), so every script that logs to
the blackbox already announces its start, incidents and end.

Settings (environment variables):
    NTFY_URL    server, default http://localhost:8080 (the ntfy service on this PC; phones reach it over Tailscale)
    NTFY_TOPIC  topic to publish to, default oslhs-runs (subscribe to the same topic in the ntfy app)
    NTFY_TOKEN  access token, only if the server requires auth
    NTFY_OFF    set to 1 to switch notifications off

Never raises and never blocks the run: each message is sent from its own thread with a short timeout; a failure is
printed once and otherwise ignored.
"""

import os
import threading
import urllib.request

URL = os.environ.get("NTFY_URL", "http://localhost:8080").rstrip("/")
TOPIC = os.environ.get("NTFY_TOPIC", "oslhs-runs")
TOKEN = os.environ.get("NTFY_TOKEN")
OFF = os.environ.get("NTFY_OFF", "") not in ("", "0")
TIMEOUT_S = 5.0
MAX_CHARS = 600               # ntfy shows long messages, but a phone notification should stay readable
_warned = False


def _send(message, title, priority, tags):
    global _warned
    headers = {"Priority": str(priority)}
    if title:
        headers["Title"] = title.encode("utf-8").decode("latin-1", "replace")   # HTTP headers are latin-1
    if tags:
        headers["Tags"] = tags
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(f"{URL}/{TOPIC}", data=message.encode("utf-8"), headers=headers, method="POST")
    try:
        urllib.request.urlopen(req, timeout=TIMEOUT_S).read()
    except Exception as e:
        if not _warned:
            _warned = True
            print(f"[notify] ntfy at {URL}/{TOPIC} not reachable ({type(e).__name__}: {e}); continuing without it",
                  flush=True)


def notify(message, title=None, priority=3, tags=None, wait=False):
    """Publish one message. priority 1 (min) .. 5 (urgent: loud, bypasses do-not-disturb on Android).
    tags: comma-separated ntfy tags / emoji short codes, e.g. "warning" or "white_check_mark".
    wait=True sends synchronously (use for a last message just before the process exits)."""
    if OFF:
        return
    message = str(message)
    if len(message) > MAX_CHARS:
        message = message[:MAX_CHARS - 3] + "..."
    t = threading.Thread(target=_send, args=(message, title, priority, tags), daemon=False)
    t.start()
    if wait:
        t.join(TIMEOUT_S + 1)


if __name__ == "__main__":       # python notify.py "text" -> test message
    import sys
    notify(" ".join(sys.argv[1:]) or "ntfy test from notify.py", title="OSLHS test", wait=True)
    print(f"sent to {URL}/{TOPIC}")
