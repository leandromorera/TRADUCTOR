"""
Mutes the output where the meeting plays, so its sound is heard only by the translator.

What was muted is written to a file before muting. If the program dies, the next start or
DESACTIVAR.bat reads that file and gives the sound back. An output that was already muted
is left alone, because that was the user's choice.
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, ".silenciado.json")


def _outputs():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    comtypes.CoInitialize()  # needed once per thread; repeating it is harmless
    return AudioUtilities.GetAllDevices(0, 1)  # playback devices, active only


def _pending():
    try:
        with open(STATE, encoding="utf-8") as f:
            ids = json.load(f)
        return ids if isinstance(ids, list) else []
    except (OSError, ValueError):
        return []


def _save(ids):
    if ids:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(ids, f)
    elif os.path.exists(STATE):
        os.remove(STATE)


def mute(name):
    """True if the output is silent now."""
    for device in _outputs():
        if device.FriendlyName == name:
            volume = device.EndpointVolume
            if not volume.GetMute():
                _save(sorted({*_pending(), device.id}))
                volume.SetMute(1, None)
            return True
    return False


def restore():
    """Gives the sound back to every output this program muted."""
    ids = _pending()
    if not ids:
        return
    left = set(ids)
    for device in _outputs():
        if device.id in left:
            device.EndpointVolume.SetMute(0, None)
            left.discard(device.id)
    _save(sorted(left))  # an unplugged output is kept for the next time
