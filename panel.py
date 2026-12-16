"""
Web panel for the call translator. Opens http://127.0.0.1:8737 in the browser.

It runs the same two translators as iniciar.py, without their console windows, and shows
what they report. The desktop icons keep working on translators started from here.

Safety: this page can send your real microphone to a call, so
  - it listens on 127.0.0.1 only: other computers cannot reach it;
  - it checks the Host header and a per-run token, so other websites cannot send it commands;
  - it cannot be framed by another page;
  - if this program ends for any reason, Windows ends the translators with it.

The panel closes itself when the translator is closed and no page has been open for a while.
"""

import collections
import http.client
import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import win32api
import win32job

import eventos
import iniciar
import microfonos
import modo
import reunion
import silencio
import tu_voz

HERE = os.path.dirname(os.path.abspath(__file__))
PORTS = range(8737, 8747)
APP = "call-translator-panel"
IDLE_SECONDS = 120
TOKEN = secrets.token_urlsafe(24)
SESSION = secrets.token_hex(8)  # lets an open page notice that the panel was restarted

VOICES = {
    "en-US-GuyNeural": "Guy, American man",
    "en-US-AriaNeural": "Aria, American woman",
    "en-US-JennyNeural": "Jenny, American woman",
    "en-GB-RyanNeural": "Ryan, British man",
    "en-GB-SoniaNeural": "Sonia, British woman",
    "offline": "Windows voice, works without internet",
}
SPANISH_VOICES = {
    "es-MX-DaliaNeural": "Dalia, Mexican woman",
    "es-MX-JorgeNeural": "Jorge, Mexican man",
    "es-CO-SalomeNeural": "Salome, Colombian woman",
    "es-CO-GonzaloNeural": "Gonzalo, Colombian man",
    "es-ES-ElviraNeural": "Elvira, Spanish woman",
    "es-ES-AlvaroNeural": "Alvaro, Spanish man",
    "offline": "Windows voice, works without internet",
}


class UserError(Exception):
    """A problem to show to the user as it is."""


# ---------------------------------------------------------------- settings

def _number(low, high):
    def check(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError
        return value
    return check


def _text(pattern):
    def check(value):
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError
        return value
    return check


def _boolean(value):
    if not isinstance(value, bool):
        raise ValueError
    return value


# Device names come from Windows; quotes and control characters never appear in them.
_DEVICE = _text(r'[^"\x00-\x1f]{0,200}')
SETTINGS = {
    "my_microphone": _DEVICE,
    "headphones": _DEVICE,
    "call_audio_output": _DEVICE,
    "speak_spanish": _boolean,
    "spanish_voice": _text(r"offline|es-[A-Z]{2}-[A-Za-z]{1,40}"),
    "original_volume": _number(0, 1),
    "my_voice": _boolean,
    "spanish_speed": lambda v: int(_number(-30, 60)(v)),
    "english_voice": _text(r"offline|[a-z]{2,3}-[A-Z]{2}-[A-Za-z]{1,40}"),
    "voice_speed": _text(r"[+-]\d{1,2}%"),
    "hear_my_english": _boolean,
    "spanish_model": _text(r"tiny|base|small|medium"),
    "english_model": _text(r"(tiny|base|small|medium)\.en"),
    "mic_threshold": _number(0.0005, 0.2),
    "call_threshold": _number(0.0005, 0.2),
    "pause_seconds": _number(0.3, 3),
    "unfinished_wait": _number(0, 5),
}


def save_config(changes):
    clean = {}
    for key, value in changes.items():
        if key not in SETTINGS:
            raise UserError(f"Unknown setting: {key}")
        try:
            clean[key] = SETTINGS[key](value)
        except ValueError:
            raise UserError(f"That value is not valid for {key}.")
    path = os.path.join(HERE, "config.json")
    current = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            current = json.load(f)
    current.update(clean)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(temp, path)


audio_lock = threading.Lock()


def list_devices():
    import pyaudiowpatch as pyaudio
    with audio_lock:
        p = pyaudio.PyAudio()
        try:
            api, devs = iniciar.wasapi(p)
            default = api["defaultOutputDevice"]
            default_output = p.get_device_info_by_index(default)["name"] if default >= 0 else ""
        finally:
            p.terminate()
    real = [d for d in devs if not d.get("isLoopbackDevice") and not iniciar.is_main_cable(d["name"])]
    return {
        "default_output": default_output,
        "microphones": [d["name"] for d in real if d["maxInputChannels"] > 0],
        "outputs": [d["name"] for d in real if d["maxOutputChannels"] > 0],
    }


# ---------------------------------------------------------------- translators

class Worker:
    def __init__(self, who, script, args, job, on_event, on_exit):
        self.who = who
        self.ready = False
        self.tail = collections.deque(maxlen=12)
        env = dict(os.environ, HF_HUB_DISABLE_SYMLINKS_WARNING="1", PYTHONWARNINGS="ignore",
                   PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(
            [iniciar.PY, "-u", os.path.join(HERE, script), *args, "--eventos"],
            cwd=HERE, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        win32job.AssignProcessToJobObject(job, int(self.proc._handle))
        self.on_event, self.on_exit = on_event, on_exit
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            event = eventos.parse(line)
            if event:
                self.on_event(self, event)
            elif line.strip():
                self.tail.append(re.sub(r"\x1b\[[0-9;]*m", "", line.strip()))
        self.proc.wait()
        self.on_exit(self)


class Translator:
    """Owns the two translator processes and everything the page shows."""

    def __init__(self):
        self.operation = threading.Lock()  # one start, stop or switch at a time
        self.lock = threading.RLock()      # protects the fields below
        self.workers = {}
        self.run = 0
        self.mode = None       # mode confirmed by the voice process, never the one just asked for
        self.external = False  # running in console windows opened by the desktop icon
        self.error = ""
        self.devices = {}
        self.listen = None     # {"voice", "original"} while the meeting has its own output, else None
        self.voice_job = None  # recording of your own voice: {"state", "seconds", "speech", "message"}
        self.voice_stop = threading.Event()
        self.meeting = None    # {"url", "version"} for the translated meeting window
        self.practice_seen = 0.0  # last time a practice window said Emma is in the call
        self.practice_said = collections.deque(maxlen=12)  # (time, words) of Emma's recent lines
        self.apps = None       # who uses which microphone and speaker; None while unknown
        self.history = collections.deque(maxlen=400)
        self.clients = set()
        self.last_client = time.monotonic()
        self.job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)
        threading.Thread(target=self._watch, daemon=True).start()
        threading.Thread(target=self._watch_apps, daemon=True).start()

    # -- what the page sees

    def state(self):
        with self.lock:
            if self.external:
                status = "external"
            elif not self.workers:
                status = "closed"
            elif all(w.ready for w in self.workers.values()) and len(self.workers) == 2:
                status = "running"
            elif len(self.workers) == 2:
                status = "starting"
            else:
                status = "broken"
            return {
                "status": status, "mode": self.mode, "error": self.error, "devices": self.devices,
                "alive": sorted(self.workers), "config": iniciar.load_config(),
                "listen": self.listen, "apps": self.apps,
                "practice": time.monotonic() - self.practice_seen < self.PRACTICE_ALIVE,
                "my_voice": {
                    "model": tu_voz.available(), "recorded": tu_voz.has_my_voice(), "job": self.voice_job,
                    "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(tu_voz.MY_VOICE)))
                    if tu_voz.has_my_voice() else "",
                },
            }

    def subscribe(self):
        client = queue.Queue(maxsize=300)
        with self.lock:
            client.put({"kind": "snapshot", "session": SESSION, "state": self.state(), "history": list(self.history)})
            self.clients.add(client)
        return client

    def unsubscribe(self, client):
        with self.lock:
            self.clients.discard(client)
            self.last_client = time.monotonic()

    def broadcast(self, event):
        with self.lock:
            for client in list(self.clients):
                try:
                    client.put_nowait(event)
                except queue.Full:  # page stopped reading; it reconnects and gets a fresh snapshot
                    self.clients.discard(client)

    def broadcast_state(self):
        self.broadcast({"kind": "state", "state": self.state()})

    # -- events from the processes

    def _on_event(self, worker, event):
        with self.lock:
            if self.workers.get(worker.who) is not worker:
                return
            kind = event["kind"]
            if kind == "level":
                self.broadcast(event)
            elif kind == "ready":
                worker.ready = True
                self.broadcast_state()
            elif kind == "mode":
                if self.mode is not None and event["mode"] != self.mode:
                    self._remember({"kind": "switch", "mode": event["mode"], "time": time.strftime("%H:%M:%S")})
                self.mode = event["mode"]
                self.broadcast_state()
            elif kind in ("phrase", "phrase_state"):
                event["id"] = f"{worker.who}-{self.run}-{event['id']}"
                event["who"] = worker.who
                if kind == "phrase":
                    self._remember(event)
                    if worker.who == "they" and self._someone_else(event.get("en", "")):
                        self.end_practice("someone-else")
                else:
                    for old in self.history:
                        if old.get("id") == event["id"]:
                            old["state"] = event["state"]
                    self.broadcast(event)
            elif kind in ("notice", "error"):
                self.broadcast(event)

    def _remember(self, event):
        self.history.append(event)
        self.broadcast(event)

    def _on_exit(self, worker):
        with self.lock:
            if self.workers.get(worker.who) is not worker:
                return  # we closed it ourselves
            del self.workers[worker.who]
            if worker.who == "me":
                self.mode = None
            else:
                self.listen = None
        if worker.who == "they":
            silencio.restore()  # nobody passes the meeting on to the headphones now, so let it sound
        self.broadcast_state()
        time.sleep(1.5)  # DESACTIVAR.bat removes the state file right after closing the processes
        with self.lock:
            if not os.path.exists(iniciar.STATE):
                self.error = ""
            else:
                name = "The translator for your voice" if worker.who == "me" else "The translator for the call"
                # quote the last line only if it is the reason, not ordinary output
                last = worker.tail[-1] if worker.tail else ""
                reason = f" ({last})" if re.match(r"[\w.]*(Error|Exception)\b", last) else ""
                self.error = f"{name} stopped unexpectedly{reason}. Press Restart translator."
        self.broadcast_state()

    def _watch_apps(self):
        """Notices a meeting app on the wrong microphone or speaker. Only while the translator runs."""
        watcher, previous, reported = None, None, False
        while True:
            time.sleep(1)
            with self.lock:
                active = self.external or bool(self.workers)
                meeting = self.devices.get("output", "") if self.listen else ""
                headphones = self.devices.get("headphones", "")
            seen = None
            if active:
                try:
                    watcher = watcher or microfonos.Watcher()
                    seen = watcher.look(meeting, headphones)
                    reported = False
                except Exception:
                    if not reported:
                        log_error()
                        reported = True
            # Two equal looks in a row: pages open the microphone for an instant just to ask permission.
            if seen == previous:
                with self.lock:
                    changed, self.apps = seen != self.apps, seen
                if changed:
                    self.broadcast_state()
            previous = seen

    def _watch(self):
        while True:
            time.sleep(1)
            with self.lock:
                ours = bool(self.workers)
                idle = not ours and not self.clients and time.monotonic() - self.last_client > IDLE_SECONDS
            if idle and not self.operation.locked():
                os._exit(0)
            external = not ours and not self.operation.locked() and bool(iniciar.running_pids())
            with self.lock:
                if self.workers or self.operation.locked():
                    external = False
                request = modo.read_request() if external else None
                changed = external != self.external or (external and request and request[0] != self.mode)
                if changed:
                    self.external = external
                    self.mode = request[0] if request else None
            if changed:
                self.broadcast_state()

    # -- commands from the page

    def start(self):
        with self.operation:
            self._stop()
            cfg = iniciar.load_config()
            with audio_lock:
                try:
                    d = iniciar.resolve(cfg)
                except OSError:
                    raise UserError("Windows has no default microphone or no default output. "
                                    "Connect one, or choose them in Settings.")
            if d.problems:
                raise UserError(" ".join(d.problems))
            modo.clear()
            modo.request_mode(modo.TRANSLATE)  # always start translating, never with the real voice live
            silent = iniciar.prepare_listening(cfg, d)
            they, me = iniciar.worker_args(cfg, d)
            meeting = d.loop["name"].replace(" [Loopback]", "")
            with self.lock:
                self.run += 1
                self.error = ""
                self.mode = None
                self.devices = {
                    "mic": d.mic["name"], "output": meeting, "headphones": d.phones["name"],
                }
                self.listen = modo.read_listen() if d.split else None
                self.workers = {
                    "they": Worker("they", "traducir_en_vivo.py", they, self.job, self._on_event, self._on_exit),
                    "me": Worker("me", "hablar_en_ingles.py", me, self.job, self._on_event, self._on_exit),
                }
                iniciar.save_state([w.proc.pid for w in self.workers.values()])
        self.broadcast_state()
        for text in d.warnings:
            self.broadcast({"kind": "notice", "text": text})
        if not silent:
            self.broadcast({"kind": "notice", "text": f"{meeting} could not be muted. Mute it in Windows, "
                                                      "or you will hear the meeting twice."})

    def stop(self):
        with self.operation:
            self._stop()
        self.broadcast_state()

    def _stop(self):
        with self.lock:
            workers, self.workers = self.workers, {}
            self.mode = None
            self.error = ""
            self.external = False
            self.listen = None
        for w in workers.values():
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(w.proc.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        iniciar.stop()  # also closes console windows opened by the desktop icon
        modo.clear()

    def set_mode(self, mode):
        if mode not in (modo.TRANSLATE, modo.DIRECT):
            raise UserError("Unknown mode.")
        with self.operation:
            with self.lock:
                me = self.workers.get("me")
                if not self.external and not (me and me.ready):
                    raise UserError("The translator for your voice is not running yet.")
            if not modo.wait_confirmation(modo.request_mode(mode)):
                raise UserError("The switch was not confirmed. Mute yourself in the meeting app, "
                                "then close the translator and start it again.")

    # -- Emma, the practice call. She also listens to CABLE Output, so she must not stay in a real meeting.

    PRACTICE_ALIVE = 30  # seconds; a practice window repeats "I'm in" every 10 s

    def practice_report(self, joined):
        with self.lock:
            was = time.monotonic() - self.practice_seen < self.PRACTICE_ALIVE
            self.practice_seen = time.monotonic() if joined else 0.0
            now = bool(joined)
        if was != now:
            self.broadcast_state()

    @staticmethod
    def _words(text):
        return re.findall(r"[a-z']+", text.lower())

    def _someone_else(self, english):
        """True if Emma is in the call and the call just said something she did not say."""
        if time.monotonic() - self.practice_seen >= self.PRACTICE_ALIVE:
            return False
        words = self._words(english)
        if len(words) < 4:
            return False  # "Great." or "Okay": too short to tell who said it
        recent = [said for when, said in self.practice_said if time.monotonic() - when < 90]
        best = max((sum(w in said for w in words) / len(words) for said in recent), default=0)
        return best < 0.6

    def practice_spoke(self, text):
        with self.lock:
            self.practice_said.append((time.monotonic(), set(self._words(text))))

    def end_practice(self, reason):
        with self.lock:
            self.practice_seen = 0.0
        self.broadcast({"kind": "practice-end", "reason": reason})
        self.broadcast_state()

    def open_meeting(self, url, panel):
        url = check_link(url)
        self.end_practice("real-meeting")
        edge = reunion.find_edge()
        if not edge:
            raise UserError("Microsoft Edge was not found. The translated meeting window needs it.")
        with self.lock:
            ready = len(self.workers) == 2
        if not ready:
            self.start()
        with self.lock:
            version = reunion.prepare(panel, self.devices["output"])
            self.meeting = {"url": url, "version": version}
        reunion.set_default_microphone()
        reunion.open_window(edge, f"{panel}/meeting")

    def repair_meeting(self, panel):
        """The meeting window lost its protection: close it, and open it again protected."""
        edge = reunion.find_edge()
        with self.lock:
            if not self.meeting or not edge:
                raise UserError("Open the meeting again from the translator panel.")
            version = reunion.prepare(panel, self.devices.get("output", ""))
            self.meeting["version"] = version
        reunion.close_window()
        reunion.set_default_microphone()
        reunion.open_window(edge, f"{panel}/meeting")

    # -- your own voice

    VOICE_SPEECH_NEEDED = 45   # seconds of speech for a good voice print
    VOICE_SPEECH_MINIMUM = 20
    VOICE_MAX_SECONDS = 90

    def record_voice(self):
        with self.operation:
            with self.lock:
                if self.workers or self.external:
                    raise UserError("Close the translator first, or it would translate what you read and send it to the call.")
                if self.voice_job and self.voice_job.get("state") in ("recording", "processing"):
                    raise UserError("Your voice is already being recorded.")
            if not tu_voz.available():
                raise UserError("The voice model is missing. Run SETUP.bat again.")
            cfg = iniciar.load_config()
            with audio_lock:
                d = iniciar.resolve(cfg)
            if d.mic is None or "cable" in d.mic["name"].lower():
                raise UserError("Choose your real microphone in Settings first.")
            self.voice_stop.clear()
            self._voice_update(state="recording", seconds=0, speech=0, message="")
        threading.Thread(target=self._record_voice, args=(d.mic, cfg), daemon=True).start()

    def stop_voice(self):
        self.voice_stop.set()

    def delete_voice(self):
        with self.lock:
            if self.voice_job and self.voice_job.get("state") in ("recording", "processing"):
                raise UserError("Wait until the recording finishes.")
        for path in [tu_voz.MY_VOICE]:
            if os.path.exists(path):
                os.remove(path)
        save_config({"my_voice": False})
        self.broadcast_state()

    def _voice_update(self, **changes):
        with self.lock:
            self.voice_job = None if changes.get("state") is None else {**(self.voice_job or {}), **changes}
        self.broadcast_state()

    def _record_voice(self, mic, cfg):
        import numpy as np
        import pyaudiowpatch as pyaudio
        from voz import _resample, synthesize
        speech = []
        try:
            channels, rate = int(mic["maxInputChannels"]), int(mic["defaultSampleRate"])
            block = rate // 10
            with audio_lock:
                p = pyaudio.PyAudio()
            stream = p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                            input_device_index=mic["index"], frames_per_buffer=block)
            floor, heard, started, last = 0.004, 0.0, time.monotonic(), 0.0
            try:
                while not self.voice_stop.is_set():
                    data = np.frombuffer(stream.read(block, exception_on_overflow=False), np.int16)
                    audio = data.astype(np.float32).reshape(-1, channels).mean(axis=1) / 32768
                    level = float(np.sqrt(np.mean(audio ** 2)))
                    if level >= max(cfg["mic_threshold"] * 1.5, floor * 3):
                        speech.append(audio)  # only your speech is kept, in memory, for the voice print
                        heard += 0.1
                    else:
                        floor += (min(level, 0.02) - floor) * 0.05
                    elapsed = time.monotonic() - started
                    if heard >= self.VOICE_SPEECH_NEEDED or elapsed >= self.VOICE_MAX_SECONDS:
                        break
                    if elapsed - last >= 0.25:
                        last = elapsed
                        self._voice_update(state="recording", seconds=round(elapsed), speech=round(heard), level=level)
            finally:
                stream.close()
                p.terminate()
            if heard < self.VOICE_SPEECH_MINIMUM:
                self._voice_update(state="error", message=f"Only {heard:.0f} seconds of your voice were heard. "
                                   f"Read the text aloud, close to the microphone, for about a minute.")
                return
            self._voice_update(state="processing", message="Making your voice print")
            changer = tu_voz.VoiceChanger()
            mine = _resample(np.concatenate(speech), rate, tu_voz.RATE)
            speech.clear()  # the recording itself is not kept
            changer.save(changer.print_of(mine), tu_voz.MY_VOICE)
            self._voice_update(state="processing", message="Studying the English voice, once (about 30 seconds)")
            changer.source_print(cfg["english_voice"], synthesize)
            save_config({"my_voice": True})
            self._voice_update(state="done", message="")
        except Exception as e:
            log_error()
            self._voice_update(state="error", message=f"Your voice could not be recorded: {e}")
        finally:
            speech.clear()
            with self.lock:
                if self.voice_job and self.voice_job.get("state") in ("done", "error"):
                    self.voice_job = None  # the page has already been told
            self.broadcast_state()

    def set_listen(self, voice, original, speed):
        save_config({"speak_spanish": voice, "original_volume": original, "spanish_speed": speed})
        with self.operation:
            with self.lock:
                if not self.listen:
                    raise UserError("The meeting plays in your headphones. Choose another output for it in Settings.")
                modo.write_listen(voice, original, speed)
                self.listen = modo.read_listen()
        self.broadcast_state()


def check_link(url):
    if not isinstance(url, str) or len(url) > 2000:
        raise UserError("Paste the link of the meeting.")
    url = url.strip()
    if url and "://" not in url:
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port  # raises ValueError if it is not a number
        valid = parts.scheme in ("http", "https") and parts.hostname and not re.search(r"\s", url)
    except ValueError:
        valid = False
    if not valid:
        raise UserError("That is not a web link. It should look like https://meet.google.com/abc-defg-hij")
    return url


# ---------------------------------------------------------------- practice call

PRACTICE_VOICE = "en-US-JennyNeural"
PRACTICE_RATE = 24000
practice_cache = collections.OrderedDict()

# Runs in the browser's audio thread: hands the microphone audio to the practice page.
PRACTICE_RECORDER = b"""
registerProcessor("recorder", class extends AudioWorkletProcessor {
  constructor() { super(); this.block = new Float32Array(2048); this.used = 0; }
  process(inputs) {
    const input = inputs[0][0];
    if (input) {
      this.block.set(input, this.used);
      this.used += input.length;
      if (this.used === this.block.length) { this.port.postMessage(this.block.slice()); this.used = 0; }
    }
    return true;
  }
});
"""


def practice_voice(text):
    """What the simulated person says, as a WAV file."""
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        raise UserError("Write a sentence of up to 300 characters.")
    text = text.strip()
    translator.practice_spoke(text)
    if text not in practice_cache:
        import io
        import wave

        import numpy as np

        from voz import synthesize
        audio = synthesize(text, PRACTICE_VOICE, "+0%", PRACTICE_RATE)
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(PRACTICE_RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        practice_cache[text] = out.getvalue()
        while len(practice_cache) > 30:
            practice_cache.popitem(last=False)
    return practice_cache[text]


# ---------------------------------------------------------------- web server

translator = Translator()


class Handler(BaseHTTPRequestHandler):
    server_version = "panel"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _allowed_host(self):
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        self._send(403, b"Forbidden", "text/plain")
        return False

    def _send(self, code, body, content_type, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, data):
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self):
        if not self._allowed_host():
            return
        if self.path == "/":
            self._page("panel.html")
        elif self.path == "/practice":
            self._page("practice.html")
        elif self.path == "/meeting":
            self._page("meeting.html")
        elif self.path == "/practice-recorder.js":
            self._send(200, PRACTICE_RECORDER, "text/javascript")
        elif self.path == "/api/ping":
            self._json(200, {"app": APP})
        elif self.path == "/api/devices":
            self._json(200, list_devices())
        elif self.path == "/events":
            self._events()
        else:
            self._send(404, b"Not found", "text/plain")

    def _page(self, name):
        nonce = secrets.token_urlsafe(16)
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            page = f.read()
        page = (page.replace("{{NONCE}}", nonce).replace("{{TOKEN}}", TOKEN)
                .replace("{{VOICES}}", json.dumps(VOICES))
                .replace("{{SPANISH_VOICES}}", json.dumps(SPANISH_VOICES))
                .replace("{{MEETING}}", json.dumps(translator.meeting).replace("<", "\\u003c")))
        # 'self' is only for practice-recorder.js; blob: only for playing audio made in the page
        policy = (f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                  "connect-src 'self'; img-src data:; media-src blob:; base-uri 'none'; form-action 'none'; "
                  "frame-ancestors 'none'")
        self._send(200, page.encode(), "text/html; charset=utf-8", [("Content-Security-Policy", policy)])

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        client = translator.subscribe()
        try:
            while client in translator.clients:
                try:
                    data = f"data: {json.dumps(client.get(timeout=5))}\n\n"
                except queue.Empty:
                    data = ": still here\n\n"
                self.wfile.write(data.encode())
        except OSError:
            pass  # page closed
        finally:
            translator.unsubscribe(client)

    def do_POST(self):
        if not self._allowed_host():
            return
        if not secrets.compare_digest(self.headers.get("X-Panel-Token", ""), TOKEN):
            return self._json(403, {"error": "This page is from an earlier session. Reload it."})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 10_000:
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "Bad request."})
        try:
            if self.path == "/api/start":
                translator.start()
            elif self.path == "/api/stop":
                translator.stop()
            elif self.path == "/api/mode":
                translator.set_mode(body.get("mode"))
            elif self.path == "/api/meeting":
                translator.open_meeting(body.get("url"), f"http://127.0.0.1:{self.server.server_address[1]}")
            elif self.path == "/api/voice/record":
                translator.record_voice()
            elif self.path == "/api/voice/stop":
                translator.stop_voice()
            elif self.path == "/api/voice/delete":
                translator.delete_voice()
            elif self.path == "/api/meeting/repair":
                translator.repair_meeting(f"http://127.0.0.1:{self.server.server_address[1]}")
            elif self.path == "/api/practice":
                translator.practice_report(body.get("joined") is True)
            elif self.path == "/api/practice/end":
                translator.end_practice("panel")
            elif self.path == "/api/listen":
                translator.set_listen(body.get("voice"), body.get("original"), body.get("speed"))
            elif self.path == "/api/config":
                save_config(body)
                translator.broadcast_state()
            elif self.path == "/api/practice-voice":
                return self._send(200, practice_voice(body.get("text")), "audio/wav")
            else:
                return self._json(404, {"error": "Not found."})
            self._json(200, {"ok": True})
        except UserError as e:
            self._json(409, {"error": str(e)})
        except ConnectionError:
            pass  # the page closed before the answer arrived
        except Exception as e:
            log_error()
            self._json(500, {"error": f"Unexpected problem: {e}. Details are in panel.log."})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, "reuse" would let two programs share the port

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # a page that closed mid-answer is normal
            log_error()


def log_error():
    with open(os.path.join(HERE, "panel.log"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + traceback.format_exc() + "\n")


def is_our_panel(port):
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/api/ping")
        return json.loads(c.getresponse().read()).get("app") == APP
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False


def main():
    show = "--sin-navegador" not in sys.argv
    server = None
    for port in PORTS:
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            if is_our_panel(port):  # already open: just show it
                if show:
                    webbrowser.open(f"http://127.0.0.1:{port}/")
                return
    if server is None:
        raise RuntimeError("No free port between 8737 and 8746.")
    if not iniciar.running_pids():
        silencio.restore()  # the last run ended without giving the sound back
    if show:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # started without a console, so a crash would otherwise be invisible
        log_error()
        win32api.MessageBox(0, f"The translator panel could not start:\n\n{error}\n\nDetails are in panel.log.",
                            "Call translator", 0x10)
