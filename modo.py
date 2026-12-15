"""
Shared on/off mode, so the launcher can switch the open windows without restarting them.

  TRANSLATE  Spanish goes in, English voice goes out.
  DIRECT     your real voice goes straight to the call, nothing is translated.

The launcher writes a request; the voice window confirms it once the switch is done.
Each request carries a unique stamp, so a confirmation always belongs to that request.
"""

import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REQUEST_FILE = os.path.join(HERE, ".modo")
CONFIRM_FILE = os.path.join(HERE, ".modo_activo")

LISTEN_FILE = os.path.join(HERE, ".escucha")

TRANSLATE = "translate"
DIRECT = "direct"


def _read(path):
    try:
        with open(path, encoding="ascii") as f:
            parts = f.read().split()
    except (OSError, UnicodeDecodeError):
        return None
    if len(parts) == 2 and parts[0] in (TRANSLATE, DIRECT):
        return parts[0], parts[1]
    return None  # missing or half written


def _write(path, request):
    with open(path, "w", encoding="ascii") as f:
        f.write(" ".join(request))


def read_request():
    """(mode, stamp), or None if there is no valid request right now."""
    return _read(REQUEST_FILE)


def request_mode(mode):
    request = (mode, str(time.time_ns()))
    _write(REQUEST_FILE, request)
    return request


def confirm(request):
    _write(CONFIRM_FILE, request)


def wait_confirmation(request, seconds=3.0):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if _read(CONFIRM_FILE) == request:
            return True
        time.sleep(0.05)
    return False


def write_listen(voice, original, speed=20):
    """What you hear of them, changeable during a call: Spanish voice on/off, volume (0-1) of the
    original, and speed of the Spanish voice (percent faster than normal)."""
    with open(LISTEN_FILE, "w", encoding="ascii") as f:
        json.dump({"voice": bool(voice), "original": float(original), "speed": int(speed)}, f)


def read_listen():
    try:
        with open(LISTEN_FILE, encoding="ascii") as f:
            data = json.load(f)
        return {"voice": bool(data["voice"]), "original": min(1.0, max(0.0, float(data["original"]))),
                "speed": min(60, max(-30, int(data.get("speed", 20))))}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def clear():
    for path in (REQUEST_FILE, CONFIRM_FILE, LISTEN_FILE):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
