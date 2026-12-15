"""
Your own voice for the English: changes the timbre of the English voice to yours, inside this PC.

Uses the tone color converter of OpenVoice V2 (MIT license, folder openvoice/). Nothing is sent anywhere.
Files in voz_propia/:
  modelo/       the converter (downloaded once by SETUP)
  mi_voz.pt     your voice print, made from your recording. Delete it to stop using your voice.
  fuente_*.pt   print of each English voice, made automatically the first time
"""

import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, "voz_propia")
MODEL = os.path.join(FOLDER, "modelo")
MY_VOICE = os.path.join(FOLDER, "mi_voz.pt")
RATE = 22050

# English sentences to learn the timbre of the English voice that will be changed
SAMPLE_TEXT = [
    "Good morning. I wanted to talk to you about the project and the next steps for this week.",
    "We finished the design yesterday, and the client would like to review it on Monday afternoon.",
    "Could you send me the report before lunch? I think we should move the meeting to Thursday.",
    "That sounds great. Let me know if you need anything else from my side.",
]


def available():
    return os.path.exists(os.path.join(MODEL, "checkpoint.pth"))


def has_my_voice():
    return os.path.exists(MY_VOICE)


class VoiceChanger:
    def __init__(self, threads=4):
        import torch

        from openvoice import utils
        from openvoice.models import SynthesizerTrn
        torch.set_num_threads(threads)
        self.torch = torch
        self.hps = utils.get_hparams_from_file(os.path.join(MODEL, "config.json"))
        self.model = SynthesizerTrn(0, self.hps.data.filter_length // 2 + 1, n_speakers=0, **self.hps.model)
        checkpoint = torch.load(os.path.join(MODEL, "checkpoint.pth"), map_location="cpu", weights_only=True)
        missing, _ = self.model.load_state_dict(checkpoint["model"], strict=False)
        if missing:
            raise RuntimeError(f"The voice model is incomplete: {missing[:3]}")
        self.model.eval()

    def _spectrogram(self, audio):
        from openvoice.mel_processing import spectrogram_torch
        d = self.hps.data
        y = self.torch.FloatTensor(np.asarray(audio, dtype=np.float32)).unsqueeze(0)
        return spectrogram_torch(y, d.filter_length, d.sampling_rate, d.hop_length, d.win_length, center=False)

    def print_of(self, audio, piece_seconds=10):
        """Voice print of a recording at 22050 Hz: the average over pieces of a few seconds."""
        step = int(RATE * piece_seconds)
        pieces = [audio[i:i + step] for i in range(0, len(audio), step) if len(audio[i:i + step]) > RATE * 2]
        if not pieces:
            raise ValueError("The recording is too short")
        with self.torch.no_grad():
            prints = [self.model.ref_enc(self._spectrogram(p).transpose(1, 2)).unsqueeze(-1) for p in pieces]
        return self.torch.stack(prints).mean(0)

    def convert(self, audio, source, target, tau=0.3):
        """audio at 22050 Hz with the timbre of `source`, returned with the timbre of `target`."""
        spec = self._spectrogram(audio)
        lengths = self.torch.LongTensor([spec.size(-1)])
        with self.torch.no_grad():
            out = self.model.voice_conversion(spec, lengths, sid_src=source, sid_tgt=target, tau=tau)[0]
        return out[0, 0].numpy().astype(np.float32)

    def save(self, voice_print, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.torch.save(voice_print, path)

    def load(self, path):
        return self.torch.load(path, map_location="cpu", weights_only=True)

    def source_print(self, english_voice, synthesize):
        """Print of an English voice, made once from a few sentences and kept in voz_propia/."""
        path = os.path.join(FOLDER, f"fuente_{english_voice}.pt")
        if os.path.exists(path):
            return self.load(path)
        audio = np.concatenate([synthesize(text, english_voice, "+0%", RATE) for text in SAMPLE_TEXT])
        voice_print = self.print_of(audio)
        self.save(voice_print, path)
        return voice_print
