"""
Traductor en vivo: captura audio en ingles y escribe la traduccion al espanol.

Por defecto escucha el audio del sistema (lo que suena en los altavoces/audifonos:
videos, reuniones, etc.). Con --mic escucha el microfono.

Uso:
    .venv\\Scripts\\python.exe traducir_en_vivo.py
    .venv\\Scripts\\python.exe traducir_en_vivo.py --mic
    .venv\\Scripts\\python.exe traducir_en_vivo.py --modelo small.en  (mas preciso, mas lento)
    .venv\\Scripts\\python.exe traducir_en_vivo.py --dispositivos     (lista dispositivos)
    .venv\\Scripts\\python.exe traducir_en_vivo.py --dispositivo 12   (usa un indice concreto)

Ctrl+C para salir. Todo se guarda tambien en transcripciones\\AAAA-MM-DD_HHMMSS.txt
"""

import argparse
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime

import numpy as np
import pyaudiowpatch as pyaudio

import eventos
import modo

SAMPLE_RATE_WHISPER = 16000
BLOQUE_SEG = 0.1  # tamano de cada bloque de audio analizado


def configurar_consola():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    os.system("")  # activa colores ANSI en la consola de Windows


def listar_dispositivos(p):
    print("Dispositivos de entrada (incluye loopback = audio del sistema):\n")
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d["maxInputChannels"] > 0:
            api = p.get_host_api_info_by_index(d["hostApi"])["name"]
            loop = " <- audio del sistema" if d.get("isLoopbackDevice") else ""
            print(f"  {i:3d}  {d['name']}{loop}  ({api}, {int(d['defaultSampleRate'])} Hz)")


def elegir_dispositivo(p, usar_mic, indice):
    if indice is not None:
        return p.get_device_info_by_index(indice)
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    if usar_mic:
        return p.get_device_info_by_index(wasapi["defaultInputDevice"])
    altavoz = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if altavoz.get("isLoopbackDevice"):
        return altavoz
    for loop in p.get_loopback_device_info_generator():
        if altavoz["name"] in loop["name"]:
            return loop
    raise RuntimeError(
        "No se encontro el dispositivo loopback de los altavoces. "
        "Usa --dispositivos y luego --dispositivo N."
    )


def a_16k_mono(datos, canales, tasa):
    audio = np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0
    if canales > 1:
        audio = audio.reshape(-1, canales).mean(axis=1)
    if tasa != SAMPLE_RATE_WHISPER and len(audio):
        n = int(len(audio) * SAMPLE_RATE_WHISPER / tasa)
        audio = np.interp(
            np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio
        ).astype(np.float32)
    return audio


class Segmentador:
    """Junta bloques de audio y corta una frase cuando hay silencio o llega al maximo."""

    MIN_BLOQUES_VOZ = 2  # un solo bloque (0.1 s) sobre el umbral es un golpe o un clic, no una palabra

    def __init__(self, umbral, silencio_seg, max_seg, salida):
        self.umbral = umbral
        self.silencio_bloques = int(silencio_seg / BLOQUE_SEG)
        self.max_muestras = int(max_seg * SAMPLE_RATE_WHISPER)
        self.salida = salida
        self.buffer = []
        self.muestras = 0
        self.hay_voz = False
        self.bloques_voz = 0
        self.silencio = 0

    def agregar(self, bloque):
        rms = float(np.sqrt(np.mean(bloque ** 2))) if len(bloque) else 0.0
        if rms >= self.umbral:
            self.hay_voz = True
            self.bloques_voz += 1
            self.silencio = 0
        else:
            self.silencio += 1
        if self.hay_voz:
            self.buffer.append(bloque)
            self.muestras += len(bloque)
            if self.silencio >= self.silencio_bloques or self.muestras >= self.max_muestras:
                self.cortar()

    def cortar(self):
        if self.bloques_voz >= self.MIN_BLOQUES_VOZ and self.muestras > SAMPLE_RATE_WHISPER * 0.4:
            self.salida.put(np.concatenate(self.buffer))
        self.descartar()

    def descartar(self):
        self.bloques_voz = 0
        self.buffer, self.muestras, self.hay_voz, self.silencio = [], 0, False, 0


# Lo que Whisper "oye" en respiraciones, teclas o ruido. Si la frase es solo esto, no se usa.
_RELLENO = re.compile(r"(?:\W|_|\b(?:h*m+|m+h+m*|u+h+|u+m+|e+h+|a+h+|o+h+|e+m+)\b)+|\W*(?:y|and|you)\W*", re.IGNORECASE)
_INVENTADO = re.compile(r"amara\.org|subt[ií]tulos (?:realizados|por)|gracias por ver|thanks for watching|suscr[ií]bete",
                        re.IGNORECASE)

# Respuestas de una palabra: Whisper siempre les da poca confianza, aunque se digan claro.
_CORTAS = {"si", "sí", "no", "ok", "okay", "claro", "hola", "gracias", "bueno", "vale", "bien",
           "yes", "yeah", "sure", "hello", "thanks", "right"}


def _confiable(segmento):
    if segmento.text.strip(" .,!?¡¿").lower() in _CORTAS:
        return segmento.no_speech_prob < 0.85 and segmento.avg_logprob > -1.6
    return segmento.avg_logprob > -1.1 and not (segmento.no_speech_prob > 0.6 and segmento.avg_logprob < -0.6)


def texto_util(segmentos):
    """El texto reconocido, sin lo que Whisper inventa a partir de ruido. Vacio si no queda nada."""
    texto = " ".join(s.text.strip() for s in segmentos if _confiable(s)).strip()
    if _RELLENO.fullmatch(texto) or _INVENTADO.search(texto):
        return ""
    return texto


class TraductorGoogle:
    """Traduce con el endpoint publico de Google Translate (requiere internet)."""

    URL = "https://translate.googleapis.com/translate_a/single"

    def __init__(self, origen="en", destino="es"):
        import requests
        self.sesion = requests.Session()
        self.params = {"client": "gtx", "sl": origen, "tl": destino, "dt": "t"}

    def translate(self, texto, intentos=3):
        """Reintenta con una conexion nueva: tras mucho rato sin uso, Google cierra la conexion guardada
        y el primer pedido falla ("Remote end closed connection")."""
        import requests
        for intento in range(intentos):
            try:
                r = self.sesion.get(self.URL, params={**self.params, "q": texto}, timeout=8)
                if r.status_code in (429, 500, 502, 503, 504) and intento < intentos - 1:
                    raise requests.ConnectionError(f"HTTP {r.status_code}")
                r.raise_for_status()
                return "".join(parte[0] for parte in r.json()[0] if parte and parte[0])
            except (requests.ConnectionError, requests.Timeout):
                if intento == intentos - 1:
                    raise
                self.sesion.close()  # descarta las conexiones guardadas, la proxima es nueva
                time.sleep(0.3 * (intento + 1))


class VozEspanola:
    """Dice en espanol, en los audifonos, lo que dijo la otra persona. Va en su propio hilo
    para que el texto no espere a la voz."""

    MAX_ATRASO = 12.0  # segundos por decir; a partir de ahi la frase queda solo en texto

    def __init__(self, player, voz, velocidad=20):
        self.player = player
        self.voz = voz
        self.velocidad = velocidad  # por ciento sobre lo normal; se cambia en vivo desde el panel
        self.activa = True
        self.generacion = 0
        self.cola = queue.Queue()
        threading.Thread(target=self._hilo, daemon=True).start()

    def decir(self, numero, texto):
        if self.activa:
            self.cola.put((self.generacion, numero, texto))

    def activar(self, activa):
        if activa != self.activa:
            self.activa = activa
            if not activa:
                self.generacion += 1
                self.player.flush()

    def _hilo(self):
        from voz import SILENT, speak_streaming, synthesize_offline
        while True:
            generacion, numero, texto = self.cola.get()
            if generacion != self.generacion:
                continue
            atraso = self.player.seconds_left()
            if atraso > self.MAX_ATRASO or self.cola.qsize() > 4:
                eventos.emit("phrase_state", id=numero, state="skipped")
                continue
            # si se va quedando atras, habla todavia mas rapido para alcanzar
            extra = 20 if atraso > 3 or self.cola.qsize() else 0
            velocidad = f"{min(100, max(-50, self.velocidad + extra)):+d}%"
            try:
                if self.voz == "offline":
                    raise RuntimeError("offline")
                # suena mientras llega: empieza en cuanto hay el primer trozo
                if speak_streaming(texto, self.voz, velocidad, self.player):
                    continue
            except Exception as e:
                if str(e) != "offline":
                    print(f"(voz en linea no respondio: {str(e)[:60] or 'tiempo agotado'})", flush=True)
            try:
                audio = synthesize_offline(texto, self.player.rate, "es")
            except Exception as e:
                print(f"Error de voz: {e}", flush=True)
                eventos.emit("error", text=f"A phrase could not be spoken in Spanish: {e}")
                continue
            sonido = np.flatnonzero(np.abs(audio) > SILENT)
            if len(sonido) and generacion == self.generacion:
                self.player.play(audio[sonido[0]:sonido[-1] + 1])


def hilo_transcriptor(frases, modelo, traductor, archivo, parar, voz_es=None):
    numero = 0
    while not parar.is_set():
        try:
            audio = frases.get(timeout=0.5)
        except queue.Empty:
            continue
        try:
            segmentos, _ = modelo.transcribe(
                audio, language="en", beam_size=1, vad_filter=True,
                condition_on_previous_text=False,
            )
            ingles = texto_util(segmentos)
            if not ingles:
                continue
            traducida = True
            try:
                espanol = traductor.translate(ingles)
            except Exception as e:
                espanol = f"(error al traducir: {e})"
                traducida = False
            hora = datetime.now().strftime("%H:%M:%S")
            print(f"\033[90m[{hora}] EN: {ingles}\033[0m")
            print(f"\033[96m[{hora}] ES: {espanol}\033[0m\n", flush=True)
            numero += 1
            eventos.emit("phrase", id=numero, time=hora, en=ingles,
                         es=espanol if traducida else "", state="sent" if traducida else "untranslated")
            if voz_es and traducida:
                voz_es.decir(numero, espanol)
            with open(archivo, "a", encoding="utf-8") as f:
                f.write(f"[{hora}] EN: {ingles}\n[{hora}] ES: {espanol}\n\n")
        except Exception as e:
            print(f"Error transcribiendo: {e}", flush=True)
            eventos.emit("error", text=f"Could not transcribe something they said: {e}")


def main():
    ap = argparse.ArgumentParser(description="Traduccion en vivo ingles -> espanol")
    ap.add_argument("--mic", action="store_true", help="escuchar el microfono en vez del audio del sistema")
    ap.add_argument("--dispositivo", type=int, help="indice de dispositivo (ver --dispositivos)")
    ap.add_argument("--dispositivos", action="store_true", help="listar dispositivos y salir")
    ap.add_argument("--modelo", default="base.en",
                    help="modelo Whisper: tiny.en, base.en (defecto, rapido), small.en (mas preciso), medium.en")
    ap.add_argument("--umbral", type=float, default=0.008, help="volumen minimo para considerar voz")
    ap.add_argument("--silencio", type=float, default=0.7, help="segundos de silencio que cierran una frase")
    ap.add_argument("--max", type=float, default=8.0, help="duracion maxima de una frase en segundos")
    ap.add_argument("--seguir-modo", action="store_true",
                    help="pausar cuando iniciar.py apaga la traduccion")
    ap.add_argument("--auriculares", type=int,
                    help="indice de la salida donde oir el original y la voz en espanol; "
                         "debe ser distinta de la salida que se escucha")
    ap.add_argument("--voz-es", default="es-MX-DaliaNeural", help="voz en espanol, u offline")
    ap.add_argument("--eventos", action="store_true", help="imprimir tambien eventos para el panel web")
    args = ap.parse_args()
    eventos.enabled = args.eventos

    configurar_consola()
    p = pyaudio.PyAudio()

    if args.dispositivos:
        listar_dispositivos(p)
        p.terminate()
        return

    dispositivo = elegir_dispositivo(p, args.mic, args.dispositivo)
    canales = int(dispositivo["maxInputChannels"])
    tasa = int(dispositivo["defaultSampleRate"])
    captura_seg = BLOQUE_SEG if args.auriculares is None else 0.02  # corto: el original pasa en vivo
    bloques_por_segmento = round(BLOQUE_SEG / captura_seg)
    tam_bloque = int(tasa * captura_seg)

    print(f"Cargando modelo Whisper '{args.modelo}' (la primera vez se descarga)...", flush=True)
    from faster_whisper import WhisperModel

    modelo = WhisperModel(args.modelo, device="cpu", compute_type="int8")
    traductor = TraductorGoogle("en", "es")

    carpeta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "transcripciones")
    os.makedirs(carpeta, exist_ok=True)
    archivo = os.path.join(carpeta, datetime.now().strftime("%Y-%m-%d_%H%M%S") + ".txt")

    bloques = queue.Queue()
    frases = queue.Queue()
    parar = threading.Event()

    def callback(datos, frames, info, status):
        bloques.put(datos)
        return (None, pyaudio.paContinue)

    original = voz_es = convertidor = None
    if args.auriculares is not None:
        from voz import LiveConverter, Player
        auriculares = p.get_device_info_by_index(args.auriculares)
        original = Player(p, auriculares)
        voz_es = VozEspanola(Player(p, auriculares), args.voz_es)
        convertidor = LiveConverter(canales, tasa, original.rate)

    stream = p.open(
        format=pyaudio.paInt16, channels=canales, rate=tasa, input=True,
        input_device_index=dispositivo["index"], frames_per_buffer=tam_bloque,
        stream_callback=callback,
    )

    t = threading.Thread(target=hilo_transcriptor,
                         args=(frases, modelo, traductor, archivo, parar, voz_es), daemon=True)
    t.start()

    seg = Segmentador(args.umbral, args.silencio, args.max, frases)
    print(f"Escuchando: {dispositivo['name']}")
    print(f"Guardando en: {archivo}")
    print("Ctrl+C para salir.\n", flush=True)

    stream.start_stream()
    eventos.emit("ready")
    pausado = False
    proxima_revision = 0.0
    proximo_nivel = 0.0
    pico = 0.0
    pendientes = []
    escucha = {"voice": True, "original": 0.25, "speed": 20}
    try:
        while True:
            if args.seguir_modo and time.monotonic() >= proxima_revision:
                proxima_revision = time.monotonic() + 0.1
                pedido = modo.read_request()
                if pedido and (pedido[0] == modo.DIRECT) != pausado:
                    pausado = not pausado
                    seg.cortar()  # lo ya escuchado se traduce igual
                    print("\033[93m>>> TRADUCCION EN PAUSA\033[0m\n" if pausado
                          else "\033[92m>>> TRADUCCION ACTIVA\033[0m\n", flush=True)
                if voz_es:
                    escucha = modo.read_listen() or escucha
                    hablar = escucha["voice"] and not pausado
                    voz_es.velocidad = escucha["speed"]
                    voz_es.activar(hablar)
                    # sin voz en espanol, el original es lo unico que se oye: volumen normal
                    original.volume = escucha["original"] if hablar else 1.0
            if args.eventos and time.monotonic() >= proximo_nivel:
                proximo_nivel = time.monotonic() + 0.1
                eventos.emit("level", they=round(pico, 4))
                pico = 0.0
            try:
                datos = bloques.get(timeout=0.3)
            except queue.Empty:
                # El loopback no entrega datos cuando no suena nada: tratarlo como silencio.
                seg.agregar(np.zeros(int(SAMPLE_RATE_WHISPER * BLOQUE_SEG), dtype=np.float32))
                continue
            if original:
                original.relay(convertidor.convert(datos))
                pendientes.append(datos)
                if len(pendientes) < bloques_por_segmento:
                    continue
                datos = b"".join(pendientes)
                pendientes.clear()
            bloque = a_16k_mono(datos, canales, tasa)
            if len(bloque):
                pico = max(pico, float(np.sqrt(np.mean(bloque ** 2))))
            if not pausado:
                seg.agregar(bloque)
    except KeyboardInterrupt:
        print("\nDeteniendo...")
    finally:
        seg.cortar()
        stream.stop_stream()
        stream.close()
        p.terminate()
        time.sleep(0.2)
        while not frases.empty() and t.is_alive():
            time.sleep(0.5)
        parar.set()


if __name__ == "__main__":
    main()
