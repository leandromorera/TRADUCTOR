"""
Sound output and text-to-speech shared by both translators.
"""

import asyncio
import io
import queue
import threading
import time

import numpy as np
import pyaudiowpatch as pyaudio

import eventos

CAPTURE_SEG = 0.02  # microphone block size; small so direct mode has little delay
LIVE_CUSHION_SEG = 0.08  # direct mode: audio kept in reserve so timing jitter does not cause gaps
MAX_LIVE_BACKLOG = 12  # direct mode: past this many waiting blocks (240 ms), drop instead of lagging


def rms(audio):
    return float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0


class Player:
    """Plays mono float32 audio on one output device: whole phrases, or live microphone blocks."""

    def __init__(self, p, device, volume=1.0):
        self.device = device
        self.rate = int(device["defaultSampleRate"])
        self.channels = min(2, int(device["maxOutputChannels"]))
        self.volume = volume
        self.stream = p.open(
            format=pyaudio.paFloat32, channels=self.channels, rate=self.rate,
            output=True, output_device_index=device["index"],
        )
        self.queue = queue.Queue()
        self.generation = 0
        self.samples_left = 0  # approximate; used to notice when speech falls behind
        self.last_live = 0.0
        self.peak = 0.0  # loudest level played since the last take_peak()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            item = self.queue.get()
            if item is None:
                break
            generation, audio = item
            data = np.clip(audio * self.volume, -1, 1).astype(np.float32)
            if self.channels > 1:
                data = np.repeat(data[:, None], self.channels, axis=1)
            # written in small pieces so flush() can cut a phrase short
            step = int(self.rate * CAPTURE_SEG)
            for i in range(0, len(data), step):
                if generation != self.generation:
                    break
                piece = data[i:i + step]
                self.peak = max(self.peak, rms(piece))
                self.stream.write(piece.tobytes())
            self.samples_left -= len(data)

    def _put(self, audio):
        self.samples_left += len(audio)
        self.queue.put((self.generation, audio))

    def seconds_left(self):
        return max(0, self.samples_left) / self.rate

    def play(self, audio_at_rate):
        # short silence padding so the start/end of the phrase is not cut
        pad = np.zeros(int(self.rate * 0.15), dtype=np.float32)
        self._put(np.concatenate([pad, audio_at_rate, pad]))

    def play_live(self, block):
        if self.queue.qsize() < MAX_LIVE_BACKLOG:
            self._put(block)

    def relay(self, block):
        """play_live for a source that stops sending when it is silent: rebuilds the reserve each time."""
        now = time.monotonic()
        if now - self.last_live > 0.1:
            self._put(np.zeros(int(self.rate * LIVE_CUSHION_SEG), dtype=np.float32))
        self.last_live = now
        self.play_live(block)

    def start_phrase(self):
        """For a phrase that arrives in pieces: returns its mark, to pass to play_part."""
        self._put(np.zeros(int(self.rate * 0.05), dtype=np.float32))
        return self.generation

    def play_part(self, mark, piece):
        if mark == self.generation:  # flush() since the phrase started: drop the rest
            self.samples_left += len(piece)
            self.queue.put((mark, piece))

    def take_peak(self):
        peak, self.peak = self.peak, 0.0
        return peak

    def flush(self):
        """Stops what is playing and forgets everything waiting."""
        self.generation += 1

    def close(self):
        self.queue.put(None)


class LiveConverter:
    """Turns raw microphone blocks into mono float32 at the output rate, without seams between blocks."""

    def __init__(self, channels, src_rate, dst_rate):
        self.channels = channels
        self.src_rate = src_rate
        self.resampler = None
        if src_rate != dst_rate:
            import av
            self.av = av
            self.resampler = av.AudioResampler(format="flt", layout="mono", rate=dst_rate)

    def convert(self, data):
        audio = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
        if self.channels > 1:
            audio = audio.reshape(-1, self.channels).mean(axis=1)
        if self.resampler is None:
            return audio
        frame = self.av.AudioFrame.from_ndarray(audio[None, :], format="flt", layout="mono")
        frame.sample_rate = self.src_rate
        out = [f.to_ndarray()[0] for f in self.resampler.resample(frame)]
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


async def _tts_mp3(text, voice, rate):
    import edge_tts
    buf = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


SILENT = 0.003


def speak_streaming(text, voice, rate, player, first_timeout=3.0, next_timeout=4.0):
    """Plays an online voice while it is still arriving, instead of waiting for all of it.

    Leading and trailing silence are dropped; pauses inside the phrase are kept.
    Returns True if anything was played. Raises if no sound arrived in time, so the caller can fall back.
    """
    import av
    import edge_tts

    async def run():
        codec = av.CodecContext.create("mp3", "r")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=player.rate)
        mark, held, played = None, [], False

        def take(frames):
            nonlocal mark, played
            for frame in frames:
                for out in resampler.resample(frame):
                    piece = out.to_ndarray()[0].astype(np.float32)
                    if np.abs(piece).max(initial=0) <= SILENT:
                        if played:
                            held.append(piece)  # maybe a pause, maybe the silence at the end
                        continue
                    if mark is None:
                        mark = player.start_phrase()
                        sound = np.flatnonzero(np.abs(piece) > SILENT)
                        piece = piece[sound[0]:]
                    for h in held:
                        player.play_part(mark, h)
                    held.clear()
                    player.play_part(mark, piece)
                    played = True

        chunks = edge_tts.Communicate(text, voice, rate=rate).stream().__aiter__()
        timeout = first_timeout
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(chunks.__anext__(), timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    if not played:
                        raise
                    break  # the rest stopped coming: keep what was said
                if chunk["type"] == "audio":
                    for packet in codec.parse(chunk["data"]):
                        take(codec.decode(packet))
                    if played:
                        timeout = next_timeout
        finally:
            try:
                await chunks.aclose()  # closes the connection when we stop early
            except Exception:
                pass
        take(codec.decode(None))
        return played

    return asyncio.run(run())


def _resample(audio, src_rate, dst_rate):
    if src_rate == dst_rate or not len(audio):
        return audio.astype(np.float32)
    n = int(len(audio) * dst_rate / src_rate)
    return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


_sapi = threading.local()


_PRIMARY_LANGUAGE = {"en": 0x09, "es": 0x0A}  # Windows language ids, any country


def synthesize_offline(text, sample_rate, language="en"):
    """Backup voice: a voice built into Windows (offline, more robotic)."""
    import win32com.client
    voices = _sapi.__dict__.setdefault("voices", {})
    if language not in voices:
        import pythoncom
        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        for v in voice.GetVoices():
            if int(v.GetAttribute("Language").split(";")[0], 16) & 0x3FF == _PRIMARY_LANGUAGE[language]:
                voice.Voice = v
                break
        else:
            raise RuntimeError(f"Windows has no voice installed for '{language}'")
        voices[language] = voice
    voice = voices[language]
    stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
    fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
    fmt.Type = 22  # 22 kHz, 16-bit, mono
    stream.Format = fmt
    voice.AudioOutputStream = stream
    voice.Speak(text)
    pcm = np.frombuffer(bytes(stream.GetData()), dtype=np.int16).astype(np.float32) / 32768.0
    return _resample(pcm, 22050, sample_rate)


def synthesize(text, voice, rate, sample_rate, timeout=6.0, attempts=2, language="en"):
    """Natural online voice (edge-tts) with timeout and retry; falls back to the offline voice."""
    from faster_whisper.audio import decode_audio
    if voice == "offline":
        return synthesize_offline(text, sample_rate, language)
    for attempt in range(attempts):
        try:
            mp3 = asyncio.run(asyncio.wait_for(_tts_mp3(text, voice, rate), timeout))
            if mp3:
                return decode_audio(io.BytesIO(mp3), sampling_rate=sample_rate)
        except Exception as e:
            reason = "timeout" if isinstance(e, asyncio.TimeoutError) else str(e)[:80]
            print(f"\033[33m(online voice failed, attempt {attempt + 1}: {reason})\033[0m", flush=True)
    print("\033[33m(using offline Windows voice)\033[0m", flush=True)
    eventos.emit("notice", text="The online voice did not answer, so this phrase used the Windows voice.")
    return synthesize_offline(text, sample_rate, language)
