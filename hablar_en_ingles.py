"""
Voice translator: you speak Spanish into your microphone, the script says it in
English into a virtual microphone (VB-Audio Virtual Cable) that the meeting app uses.

Flow: real mic -> Whisper (Spanish, local) -> Google Translate (es->en) -> edge-tts
(English voice) -> "CABLE Input". In the meeting app pick "CABLE Output" as microphone.

Usage:
    .venv\\Scripts\\python.exe hablar_en_ingles.py
    .venv\\Scripts\\python.exe hablar_en_ingles.py --escuchar          (also hear the English in your headphones)
    .venv\\Scripts\\python.exe hablar_en_ingles.py --modelo small      (more accurate, slower)
    .venv\\Scripts\\python.exe hablar_en_ingles.py --voz en-US-AriaNeural
    .venv\\Scripts\\python.exe hablar_en_ingles.py --dispositivos      (list devices)
    .venv\\Scripts\\python.exe hablar_en_ingles.py --mic 15 --salida 20

With --seguir-modo (used by iniciar.py) the launcher can switch this window live between
translating and "direct" mode, where your real voice goes straight to the call.

Use headphones so the English voice does not leak back into your microphone.
Ctrl+C to quit. Everything is logged in transcripciones\\voz_YYYY-MM-DD_HHMMSS.txt
"""

import argparse
import os
import re
import queue
import threading
import time
from datetime import datetime

import numpy as np
import pyaudiowpatch as pyaudio

import eventos
import modo
from traducir_en_vivo import (
    BLOQUE_SEG,
    SAMPLE_RATE_WHISPER,
    Segmentador,
    TraductorGoogle,
    a_16k_mono,
    configurar_consola,
    texto_util,
)
from voz import CAPTURE_SEG, LIVE_CUSHION_SEG, LiveConverter, Player, rms, synthesize
from voz import _resample as voz_resample

BLOCKS_PER_SEGMENT = round(BLOQUE_SEG / CAPTURE_SEG)
MIC_SILENT_SECONDS = 3  # a microphone that sends nothing for this long is reopened
MIC_REOPEN_TRIES = 5    # then the translator stops and the panel says why


def wasapi_devices(p):
    api = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d["hostApi"] == api and not d.get("isLoopbackDevice"):
            yield d


def list_devices(p):
    print("Microphones (--mic N):")
    for d in wasapi_devices(p):
        if d["maxInputChannels"] > 0:
            print(f"  {d['index']:3d}  {d['name']}")
    print("\nOutputs (--salida N / --escuchar-en N):")
    for d in wasapi_devices(p):
        if d["maxOutputChannels"] > 0:
            print(f"  {d['index']:3d}  {d['name']}")


def find_cable(p):
    for d in wasapi_devices(p):
        if d["maxOutputChannels"] > 0 and "CABLE Input" in d["name"]:
            return d
    return None


class VoiceMode:
    """Current mode. Every switch starts a new epoch; phrases from an older epoch are never played."""

    def __init__(self, players, phrases):
        self.players = players
        self.phrases = phrases
        self.lock = threading.Lock()
        self.epoch = 0
        self.direct = False
        self.hearing = False  # you are speaking right now (set by the main loop)

    def put(self, audio):
        """Used by Segmentador as its output queue: tags each phrase with the epoch it belongs to."""
        self.phrases.put((self.epoch, audio))

    def switch(self, direct):
        with self.lock:
            self.epoch += 1
            self.direct = direct
            for player in self.players:
                player.flush()
        if direct:
            # head start, see LIVE_CUSHION_SEG
            self.players[0].play_live(np.zeros(int(self.players[0].rate * LIVE_CUSHION_SEG), dtype=np.float32))

    def play_phrase(self, epoch, clips):
        """Plays the phrase unless the mode changed while it was being prepared."""
        with self.lock:
            if epoch != self.epoch:
                return False
            for player, audio in clips:
                player.play(audio)
            return True


def set_priority(direct):
    """High priority only in direct mode: live audio must not wait behind other programs, but
    while translating, Whisper at high priority could slow down the meeting app."""
    import win32api
    import win32process
    try:
        win32process.SetPriorityClass(win32api.GetCurrentProcess(),
                                      win32process.HIGH_PRIORITY_CLASS if direct
                                      else win32process.NORMAL_PRIORITY_CLASS)
    except Exception as e:
        print(f"(could not change priority: {e})", flush=True)


def announce(direct):
    import ctypes
    if direct:
        ctypes.windll.kernel32.SetConsoleTitleW("I SAY - DIRECT: YOUR REAL VOICE IS LIVE")
        print("\033[93m>>> TRANSLATION OFF. Your real voice is going to the call.\033[0m\n", flush=True)
    else:
        ctypes.windll.kernel32.SetConsoleTitleW("I SAY (ES - EN) - TRANSLATING")
        print("\033[92m>>> TRANSLATION ON. Speak Spanish and pause.\033[0m\n", flush=True)


class OwnVoice:
    """Says the English with your own timbre (see tu_voz.py). Sentence by sentence: the first one plays
    while the next is being converted, so it starts sooner."""

    def __init__(self, english_voice):
        import tu_voz
        self.tu_voz = tu_voz
        self.changer = tu_voz.VoiceChanger()
        self.target = self.changer.load(tu_voz.MY_VOICE)
        self.source = self.changer.source_print(english_voice, synthesize)
        # the first conversion is much slower; do it now instead of on your first phrase
        self.changer.convert(np.zeros(tu_voz.RATE, dtype=np.float32), self.source, self.target)

    @staticmethod
    def sentences(text):
        parts, current = [], ""
        for piece in re.split(r"(?<=[.!?])\s+", text.strip()):
            current = f"{current} {piece}".strip()
            if len(current.split()) >= 4:  # very short pieces sound better together with the next one
                parts.append(current)
                current = ""
        if current:
            parts.append(current) if not parts else parts.__setitem__(-1, f"{parts[-1]} {current}")
        return parts

    def speak(self, english, args, players, voice_mode, epoch):
        rate = self.tu_voz.RATE
        for sentence in self.sentences(english):
            raw = synthesize(sentence, args.voz, args.velocidad, rate)
            mine = self.changer.convert(raw, self.source, self.target)
            mine *= rms(raw) / max(rms(mine), 1e-6)  # same loudness as before
            clips = [(pl, voz_resample(mine, rate, pl.rate)) for pl in players]
            if not voice_mode.play_phrase(epoch, clips):
                return False
        return True


# A phrase that ends like this is probably not finished: you paused to think, not to stop.
_UNFINISHED = re.compile(
    r"(?:,|\.\.\.|…|-|\b(?:y|e|o|u|ni|que|pero|porque|aunque|como|cuando|donde|mientras|si|sino|pues|entonces"
    r"|o sea|de|del|a|al|en|con|por|para|sin|sobre|entre|hasta|desde|hacia|según|tras|el|la|los|las|lo|un|una|unos"
    r"|unas|mi|mis|tu|tus|su|sus|nuestro|nuestra|nuestros|nuestras|este|esta|estos|estas|ese|esa|esos|esas|aquel"
    r"|aquella|muy|más|menos|tan|tanto|es|son|era|eran|fue|está|están|estoy|estaba|soy|eres|somos|voy|vas|va|vamos"
    r"|van|he|has|ha|hemos|han|había|tengo|tienes|tiene|hay|puedo|puedes|quiero|quería|me|te|se|le|les|nos|eh|em"
    r"|este))[\s.!?¿¡]*$",
    re.IGNORECASE,
)


# A last "word" of one letter is usually a cut-off word, or "y" misheard (for example as "R.")
_CUT_LETTER = re.compile(r"\b(?![aeoyuAEOYU]\b)[^\W\d_][\s.!?]*$")


# "Si tienes tiempo mañana." alone is half a sentence: the part after the condition is still coming.
_ONLY_CONDITION = re.compile(r"^[¿¡\s]*(?:si|cuando|aunque|porque|mientras|en cuanto|apenas)\b[^,;:]*[.…]?$", re.IGNORECASE)


def sounds_unfinished(text):
    text = text.strip()
    return bool(_UNFINISHED.search(text) or _CUT_LETTER.search(text) or _ONLY_CONDITION.search(text))


def worker(phrases, model, translator, args, players, log_path, stop, voice_mode, own_voice=None):
    """Turns each phrase into English. If a phrase sounds unfinished, it waits up to --espera-incompleta
    seconds for the rest, joins both parts and recognizes them again as one phrase."""
    phrase_id = 0
    waiting = None  # {"epoch", "audio", "text", "until", "limit"}: an unfinished phrase, not sent yet

    def recognize(audio):
        segments, _ = model.transcribe(audio, language="es", beam_size=1, vad_filter=True,
                                       condition_on_previous_text=False)
        return texto_util(segments)

    def send(epoch, spanish):
        nonlocal phrase_id
        english = translator.translate(spanish)
        hour = datetime.now().strftime("%H:%M:%S")
        print(f"\033[90m[{hour}] ES: {spanish}\033[0m")
        print(f"\033[92m[{hour}] EN: {english}\033[0m\n", flush=True)
        phrase_id += 1
        eventos.emit("phrase", id=phrase_id, time=hour, es=spanish, en=english, state="preparing")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{hour}] ES: {spanish}\n[{hour}] EN: {english}\n\n")
        sent = None
        if own_voice:
            try:
                sent = own_voice.speak(english, args, players, voice_mode, epoch)
            except Exception as e:
                print(f"(your own voice failed, using the normal one: {e})", flush=True)
                eventos.emit("notice", text=f"Your own voice failed for one phrase, so it used the normal English voice: {e}")
        if sent is None:
            cache = {}
            for player in players:
                if player.rate not in cache:
                    cache[player.rate] = synthesize(english, args.voz, args.velocidad, player.rate)
            sent = voice_mode.play_phrase(epoch, [(pl, cache[pl.rate]) for pl in players])
        eventos.emit("phrase_state", id=phrase_id, state="sent" if sent else "cancelled")
        if not sent:
            print("\033[33m(not sent: you switched mode before it was ready)\033[0m\n", flush=True)

    while not stop.is_set():
        try:
            now = time.monotonic()
            timeout = 0.5 if not waiting else max(0.05, waiting["until"] - now)
            try:
                epoch, audio = phrases.get(timeout=timeout)
            except queue.Empty:
                if waiting and time.monotonic() >= waiting["until"]:
                    if voice_mode.hearing and time.monotonic() < waiting["limit"]:
                        waiting["until"] = time.monotonic() + 0.3  # you are talking again: the rest is coming
                        continue
                    held, waiting = waiting, None
                    if held["epoch"] == voice_mode.epoch:
                        send(held["epoch"], held["text"])
                continue
            if epoch != voice_mode.epoch:
                waiting = None
                continue
            if waiting and waiting["epoch"] == epoch:
                gap = np.zeros(int(SAMPLE_RATE_WHISPER * 0.3), dtype=np.float32)
                audio = np.concatenate([waiting["audio"], gap, audio])
            waiting = None
            spanish = recognize(audio)
            if not spanish:
                continue
            seconds = len(audio) / SAMPLE_RATE_WHISPER
            if args.espera_incompleta > 0 and sounds_unfinished(spanish) and seconds < 25:
                print(f"\033[90m(waiting for the rest: {spanish})\033[0m", flush=True)
                now = time.monotonic()
                waiting = {"epoch": epoch, "audio": audio, "text": spanish,
                           "until": now + args.espera_incompleta, "limit": now + args.espera_incompleta + 8}
                continue
            send(epoch, spanish)
        except Exception as e:
            print(f"Error: {e}", flush=True)
            eventos.emit("error", text=f"A phrase of yours was not sent: {e}")


def main():
    ap = argparse.ArgumentParser(description="Speak Spanish, send English voice to a virtual mic")
    ap.add_argument("--dispositivos", action="store_true", help="list devices and exit")
    ap.add_argument("--mic", type=int, help="microphone index (default: Windows default mic)")
    ap.add_argument("--salida", type=int, help="output index (default: CABLE Input)")
    ap.add_argument("--escuchar", action="store_true", help="also play the English on the default speakers/headphones")
    ap.add_argument("--escuchar-en", type=int, help="device index to hear the English on (implies --escuchar)")
    ap.add_argument("--volumen-escucha", type=float, default=0.5, help="volume of your own monitoring (0-1)")
    ap.add_argument("--modelo", default="base", help="Whisper model: base (default, fast), small (more accurate), medium")
    ap.add_argument("--voz", default="en-US-GuyNeural",
                    help="edge-tts voice, e.g. en-US-GuyNeural (male), en-US-AriaNeural (female), en-GB-RyanNeural; or offline (Windows voice, no internet)")
    ap.add_argument("--velocidad", default="+0%", help="speech rate, e.g. +10%% or -10%%")
    ap.add_argument("--umbral", type=float, default=0.01, help="minimum volume considered speech")
    ap.add_argument("--silencio", type=float, default=0.7, help="seconds of silence that end a phrase")
    ap.add_argument("--max", type=float, default=12.0, help="max phrase length in seconds")
    ap.add_argument("--seguir-modo", action="store_true",
                    help="let iniciar.py switch between translating and direct voice")
    ap.add_argument("--espera-incompleta", type=float, default=1.5,
                    help="extra seconds to wait when a phrase sounds unfinished (0 = never wait)")
    ap.add_argument("--mi-voz", action="store_true", help="say the English with your own voice (record it in the panel)")
    ap.add_argument("--eventos", action="store_true", help="also print events for the web panel")
    args = ap.parse_args()
    eventos.enabled = args.eventos

    configurar_consola()
    p = pyaudio.PyAudio()

    if args.dispositivos:
        list_devices(p)
        p.terminate()
        return

    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    mic = p.get_device_info_by_index(args.mic if args.mic is not None else wasapi["defaultInputDevice"])

    out = p.get_device_info_by_index(args.salida) if args.salida is not None else find_cable(p)
    if out is None:
        print("VB-Audio Virtual Cable not found ('CABLE Input').")
        print("Install it from https://vb-audio.com/Cable/ and reboot, or pick an output with --salida N.")
        list_devices(p)
        p.terminate()
        return

    print(f"Loading Whisper '{args.modelo}' (first time downloads it)...", flush=True)
    from faster_whisper import WhisperModel
    model = WhisperModel(args.modelo, device="cpu", compute_type="int8")
    translator = TraductorGoogle("es", "en")
    own_voice = None
    if args.mi_voz:
        print("Loading your own voice (the first time it also studies the English voice, about 30 s)...", flush=True)
        try:
            own_voice = OwnVoice(args.voz)
        except Exception as e:
            print(f"(your own voice could not be loaded: {e})", flush=True)
            eventos.emit("notice", text=f"Your own voice could not be loaded, so the normal English voice is used: {e}")

    players = [Player(p, out)]
    if args.escuchar or args.escuchar_en is not None:
        mon_idx = args.escuchar_en if args.escuchar_en is not None else wasapi["defaultOutputDevice"]
        players.append(Player(p, p.get_device_info_by_index(mon_idx), args.volumen_escucha))

    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "transcripciones")
    os.makedirs(folder, exist_ok=True)
    log_path = os.path.join(folder, datetime.now().strftime("voz_%Y-%m-%d_%H%M%S.txt"))

    channels = int(mic["maxInputChannels"])
    rate = int(mic["defaultSampleRate"])
    blocks = queue.Queue()
    phrases = queue.Queue()
    stop = threading.Event()
    voice_mode = VoiceMode(players, phrases)
    converter = LiveConverter(channels, rate, players[0].rate)

    def callback(data, frames, info, status):
        blocks.put(data)
        return (None, pyaudio.paContinue)

    def open_mic():
        """Opens the microphone; after it was unplugged, the same device may have another number."""
        candidates = [mic["index"]] + [d["index"] for d in wasapi_devices(p)
                                       if d["name"] == mic["name"] and d["index"] != mic["index"]]
        last_error = None
        for index in candidates:
            try:
                return p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                              input_device_index=index, frames_per_buffer=int(rate * CAPTURE_SEG),
                              stream_callback=callback)
            except Exception as e:
                last_error = e
        raise OSError(f"cannot open {mic['name']}: {last_error}")

    stream = open_mic()
    threading.Thread(target=worker, args=(phrases, model, translator, args, players, log_path, stop, voice_mode, own_voice),
                     daemon=True).start()

    seg = Segmentador(args.umbral, args.silencio, args.max, voice_mode)
    print(f"Microphone: {mic['name']}")
    print(f"Sending English to: {out['name']}  -> in the meeting app choose 'CABLE Output' as microphone")
    if len(players) > 1:
        print(f"Monitoring on: {players[1].device['name']}")
    print(f"Log: {log_path}")
    print("Speak Spanish and pause. Ctrl+C to quit.\n", flush=True)

    stream.start_stream()
    eventos.emit("ready")
    eventos.emit("mode", mode=modo.TRANSLATE)
    request = None
    next_check = 0.0
    next_level = 0.0
    mic_peak = 0.0
    pending = []
    # A microphone sends blocks all the time, even in silence. If they stop, it was unplugged or Windows
    # reset it: reopen it instead of staying open without hearing you (it happened, for two days).
    last_data = time.monotonic()
    reopen_tries = 0
    try:
        while True:
            if args.seguir_modo and time.monotonic() >= next_check:
                next_check = time.monotonic() + 0.1
                new = modo.read_request()
                if new and new != request:
                    request = new
                    direct = request[0] == modo.DIRECT
                    if direct != voice_mode.direct:
                        seg.descartar()
                        pending.clear()
                        set_priority(direct)
                        voice_mode.switch(direct)
                        announce(direct)
                    modo.confirm(request)
                    eventos.emit("mode", mode=request[0])
            if args.eventos and time.monotonic() >= next_level:
                next_level = time.monotonic() + 0.1
                eventos.emit("level", mic=round(mic_peak, 4), call=round(players[0].take_peak(), 4))
                mic_peak = 0.0
            try:
                data = blocks.get(timeout=0.3)
            except queue.Empty:
                if not voice_mode.direct:
                    seg.agregar(np.zeros(int(SAMPLE_RATE_WHISPER * BLOQUE_SEG), dtype=np.float32))
                if time.monotonic() - last_data > MIC_SILENT_SECONDS:
                    reopen_tries += 1
                    if reopen_tries > MIC_REOPEN_TRIES:
                        print(f"MicrophoneError: {mic['name']} stopped sending sound and could not be reopened. "
                              "Check that it is connected, then press Restart translator.", flush=True)
                        eventos.emit("error", text=f"Your microphone ({mic['name']}) stopped sending sound and could "
                                                   "not be reopened. Check that it is connected, then press Restart translator.")
                        raise SystemExit(3)
                    print(f"(microphone silent for {MIC_SILENT_SECONDS} s: reopening it, try {reopen_tries})", flush=True)
                    if reopen_tries == 1:
                        eventos.emit("notice", text=f"Your microphone ({mic['name']}) stopped sending sound. Reconnecting it…")
                    try:
                        stream.close()
                    except Exception:
                        pass
                    try:
                        stream = open_mic()
                        stream.start_stream()
                    except Exception as e:
                        print(f"(could not reopen the microphone: {e})", flush=True)
                    last_data = time.monotonic()
                continue
            last_data = time.monotonic()
            if reopen_tries:
                print("(microphone back)", flush=True)
                eventos.emit("notice", text=f"Your microphone ({mic['name']}) is back.")
                reopen_tries = 0
            if voice_mode.direct:
                live = converter.convert(data)
                players[0].play_live(live)
                mic_peak = max(mic_peak, rms(live))
                continue
            pending.append(data)
            if len(pending) == BLOCKS_PER_SEGMENT:
                block = a_16k_mono(b"".join(pending), channels, rate)
                seg.agregar(block)
                voice_mode.hearing = seg.hay_voz
                mic_peak = max(mic_peak, rms(block))
                pending.clear()
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        stop.set()
        stream.stop_stream()
        stream.close()
        for pl in players:
            pl.close()
        p.terminate()


if __name__ == "__main__":
    main()
