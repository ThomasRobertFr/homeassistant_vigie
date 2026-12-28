// ---- Live video (zones.<key>.camera.live: image or hd; vigie_alarm/state's `live` names the entity, null: Vigie's
// images only). A camera's live view plays that entity's stream, opened by the page itself through Home Assistant's
// camera API on the borrowed websocket: WebRTC (camera/webrtc/offer, a plain RTCPeerConnection), else HLS
// (camera/stream: the browser's own player, else hls.js). Vigie's images go on underneath (live.js): the video covers
// them from its first frame only, and while it is down (connecting, failed, waiting to retry) the card shows them, a
// pill saying why. A WebRTC failure tries HLS at once; any other retries after LV_RETRY s, doubling up to LV_RETRY_MAX.
// A stream is open only while the page is visible, the camera not private, and its card on its live view and on screen
// (LV_OFF_GRACE ms after it scrolled away) or opened live in the viewer, where its video is moved (lvHost): one session
// per camera. It is closed at once otherwise (lvSync, after each redraw), and when the page goes away. A video whose
// frames stop for LV_FROZEN ms while it is still connected is down too: never a frozen picture tagged live. The HD
// button doesn't change a streamed camera's video (only the images under it).
// Sound: off until its button is tapped (lvEar), for one camera at a time, a film's sound included (playback.js heard). The
// camera heard keeps its stream when its card scrolls away, and its sound through a reconnection. It ends with its live
// view (the past, private, the page hidden), or once the viewer shows that camera's past or another camera.
const LV = {};      // room -> {entity, video, via ("WebRTC", "HLS"), pc, unsub, hls, up, silent: it has no sound, hosted, started, timers}: the streams open
                    // (its card shows only the glowing live dot: no age, no label)
const lvFail = {};  // room -> {n, until, why, hls}: its last failure (kept across closes), until a first frame
const lvScreen = {};  // room -> {on, off: ms it left the screen}
const LV_RETRY = 10, LV_RETRY_MAX = 300, LV_START = 15000, LV_OFF_GRACE = 5000, LV_DISCONNECT = 5000, LV_FROZEN = 10000;
const lvUp = (room) => !!LV[room]?.up;
let lvEar = null;  // the camera heard live (null: none)
function lvWanted(c) {
  if (!c?.live || document.hidden || isPrivate(c)) return false;
  if ($("zoom").open && Z.live && Z.room === c.room) return true;  // opened live in the viewer
  const v = view[c.room], s = lvScreen[c.room];
  return !v?.t && !v?.cap && (c.room === lvEar || (!!s && (s.on || Date.now() - s.off < LV_OFF_GRACE)));
}
function lvSync() {  // after each redraw, visibility change, card entering or leaving the screen
  const cams = S?.cameras || [];
  lvEarCheck();
  for (const room of Object.keys(LV)) {
    const c = cams.find((x) => x.room === room);
    if (!lvWanted(c) || c.live !== LV[room].entity) lvClose(room);
  }
  for (const c of cams) if (!LV[c.room] && lvWanted(c)) lvOpen(c.room, c.live);
  lvAttach();
  lvObserve();
}
// The cards on screen: one observer, told again of a card's view whenever a redraw replaced it.
const lvSeen = {};  // room -> the .view element observed
const lvIO = new IntersectionObserver((entries) => {
  for (const e of entries) {
    const room = e.target.closest(".cam")?.dataset.room;
    if (!room || lvSeen[room] !== e.target) continue;
    const s = lvScreen[room] || (lvScreen[room] = { on: false, off: 0 });
    if (s.on && !e.isIntersecting) { s.off = Date.now(); setTimeout(lvSync, LV_OFF_GRACE + 100); }  // closed then, even with no redraw
    s.on = e.isIntersecting;
  }
  lvSync();
});
function lvObserve() {
  for (const c of S?.cameras || []) {
    const el = c.live ? document.querySelector(`.cam[data-room="${c.room}"] .view`) : null;
    if (lvSeen[c.room] === el) continue;
    if (lvSeen[c.room]) lvIO.unobserve(lvSeen[c.room]);
    if (el) { lvSeen[c.room] = el; lvIO.observe(el); } else delete lvSeen[c.room];
  }
}
function lvAttach() {  // each video in its card over the images (same task: it doesn't pause), or in the viewer
  for (const [room, L] of Object.entries(LV)) {
    L.video.classList.toggle("on", L.up);
    if (L.hosted && !($("zoom").open && Z.live && Z.room === room)) L.hosted = false;
    if (L.hosted) continue;
    const box = document.querySelector(`.cam[data-room="${room}"] .view`);
    const under = box?.querySelector(":scope > img, :scope > .noimg");
    if (box && (L.video.parentNode !== box || L.video.previousElementSibling !== under)) {
      if (under) under.after(L.video); else box.prepend(L.video);
    }
  }
}
function lvHost(room) {  // the camera's live video in the viewer (null: every one back in its card); it zooms there (pinchzoom.js)
  for (const [r, L] of Object.entries(LV)) if (L.hosted && r !== room) { L.hosted = false; L.video.style.transform = ""; pzVidReset(); }
  lvEarCheck();
  const L = room && LV[room];
  if (L && (!L.hosted || L.video.parentNode !== $("zoom-vid").parentNode)) {
    L.hosted = true; L.video.style.transform = "";
    $("zoom-vid").after(L.video); pzVidReset(L.video);
  }
  lvAttach();
}
function lvMute() { for (const [room, L] of Object.entries(LV)) if (L.video.muted !== (room !== lvEar)) L.video.muted = room !== lvEar; }
function lvEarCheck() {  // the camera heard isn't watched live any more: its sound ends, and doesn't come back by itself
  const elsewhere = $("zoom").open && Z.room && !(Z.live && Z.room === lvEar);
  if (lvEar && (elsewhere || !lvWanted(camOf(lvEar)))) { lvEar = null; scheduleCams(); }
  lvMute();
}
function lvHear(room) {  // this camera's live sound, it alone (null: none)
  if (lvEar === room) return;
  lvEar = room; lvMute();
  scheduleCams();  // the buttons; a stream kept only for its sound is closed
}
function lvSoundLook(room) {  // its sound button, as playback.js soundLook
  if (!lvUp(room)) return null;
  if (LV[room].silent) return ["volume-off", $t("No sound in this live video"), "none"];
  return lvEar === room ? ["volume-high", $t("Mute"), ""] : ["volume-off", $t("Hear this camera"), ""];
}
function lvSoundToggle(room) { if (lvUp(room) && !LV[room].silent) lvHear(lvEar === room ? null : room); }
function lvPlay(room, L) {
  L.video.play().catch((e) => {
    if (e?.name !== "NotAllowedError" || L.video.muted || LV[room] !== L) return;
    lvHear(null); L.video.play().catch(() => {});  // the browser refuses the sound of a stream opened again: muted, until the next tap
  });
}
function lvPill(room) {  // its stream is down: why, the images shown instead
  const f = lvFail[room];
  if (!f || lvUp(room) || !camOf(room)?.live) return "";
  const left = Math.max(0, Math.ceil((f.until - Date.now()) / 1000));
  const tip = $t`Live video unavailable: ${f.why}. Vigie's images are shown instead${left ? $t`; trying again in ${dur(left)}` : ""}.`;
  return `<span class="evpill" data-tipid="lv-${esc(room)}" data-tip="${esc(tip)}">${ic("alert-outline")} ${$t("no live video")}</span>`;
}

async function lvOpen(room, entity) {
  const f = lvFail[room];
  if (f && Date.now() < f.until) return;  // waiting to retry: the next redraw tries again
  const video = document.createElement("video");
  video.className = "lvid"; video.muted = room !== lvEar; video.autoplay = true; video.playsInline = true;
  const L = LV[room] = { entity, video, pc: null, unsub: null, hls: null, up: false, silent: false, hosted: false, started: Date.now(), timers: [] };
  const mine = () => LV[room] === L;
  video.addEventListener("playing", () => {
    if (!mine() || L.up) return;
    L.up = true; delete lvFail[room];
    if (L.pc) L.silent = !video.srcObject?.getAudioTracks().length;
    let frames = -1, since = Date.now();
    L.timers.push(setInterval(() => {  // its frames still coming?
      const n = video.getVideoPlaybackQuality?.().totalVideoFrames ?? -1;
      if (n !== frames || n < 0) { frames = n; since = Date.now(); }
      else if (mine() && Date.now() - since > LV_FROZEN) lvDown(room, L, $t("the picture froze"));
    }, 2000));
    scheduleCams();  // its card: the video over the images, its tag
  });
  // HA's HLS ends when its stream stops: opened again at once, unless it played only a moment (a failure then)
  video.addEventListener("ended", () => { if (mine()) lvDown(room, L, $t("the video ended"), Date.now() - L.started > 20000); });
  video.addEventListener("error", () => { if (mine() && !L.pc) lvDown(room, L, $t("the video can't be played")); });
  L.timers.push(setTimeout(() => { if (mine() && !L.up) lvDown(room, L, $t("no picture received")); }, LV_START));
  try {
    const cap = await ws({ type: "camera/capabilities", entity_id: entity });
    if (!mine()) return;
    const types = cap?.frontend_stream_types || [];
    L.hlsOk = types.includes("hls");
    if (types.includes("web_rtc") && window.RTCPeerConnection && !lvFail[room]?.hls) await lvWebrtc(room, L);
    else if (L.hlsOk) await lvHls(room, L);
    else throw new Error($t("this camera has no live video in Home Assistant"));
  } catch (e) { lvDown(room, L, errText(e)); }
}
async function lvWebrtc(room, L) {
  const mine = () => LV[room] === L;
  const cfg = await ws({ type: "camera/webrtc/get_client_config", entity_id: L.entity }).catch(() => null);
  if (!mine()) return;
  const pc = L.pc = new RTCPeerConnection(cfg?.configuration || {});
  L.via = "WebRTC";
  if (cfg?.dataChannel) pc.createDataChannel(cfg.dataChannel);
  pc.addTransceiver("video", { direction: "recvonly" });
  pc.addTransceiver("audio", { direction: "recvonly" });
  const stream = new MediaStream();
  pc.ontrack = (e) => {
    stream.addTrack(e.track);
    if (L.video.srcObject !== stream) L.video.srcObject = stream;
    lvPlay(room, L);
  };
  let sid = null;
  const pending = [];  // our candidates found before HA named the session
  const send = (c) => ws({ type: "camera/webrtc/candidate", entity_id: L.entity, session_id: sid, candidate: c }).catch(() => {});
  pc.onicecandidate = (e) => {
    if (!e.candidate || cfg?.getCandidatesUpfront) return;
    const c = e.candidate.toJSON();
    if (sid) send(c); else pending.push(c);
  };
  pc.onconnectionstatechange = () => {
    if (!mine()) return;
    const st = pc.connectionState;
    if (st === "failed" || st === "closed") lvDown(room, L, $t("the connection failed"));
    else if (st === "disconnected")  // often back by itself
      L.timers.push(setTimeout(() => { if (mine() && pc.connectionState === "disconnected") lvDown(room, L, $t("the connection was lost")); }, LV_DISCONNECT));
  };
  await pc.setLocalDescription(await pc.createOffer());
  if (cfg?.getCandidatesUpfront && pc.iceGatheringState !== "complete")  // the camera wants them all in the offer
    await new Promise((ok) => {
      const t = setTimeout(ok, 3000);
      pc.addEventListener("icegatheringstatechange", () => { if (pc.iceGatheringState === "complete") { clearTimeout(t); ok(); } });
    });
  if (!mine()) return;
  const unsub = await (await hassConn()).subscribeMessage((m) => {
    if (!mine()) return;
    if (m.type === "session") { sid = m.session_id; pending.splice(0).forEach(send); }
    else if (m.type === "answer") pc.setRemoteDescription({ type: m.type, sdp: m.answer }).catch((e) => lvDown(room, L, e?.message || $t("bad answer")));
    else if (m.type === "candidate") pc.addIceCandidate(m.candidate).catch(() => {});
    else if (m.type === "error") lvDown(room, L, m.message || m.code || $t("refused"));
  }, { type: "camera/webrtc/offer", entity_id: L.entity, offer: pc.localDescription.sdp });
  if (mine()) L.unsub = unsub;
  else Promise.resolve().then(unsub).catch(() => {});  // closed meanwhile: HA closes its session
}
async function lvHls(room, L) {
  const mine = () => LV[room] === L;
  const r = await ws({ type: "camera/stream", entity_id: L.entity, format: "hls" });
  if (!mine()) return;
  if (!r?.url) throw new Error($t("no stream address from Home Assistant"));
  const v = L.video;
  L.via = "HLS";
  if (v.canPlayType("application/vnd.apple.mpegurl")) { v.src = r.url; lvPlay(room, L); return; }  // Safari, iOS
  const Hls = await loadHls();
  if (!mine()) return;
  if (!Hls.isSupported()) throw new Error($t("this browser can't play it"));
  L.hls = new Hls({ liveSyncDurationCount: 2, backBufferLength: 10 });  // the URL carries HA's own token
  L.hls.on(Hls.Events.ERROR, (_e, d) => { if (d.fatal && mine()) lvDown(room, L, $t`video error (${d.details})`); });
  L.hls.on(Hls.Events.BUFFER_CODECS, (_e, d) => { L.silent = hlsSilent(d); });
  L.hls.loadSource(r.url);
  L.hls.attachMedia(v);
  lvPlay(room, L);
}
function lvDown(room, L, why, again = false) {  // its stream failed: the images, a retry later (`again`: at once)
  if (LV[room] !== L) return;
  const rtc = !!L.pc;
  lvClose(room);
  const f = lvFail[room] || (lvFail[room] = { n: 0, until: 0, why: "", hls: false });
  f.why = why;
  if (rtc && L.hlsOk && !f.hls) f.hls = true;  // WebRTC didn't work: HLS at once
  else if (!again) { f.n++; f.until = Date.now() + Math.min(LV_RETRY_MAX, LV_RETRY * 2 ** (f.n - 1)) * 1000; }
  scheduleCams();  // the images back, the pill; the next redraw opens it again when it may
}
function lvClose(room) {
  const L = LV[room];
  if (!L) return;
  delete LV[room];
  L.timers.forEach((t) => { clearTimeout(t); clearInterval(t); });
  if (typeof L.unsub === "function") Promise.resolve().then(L.unsub).catch(() => {});
  try { L.pc?.close(); } catch (_) {}
  try { L.hls?.destroy(); } catch (_) {}
  const v = L.video;
  v.pause(); v.srcObject = null; v.removeAttribute("src"); v.remove();
  if (L.hosted) pzVidReset();  // the viewer's zoom back on its own video
  if (L.hosted && $("zoom").open && Z.live && Z.room === room) scheduleCams();  // the viewer back on its images
}
document.addEventListener("visibilitychange", () => lvSync());
addEventListener("pagehide", () => { for (const room of Object.keys(LV)) lvClose(room); });
