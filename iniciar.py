"""
Starts the call translator: checks the audio devices and opens two windows.

  Window 1 "THEY SAY (EN -> ES)": what the other person says, translated to Spanish on screen.
  Window 2 "I SAY (ES -> EN)":    your Spanish, spoken in English into the virtual microphone.

Settings live in config.json.
  (no flag)     open both windows with translation ON
  --alternar    opens the windows if closed; if open, switches translation ON/OFF without
                closing them. OFF = your real voice goes to the call (desktop shortcut)
  --detener     close everything; the call then gets silence from the cable
  --comprobar   only check devices, open nothing
"""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pyaudiowpatch as pyaudio

import modo
import silencio

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, ".venv", "Scripts", "python.exe")

DEFAULTS = {
    "my_microphone": "",
    "headphones": "",          # where you listen; empty = Windows default output
    "call_audio_output": "",   # where the meeting plays; empty = the same headphones
    "speak_spanish": False,    # needs the two above to be different
    "spanish_voice": "es-MX-DaliaNeural",
    "original_volume": 0.25,
    "spanish_speed": 20,       # percent faster than normal
    "my_voice": False,         # the English with your own voice; needs voz_propia/mi_voz.pt (record it in the panel)
    "virtual_cable": "CABLE Input",
    "english_voice": "en-US-GuyNeural",
    "voice_speed": "+0%",
    "hear_my_english": False,
    "spanish_model": "base",
    "english_model": "base.en",
    "mic_threshold": 0.01,
    "call_threshold": 0.008,
    "pause_seconds": 0.7,
    "unfinished_wait": 1.5,    # extra seconds to wait when your phrase sounds unfinished
}


def load_config():
    path = os.path.join(HERE, "config.json")
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update({k: v for k, v in json.load(f).items() if not k.startswith("_")})
    return cfg


def wasapi(p):
    api = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    devs = [p.get_device_info_by_index(i) for i in range(p.get_device_count())]
    return api, [d for d in devs if d["hostApi"] == api["index"]]


def find(devs, name, kind):
    """kind: 'in' (microphone), 'out' (output), 'loop' (loopback of an output). Exact names win."""
    devs = sorted(devs, key=lambda d: d["name"].replace(" [Loopback]", "").lower() != name.lower())
    for d in devs:
        is_loop = bool(d.get("isLoopbackDevice"))
        ok = {
            "in": d["maxInputChannels"] > 0 and not is_loop,
            "out": d["maxOutputChannels"] > 0,
            "loop": is_loop,
        }[kind]
        if ok and name.lower() in d["name"].lower():
            return d
    return None


def list_all(devs):
    print("\nMicrophones:")
    for d in devs:
        if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice"):
            print("   ", d["name"])
    print("Outputs:")
    for d in devs:
        if d["maxOutputChannels"] > 0:
            print("   ", d["name"])


def is_main_cable(name):
    """The cable that carries your voice. Other VB-Audio cables (A, B, Hi-Fi) have other names."""
    return "vb-audio virtual cable" in name.lower()


def resolve(cfg):
    """Finds the devices. Returns mic, cable, loop, phones, monitor, split, speak, problems, warnings.

    split: the meeting plays on its own output, so we can pass it on to the headphones with a Spanish voice.
    """
    p = pyaudio.PyAudio()
    try:
        api, devs = wasapi(p)
        problems, warnings = [], []

        mic = (find(devs, cfg["my_microphone"], "in") if cfg["my_microphone"]
               else p.get_device_info_by_index(api["defaultInputDevice"]))
        if mic is None:
            problems.append(f"Microphone '{cfg['my_microphone']}' not found (config.json: my_microphone).")
        elif "cable" in mic["name"].lower():
            problems.append(f"Your microphone is '{mic['name']}'. That is the virtual cable, not your real mic. "
                            "Set my_microphone in config.json or change the Windows default microphone.")

        cable = find(devs, cfg["virtual_cable"], "out")
        if cable is None:
            problems.append("VB-Audio Virtual Cable not found. Install it from https://vb-audio.com/Cable/ and reboot.")

        phones = (find(devs, cfg["headphones"], "out") if cfg["headphones"]
                  else p.get_device_info_by_index(api["defaultOutputDevice"]))
        loop = None
        if phones is None:
            problems.append(f"Headphones '{cfg['headphones']}' not found (config.json: headphones).")
        elif "cable" in phones["name"].lower():
            problems.append(f"Your speakers/headphones are set to '{phones['name']}' (a virtual cable). "
                            "Change the Windows default output back to your headphones, or choose them in Settings.")
        else:
            call_name = cfg["call_audio_output"] or phones["name"]
            loop = find(devs, call_name, "loop")
            if loop is None:
                problems.append(f"Cannot listen to output '{call_name}' (config.json: call_audio_output).")
            elif is_main_cable(loop["name"]):
                problems.append("The meeting cannot play into the cable that carries your voice: the others would "
                                "hear themselves. Choose another output for the meeting.")

        split = bool(loop and phones and loop["name"].replace(" [Loopback]", "") != phones["name"])
        speak = bool(cfg["speak_spanish"]) and split
        if cfg["speak_spanish"] and loop and not split:
            warnings.append("The Spanish voice is off, because the meeting plays in your headphones. "
                            "Choose a different output for the meeting in Settings.")

        monitor = phones if cfg["hear_my_english"] else None
        if monitor and loop and not split:
            warnings.append("Your own English will also show up as if the call had said it, "
                            "because the meeting plays in the same headphones.")

        if problems:
            list_all(devs)
    finally:
        p.terminate()
    return SimpleNamespace(mic=mic, cable=cable, loop=loop, phones=phones, monitor=monitor, split=split,
                           speak=speak, problems=problems, warnings=warnings)


def prepare_listening(cfg, d):
    """Live listening settings, and silence for the output where the meeting plays. False if it stayed audible."""
    modo.write_listen(d.speak, cfg["original_volume"], cfg["spanish_speed"])
    silencio.restore()
    name = d.loop["name"].replace(" [Loopback]", "")
    if not d.split or "vb-audio" in name.lower():
        return True  # cables are silent by themselves
    return silencio.mute(name)


STATE = os.path.join(HERE, ".en_marcha.json")


def started_at(pid):
    """Creation time of a running process, or None. Windows reuses PIDs, so a PID alone proves nothing."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    h = wintypes.HANDLE(h)
    try:
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        times = [wintypes.FILETIME() for _ in range(4)]
        ok = k32.GetProcessTimes(h, *[ctypes.byref(t) for t in times])
    finally:
        k32.CloseHandle(h)
    if not ok or code.value != 259:  # STILL_ACTIVE
        return None
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def running_pids():
    try:
        with open(STATE, encoding="utf-8") as f:
            saved = json.load(f)
        pids = [pid for pid, created in saved if started_at(pid) == created]
    except (OSError, ValueError, TypeError):
        return []
    if not pids:
        os.remove(STATE)
    return pids


def stop():
    pids = running_pids()
    if not pids:
        silencio.restore()  # in case it died without giving the sound back
        print("Translator is already OFF.")
        return
    for pid in pids:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if os.path.exists(STATE):
        os.remove(STATE)
    modo.clear()
    silencio.restore()
    print("Translator CLOSED. The call now gets silence from the cable.")
    print("If the call continues, switch the meeting app's microphone back to your real mic.")


def switch_mode():
    """Flips translation ON/OFF in the open windows. Returns the process exit code."""
    current = modo.read_request()
    direct = not (current and current[0] == modo.DIRECT)
    request = modo.request_mode(modo.DIRECT if direct else modo.TRANSLATE)
    if not modo.wait_confirmation(request):
        print("The I SAY window did not confirm the switch. If it is still loading, it will apply when ready.")
        print("Check that window before you speak. If it shows an error, run DESACTIVAR.bat and start again.")
        return 1
    if direct:
        print("Translation OFF. Your REAL VOICE is now going to the call.")
    else:
        print("Translation ON. The call hears only the English voice.")
    return 0


def save_state(pids):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump([[pid, started_at(pid)] for pid in pids], f)


def worker_args(cfg, d):
    """Command-line arguments for (traducir_en_vivo.py, hablar_en_ingles.py)."""
    pause = str(cfg["pause_seconds"])
    they = [
        "--dispositivo", str(d.loop["index"]), "--modelo", cfg["english_model"],
        "--umbral", str(cfg["call_threshold"]), "--silencio", pause, "--seguir-modo",
    ]
    if d.split:
        they += ["--auriculares", str(d.phones["index"]), "--voz-es", cfg["spanish_voice"]]
    me = [
        "--mic", str(d.mic["index"]), "--salida", str(d.cable["index"]),
        "--modelo", cfg["spanish_model"], "--voz", cfg["english_voice"],
        f"--velocidad={cfg['voice_speed']}", "--espera-incompleta", str(cfg["unfinished_wait"]),  # with '=', since "-10%" alone would look like a flag
        "--umbral", str(cfg["mic_threshold"]), "--silencio", pause, "--seguir-modo",
    ]
    if d.monitor:
        me += ["--escuchar-en", str(d.monitor["index"])]
    if cfg["my_voice"] and os.path.exists(os.path.join(HERE, "voz_propia", "mi_voz.pt")):
        me += ["--mi-voz"]
    return they, me


def open_window(title, script, args, color):
    cmd = f'title {title} && color {color} && "{PY}" "{os.path.join(HERE, script)}" ' + " ".join(args)
    env = dict(os.environ, HF_HUB_DISABLE_SYMLINKS_WARNING="1", PYTHONWARNINGS="ignore")
    # Passed as one string: cmd /k strips the outer quotes and keeps the inner ones intact.
    proc = subprocess.Popen(f'cmd /k "{cmd}"', cwd=HERE, env=env,
                            creationflags=subprocess.CREATE_NEW_CONSOLE)
    return proc.pid


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    if "--detener" in sys.argv:
        stop()
        return
    if "--comprobar" not in sys.argv:
        open_count = len(running_pids())
        if open_count == 1:
            print("One of the two windows was closed. Restarting both.\n")
            stop()
        elif open_count:
            if "--alternar" in sys.argv:
                sys.exit(switch_mode())
            print("Translator is already open. Use the desktop icon to switch, DESACTIVAR.bat to close.")
            return

    cfg = load_config()
    d = resolve(cfg)

    print("=== Call translator ===")
    if d.mic:
        print(f"  Your microphone        : {d.mic['name']}")
    if d.cable:
        print(f"  English goes to        : {d.cable['name']}")
    if d.loop:
        print(f"  Call audio heard from  : {d.loop['name'].replace(' [Loopback]', '')}")
    if d.split:
        print(f"  You hear it on         : {d.phones['name']}")
    print(f"  English voice          : {cfg['english_voice']}")
    print(f"  Spanish voice          : {cfg['spanish_voice'] if d.speak else 'off (text only)'}")
    for w in d.warnings:
        print(f"\n  NOTE: {w}")

    if d.problems:
        print("\nCannot start:")
        for pr in d.problems:
            print(f"  - {pr}")
        sys.exit(1)

    if "--comprobar" in sys.argv:
        print("\nAll good.")
        return

    modo.clear()
    modo.request_mode(modo.TRANSLATE)  # always start translating, never with the real voice live
    prepare_listening(cfg, d)
    they, me = worker_args(cfg, d)
    save_state([
        open_window("THEY SAY (EN - ES)", "traducir_en_vivo.py", they, "0B"),
        open_window("I SAY (ES - EN)", "hablar_en_ingles.py", me, "0A"),
    ])

    print("\nTranslation ON. In the meeting app choose 'CABLE Output' as microphone and leave it there.")
    print("Desktop icon again: switch to your real voice and back. DESACTIVAR.bat: close everything.")


if __name__ == "__main__":
    main()
