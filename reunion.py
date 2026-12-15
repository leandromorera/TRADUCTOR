"""
The translated meeting window: an Edge window with its own profile where every page gets
CABLE Output as microphone and the meeting output as speaker (see reunion.js).

Two barriers keep your real microphone out:
  1. the extension, which decides what each page gets;
  2. this profile's own default microphone, also CABLE Output, in case the extension is turned off.

Your normal Edge, its sign-ins and the Windows sound settings are not touched.
"""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import time
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, ".reunion")
EXTENSION = os.path.join(FOLDER, "extension")  # always the latest version; copied to a new folder at each start
PROFILE = os.path.join(FOLDER, "perfil")
MICROPHONE = "CABLE Output (VB-Audio Virtual Cable)"

MANIFEST = {
    "manifest_version": 3,
    "name": "Call translator",
    "description": "Pages in this window use the translator as microphone and speaker.",
    "version": "1.0",
    "content_scripts": [{
        "matches": ["<all_urls>"], "js": ["reunion.js"], "world": "MAIN", "run_at": "document_start",
        "all_frames": True, "match_about_blank": True, "match_origin_as_fallback": True,
    }],
}


def find_edge():
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe")
        except OSError:
            continue
        if os.path.exists(path):
            return path
    return None


def prepare(panel, speaker):
    """Writes the extension for these devices. Returns its version, which changes whenever it does."""
    with open(os.path.join(HERE, "reunion.js"), encoding="utf-8") as f:
        script = f.read()
    settings = {"panel": panel, "microphone": MICROPHONE, "speaker": speaker}
    version = hashlib.sha256((script + json.dumps(settings)).encode()).hexdigest()[:16]
    script = script.replace("/*SETTINGS*/{}", json.dumps({**settings, "version": version}))
    os.makedirs(EXTENSION, exist_ok=True)
    with open(os.path.join(EXTENSION, "reunion.js"), "w", encoding="utf-8") as f:
        f.write(script)
    with open(os.path.join(EXTENSION, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(MANIFEST, f, indent=2)
    return version


def is_open():
    return os.path.exists(os.path.join(PROFILE, "lockfile"))


def close_window():
    """Closes the meeting window (only Edge processes using this profile, never your normal Edge)."""
    import psutil
    import win32con
    import win32gui
    import win32process
    marker = f"--user-data-dir={PROFILE}".lower()
    ours = [p for p in psutil.process_iter(["name", "cmdline"])
            if p.info["name"] == "msedge.exe" and marker in " ".join(p.info["cmdline"] or []).lower()]
    pids = {p.pid for p in ours}
    # first like clicking X, so Edge does not offer to "restore pages" next time
    def ask(window, _):
        if win32gui.IsWindowVisible(window) and win32process.GetWindowThreadProcessId(window)[1] in pids:
            win32gui.PostMessage(window, win32con.WM_CLOSE, 0, 0)
    win32gui.EnumWindows(ask, None)
    for _ in range(50):
        if not is_open():
            return
        time.sleep(0.1)
    for p in ours:
        try:
            p.kill()
        except psutil.Error:
            pass
    for _ in range(50):
        if not is_open():
            return
        time.sleep(0.1)


def _fresh_copy():
    """Edge remembers when an extension was turned off (for example with its "Turn off extensions" box)
    and keeps it off. A copy in a new folder is a new extension for Edge, so it starts on."""
    for old in glob.glob(os.path.join(FOLDER, "ext_*")):
        shutil.rmtree(old, ignore_errors=True)
    target = os.path.join(FOLDER, f"ext_{int(time.time() * 1000)}")
    shutil.copytree(EXTENSION, target)
    return target


def set_default_microphone():
    """Second barrier. Edge reads this file when it starts, so it is left alone while the window is open."""
    import comtypes
    from pycaw.pycaw import AudioUtilities
    if os.path.exists(os.path.join(PROFILE, "lockfile")):
        return
    comtypes.CoInitialize()
    ids = [d.id for d in AudioUtilities.GetAllDevices(1, 1) if d.FriendlyName == MICROPHONE]
    if not ids:
        raise RuntimeError(f"{MICROPHONE} was not found")
    path = os.path.join(PROFILE, "Default", "Preferences")
    try:
        with open(path, encoding="utf-8") as f:
            preferences = json.load(f)
    except (OSError, ValueError):
        preferences = {}
    if preferences.get("extensions", {}).get("ui", {}).get("developer_mode") is False:
        # Someone pressed Edge's "Turn off extensions": from then on Edge keeps every extension like ours off,
        # and that setting cannot be edited (Edge signs it). Start this window's settings over instead.
        # Sign-ins to websites are kept: they live in other files.
        for name in ("Preferences", "Secure Preferences"):
            try:
                os.remove(os.path.join(PROFILE, "Default", name))
            except FileNotFoundError:
                pass
        preferences = {}
    media = preferences.setdefault("media", {})
    media["default_audio_capture_device"] = ids[0]
    ranking = media.setdefault("audio_input", {}).get("user_preference_ranking", [])
    media["audio_input"]["user_preference_ranking"] = [MICROPHONE] + [n for n in ranking if n != MICROPHONE]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(preferences, f)
    os.replace(path + ".tmp", path)


def open_window(edge, address, extra=()):
    """While the window is open Edge ignores these options and just opens the address in it."""
    if is_open():
        extension = max(glob.glob(os.path.join(FOLDER, "ext_*")) or [EXTENSION])
    else:
        extension = _fresh_copy()
    return subprocess.Popen([
        edge, f"--user-data-dir={PROFILE}", f"--load-extension={extension}",
        "--no-first-run", "--no-default-browser-check",
        # no automatic sign-in with the Windows account, and nothing synced from your normal Edge
        "--disable-sync", "--disable-features=msImplicitSignin,msEdgeSyncConsent", "--hide-crash-restore-bubble",
        *extra, "--new-window", address,
    ], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
