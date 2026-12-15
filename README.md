# Call translator (English <-> Spanish)

Two directions, running at the same time:

- **THEY SAY (EN -> ES)**: what the other person says in the call is shown in Spanish on screen.
- **I SAY (ES -> EN)**: you speak Spanish; the other person hears an English voice.

## First time (once per computer)

1. Install **VB-Audio Virtual Cable** from https://vb-audio.com/Cable/ (run the setup as administrator, then reboot).
2. Double-click **`SETUP.bat`**. It installs Python packages, downloads the speech models,
   creates the desktop icons and checks your audio devices. Safe to run again any time.

## The web panel (recommended)

Double-click **Traductor - Panel** on the desktop. It opens in your browser and shows:

- **What the call hears right now.** Green: the English voice. Red: your real voice, live. Grey: nothing.
- **The switch.** Click "English voice" or "My real voice".
- **The conversation**, with their words in large Spanish.
- **Settings**: microphone, headphones, voice, speed, accuracy and sensitivity.

Good to know:

- Closing the browser tab does **not** close the translator. Use **Close translator** in the page or the
  **Traductor - Cerrar** icon. To get the page back, double-click **Traductor - Panel** again.
- The other desktop icons also work while the panel is open, and the page follows them.
- The panel only works on this computer. Other computers and other websites cannot use it.
- If it fails to start, the reason is in `panel.log`.

In the meeting app, the microphone is always **CABLE Output**, as described below.

## Translated meeting window (easiest for web meetings)

1. In the panel, paste the **meeting link** and press **Open translated meeting**.
2. If Edge shows a box offering to "Turn off extensions", choose **Not now**. If it was turned off, the meeting
   page turns red and offers **Fix it and open the meeting**: the window closes and opens again protected (its
   settings start over, but you stay signed in to websites).
3. When the page asks for the microphone, choose **Allow**.

In that window there is nothing to configure: pages only get CABLE Output as microphone and the meeting output as
speaker. Your real microphone is not offered to them, even if they ask for it. If the protection is not active, the
meeting does not open.

- It is separate from your normal Edge, so you sign in to each site once. It keeps its data in `.reunion\perfil`;
  delete the `.reunion` folder to start clean.
- Some sites say the microphone is silent, or ask for your "real microphone", because the English arrives a few
  seconds after you speak. Speak again and wait, or press the site's "Try again" while the English is coming out.
- Until you allow the microphone the first time, a site's own sounds may reach your headphones untranslated.
- A site that speaks with the browser's built-in reading voice also plays directly in your headphones.
- Programs such as the Teams or Zoom apps do not use this window: choose CABLE Output and the meeting output in them.

## Warnings about the wrong microphone or speaker

While the translator runs, the panel checks which apps use each microphone and speaker, and warns you within a few
seconds if:

- **An app uses your real microphone.** It hears your Spanish. If no app listens to CABLE Output, the band also turns
  red and names the app.
- **An app in a call plays in your headphones** instead of the output chosen for the meeting. What they say is not
  translated.

Under "The call" you can always read which app is listening to CABLE Output.

Web pages without a microphone menu use the one chosen in the browser:

- Microphone in Edge: paste `edge://settings/content/microphone` in the address bar and choose CABLE Output.
- Speaker: Windows Settings > System > Sound > Volume mixer, then the browser's output device.

Both affect every site in that browser, so undo them when you finish.

## When you pause in the middle of a sentence

A pause of 0.7 s normally ends a phrase. If what you said sounds unfinished (it ends in "y", "que", "pero", "para",
"de", "el", a comma or "...", or it is only "Si…" / "Cuando…"), the translator waits a little longer and, if you keep
talking, sends both parts as one phrase. Complete phrases go out as before, with no extra delay.

- Settings > **Extra wait when you seem to continue**: 1.5 s by default. For long thinking pauses, try 2.5 s.
  At 0 it never waits.
- A phrase that ends like that on purpose ("Así es.") goes out after that extra wait.

## Your own voice in English

The English the other person hears can have your timbre instead of a stock voice. It runs only on this PC
(OpenVoice V2, MIT license, folder `openvoice\`); nothing about your voice is sent anywhere.

1. Close the translator. In the panel, **Settings > Your own voice in English > Record my voice**.
2. Read the text on screen aloud, calmly, for about a minute. It stops by itself after 45 seconds of your voice.
3. Tick **Use my voice for the English**, and start the translator.

Good to know:

- Only a voice print is kept (`voz_propia\mi_voz.pt`), never the recording. **Delete my voice** removes it.
- It adds about 2 seconds per phrase on this PC: the English starts about 5 to 7 seconds after you stop.
- It copies your timbre, not your accent or the way you speak. It sounds like a version of you speaking English.
- If it fails for a phrase, that phrase uses the normal English voice and the panel tells you.
- Changing the English voice in Settings makes it study the new voice once, about 30 seconds the first time.

## What gets sent for you

Nothing speaks on your behalf: every phrase comes from your microphone. Clicks, breathing, "hmm" and phrases the
speech recognition is not sure about are ignored. Everything that was sent is in the conversation, marked "You", and in
`transcripciones\`.

- If noise still becomes words, raise "Ignore quiet sounds from you" in Settings.
- If short answers such as "Sí" are missed, speak a little louder or say more: "Sí, claro".

## Hearing them in Spanish

The meeting plays on an output you do not use, which the translator mutes. It passes the sound on to your
headphones with a Spanish voice, and the original voice quietly behind it.

1. In the panel, **Settings > Where the meeting plays**: choose an output that is *not* your headphones.
2. In the meeting app, choose **that same output as the speaker**, and **CABLE Output** as the microphone.

During the call, above the conversation:

- **Spanish voice** on or off. When off, you hear their own voice at normal volume and read the Spanish.
- **Original voice behind it**: how loud their real voice is. All the way left, you hear only Spanish.
- **Spanish speed**: how fast the Spanish voice talks. It starts at +20%, and speeds up by itself when it falls behind.

Good to know:

- The Spanish voice starts about 3 seconds after they stop, about 1 second after their text appears. If they talk without a break it speeds up, and if it
  still falls far behind, some phrases stay as text only.
- With "My real voice" on, translation pauses and you hear their own voice.
- While the translator is closed, the meeting sounds on the output you chose for it, not in your headphones.
- If that output stays muted after a crash, double-click **Traductor - Cerrar**.
- To go back to text only, choose "In my headphones, Spanish as text only" and put the meeting app's speaker back
  to your headphones.

## Practice call: test without calling anyone

In the panel, press **Practice call**. A second window opens that works like a meeting site:

1. Press **Join practice call** and allow the microphone when the browser asks.
2. Emma, a simulated person, speaks English in your headphones. Read her in Spanish in the panel.
3. Answer in Spanish. Each phrase that reaches her is recorded: press **Play** to hear exactly what she heard.
4. She continues with the next line when you finish, or you can type what she should say.

Emma follows a script: she says her next line each time she hears you, and does not understand your answers.
She leaves by herself when you open a real meeting from the panel. While she is in the call, the panel shows a
yellow notice with **End the practice call**: if a page and Emma both hear you, both answer. Recordings are never saved to disk.
If the meeting plays in your headphones (text only), the panel also shows the recordings you play as "They".

## Every call, without the panel

1. Put on headphones.
2. Double-click **Traductor ON-OFF** on the desktop. Two windows open (cyan = they say, green = I say)
   and translation starts ON.
3. In the meeting app (Teams, Meet, Zoom, browser), set **Microphone = CABLE Output (VB-Audio Virtual Cable)**
   and leave it there for the whole call.
4. Speak Spanish in short sentences and pause; the English plays a few seconds later.
5. Double-click **Traductor ON-OFF** again at any time to switch:

   | Mode | The call hears | THEY SAY window |
   |---|---|---|
   | Translation ON | only the English voice | translating |
   | Translation OFF | **your real voice, live** | paused |

   The title of the I SAY window always shows the current mode.
6. When the call ends, double-click **Traductor - Cerrar**. Everything closes and the cable goes silent.

Translation OFF is **not mute**: the call hears everything your microphone picks up.
To be silent, use the mute button of the meeting app.

If you switch while a phrase is still being translated, that phrase is not sent.

Other launchers: `ACTIVAR.bat` (open), `DESACTIVAR.bat` (close everything), `LISTAR_DISPOSITIVOS.bat` (device names).

## Settings: `config.json` (desktop icon "Traductor - Configurar")

| Key | Meaning |
|---|---|
| `my_microphone` | Part of your real mic's name. Empty = Windows default mic. |
| `headphones` | Where you listen. Empty = Windows default output. |
| `call_audio_output` | Where the meeting plays. Empty = the same headphones, Spanish as text only. |
| `speak_spanish`, `spanish_voice`, `original_volume` | The Spanish voice: on/off, which one, and volume (0-1) of the original behind it. |
| `english_voice` | `en-US-GuyNeural`, `en-US-AriaNeural`, `en-GB-RyanNeural`... or `offline` (Windows voice, no internet). |
| `voice_speed` | e.g. `+10%` faster, `-10%` slower. |
| `hear_my_english` | `true` to also hear your English voice. If the meeting plays in your headphones, it also appears as THEY SAY. |
| `spanish_model` / `english_model` | `base` / `base.en` (fast) or `small` / `small.en` (more accurate, slower). Run SETUP.bat after changing. |
| `mic_threshold` / `call_threshold` | Raise if background noise triggers phrases; lower if quiet speech is missed. |
| `pause_seconds` | Silence that ends a phrase. |

Transcripts of every session are saved in `transcripciones\`.

## Notes

- Translation uses Google Translate and the natural voices use a Microsoft online service (internet needed).
  Speech recognition (Whisper) runs locally.
- If the online voice is slow, the script retries once and then falls back to the offline Windows voice.
- Never set "CABLE Output" as the Windows default microphone, or "CABLE Input" as the default output:
  the translator would hear itself. The launcher checks this and refuses to start.
