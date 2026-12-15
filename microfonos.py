"""
Which programs are using each microphone and each output right now.

The panel uses it to notice a meeting app that listens to your real microphone instead of
CABLE Output. It asks Windows for program names only; it never touches the sound.
"""

import time

from iniciar import is_main_cable

NAMES = {
    "msedge.exe": "Microsoft Edge", "chrome.exe": "Google Chrome", "firefox.exe": "Firefox",
    "brave.exe": "Brave", "opera.exe": "Opera", "ms-teams.exe": "Microsoft Teams", "teams.exe": "Microsoft Teams",
    "zoom.exe": "Zoom", "slack.exe": "Slack", "discord.exe": "Discord", "webexhost.exe": "Webex",
    "ciscocollabhost.exe": "Webex", "whatsapp.exe": "WhatsApp", "whatsapp.root.exe": "WhatsApp",
    "msedgewebview2.exe": "An app with a built-in browser (Teams, for example)",
}
OURS = {"python.exe", "pythonw.exe"}
CAPTURE, RENDER = 1, 0
INACTIVE, ACTIVE = 0, 1


REFRESH_DEVICES = 20  # seconds; listing the devices is the slow part


class Watcher:
    """Use it from one thread only: Windows ties these objects to the thread that made them."""

    def __init__(self):
        import comtypes
        comtypes.CoInitialize()
        self._managers = {}
        self._refreshed = {}
        self._programs = {}

    def _devices(self, flow):
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioSessionManager2
        now = time.monotonic()
        if flow not in self._managers or now - self._refreshed[flow] > REFRESH_DEVICES:
            self._managers[flow] = [
                (d.FriendlyName, d._dev.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
                 .QueryInterface(IAudioSessionManager2))
                for d in AudioUtilities.GetAllDevices(flow, 1)
            ]
            self._refreshed[flow] = now
            self._programs.clear()  # Windows reuses process numbers
        return self._managers[flow]

    def _sessions(self, flow):
        """Yields (device name, program file name, state) for every program with a sound session."""
        import psutil
        from pycaw.pycaw import IAudioSessionControl2
        for name, manager in self._devices(flow):
            sessions = manager.GetSessionEnumerator()
            for i in range(sessions.GetCount()):
                session = sessions.GetSession(i).QueryInterface(IAudioSessionControl2)
                state, pid = session.GetState(), session.GetProcessId()
                if state not in (INACTIVE, ACTIVE) or not pid:
                    continue  # already closed, or Windows' own sounds
                if pid not in self._programs:
                    try:
                        self._programs[pid] = psutil.Process(pid).name().lower()
                    except psutil.Error:
                        continue
                if self._programs[pid] not in OURS:
                    yield name, self._programs[pid], state

    def look(self, meeting_output="", headphones=""):
        """
        cable:         programs listening to CABLE Output, which is right
        wrong_mic:     programs listening to any other microphone
        wrong_speaker: programs in a call that play in your headphones and not in meeting_output.
                       Music in a program that uses no microphone is not reported.
        """
        try:
            listening = [(device, program) for device, program, state in self._sessions(CAPTURE) if state == ACTIVE]
            cable = {program for device, program in listening if is_main_cable(device)}
            wrong_mic = sorted({(program, device) for device, program in listening if not is_main_cable(device)})
            wrong_speaker = set()
            if listening and meeting_output and meeting_output != headphones:
                in_call = {program for _, program in listening}
                playing = list(self._sessions(RENDER))
                right = {program for device, program, _ in playing if device == meeting_output}
                wrong_speaker = {program for device, program, state in playing
                                 if state == ACTIVE and device == headphones and program in in_call - right}
        except Exception:
            self._managers.clear()  # a device was unplugged: list them again next time
            raise
        return {
            "cable": [_describe(p) for p in sorted(cable)],
            "wrong_mic": [{**_describe(p), "device": device} for p, device in wrong_mic],
            "wrong_speaker": [_describe(p) for p in sorted(wrong_speaker)],
        }


def _describe(program):
    return {"program": program, "name": NAMES.get(program, program.removesuffix(".exe"))}
