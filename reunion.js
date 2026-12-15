/*
 * Runs inside every page of the translated meeting window, before the page's own code.
 * reunion.py puts the device names in SETTINGS and loads this file as an Edge extension.
 *
 * What a page gets here:
 *   microphone  always CABLE Output, whatever it asks for. If that is missing, an error, never your real mic.
 *   speaker     always the output the translator listens to.
 */
(() => {
  "use strict";
  const SETTINGS = /*SETTINGS*/{};

  // Only our own start page may know that the protection is on.
  if (location.origin === SETTINGS.panel) window.translatedMeeting = SETTINGS.version;
  if (!navigator.mediaDevices) return; // not a secure page: browsers give it no microphone anyway

  const devices = MediaDevices.prototype;
  const realGet = devices.getUserMedia, realList = devices.enumerateDevices;
  const special = id => id === "default" || id === "communications";
  const isCable = d => d.kind === "audioinput" && !special(d.deviceId) && d.label.startsWith(SETTINGS.microphone);
  const isSpeaker = d => d.kind === "audiooutput" && !special(d.deviceId) && d.label.startsWith(SETTINGS.speaker);

  /* ---- speaker */
  const media = HTMLMediaElement.prototype;
  const realSink = media.setSinkId, realPlay = media.play;
  const realContextSink = AudioContext.prototype.setSinkId;
  const players = new Set(); // WeakRefs to everything that can make sound
  let speaker = "";

  const known = new WeakSet();
  function route(player) {
    if (!speaker || player.sinkId === speaker) return Promise.resolve();
    const set = player instanceof AudioContext ? realContextSink : realSink;
    return set.call(player, speaker).catch(() => {});
  }
  function watch(player) {
    if (!known.has(player)) { known.add(player); players.add(new WeakRef(player)); }
    return route(player);
  }
  async function refresh() { // device names become visible once the page may use the microphone
    const found = (await realList.call(navigator.mediaDevices)).find(isSpeaker);
    if (!found) return;
    speaker = found.deviceId;
    for (const ref of players) { const player = ref.deref(); if (player) route(player); else players.delete(ref); }
  }

  media.play = function () { watch(this); return realPlay.call(this); };
  media.setSinkId = function () { return watch(this); };
  for (const name of ["src", "srcObject"]) {
    const real = Object.getOwnPropertyDescriptor(media, name);
    Object.defineProperty(media, name, { ...real, set(value) { watch(this); real.set.call(this, value); } });
  }
  document.addEventListener("play", event => { if (event.target instanceof HTMLMediaElement) watch(event.target); }, true);

  AudioContext.prototype.setSinkId = function () { return watch(this); };
  const RealContext = AudioContext;
  const Context = new Proxy(RealContext, {
    construct(target, [options], newTarget) {
      const { sinkId, ...rest } = options || {};
      const context = Reflect.construct(target, [rest], newTarget === Context ? target : newTarget);
      watch(context);
      return context;
    },
  });
  window.AudioContext = Context;
  if ("webkitAudioContext" in window) window.webkitAudioContext = Context;

  /* ---- microphone */
  async function cableId() {
    let cable = (await realList.call(navigator.mediaDevices)).find(isCable);
    if (!cable) {
      // Names are hidden until the person allows the microphone. Ask, close it at once, and look again.
      // The page never receives this stream.
      (await realGet.call(navigator.mediaDevices, { audio: true })).getTracks().forEach(t => t.stop());
      cable = (await realList.call(navigator.mediaDevices)).find(isCable);
    }
    if (!cable) throw new DOMException(`${SETTINGS.microphone} was not found`, "NotFoundError");
    return cable.deviceId;
  }

  async function translatedStream(constraints) {
    const id = await cableId();
    const asked = typeof constraints.audio === "object" ? constraints.audio : {};
    const { deviceId, groupId, advanced, ...audio } = asked;
    const stream = await realGet.call(navigator.mediaDevices, { ...constraints, audio: { ...audio, deviceId: { exact: id } } });
    if (stream.getAudioTracks().some(t => t.getSettings().deviceId !== id)) {
      stream.getTracks().forEach(t => t.stop());
      throw new DOMException("The browser opened another microphone", "NotReadableError");
    }
    await refresh();
    return stream;
  }

  devices.getUserMedia = function (constraints) {
    return constraints && constraints.audio ? translatedStream(constraints) : realGet.call(this, constraints);
  };
  for (const name of ["getUserMedia", "webkitGetUserMedia"]) {
    if (name in Navigator.prototype)
      Navigator.prototype[name] = function (constraints, done, failed) { this.mediaDevices.getUserMedia(constraints).then(done, failed); };
  }

  // The page's own device menus only show the two right devices.
  devices.enumerateDevices = async function () {
    const list = await realList.call(this), named = list.some(d => d.label);
    return list.filter((d, i) => d.kind === "audioinput" ? (named ? isCable(d) : list.findIndex(x => x.kind === d.kind) === i)
      : d.kind === "audiooutput" ? (named ? isSpeaker(d) : list.findIndex(x => x.kind === d.kind) === i) : true);
  };

  /* ---- the browser's own speech recognition opens a microphone by itself, so hand it the cable */
  for (const name of ["SpeechRecognition", "webkitSpeechRecognition"]) {
    if (!window[name]) continue;
    const recognition = window[name].prototype, realStart = recognition.start;
    if (realStart.translated) continue;
    recognition.start = function () {
      translatedStream({ audio: true })
        .then(stream => {
          const track = stream.getAudioTracks()[0];
          this.addEventListener("end", () => track.stop(), { once: true });
          realStart.call(this, track);
        })
        .catch(() => { this.dispatchEvent(new Event("error")); this.dispatchEvent(new Event("end")); });
    };
    recognition.start.translated = true;
  }

  navigator.mediaDevices.addEventListener("devicechange", () => refresh().catch(() => {}));
  refresh().catch(() => {});
})();
