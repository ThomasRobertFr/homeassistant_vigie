// ---- The capture on the cards: its images browsed from a moment (a click on a timeline, ◀ ▶), the cursors
// (synced or not) and playing (▶: Frigate's footage or the capture's images).
// The capture: an image of each camera every capture.every s, all the time; after retention.full one HD frame per
// thin_every, after thin_until only what events point to. One band per stretch of images on the camera's timeline; a click
// browses its images from that moment (◀ ▶), fetched as a window around it and again past either end.
const capImgs = {};  // key (the room for its card, "z:" + room for the viewer) -> {L: [{t, path, hd}], since, until}
function loadCapImages(room, at, key = room) {
  return ws({ type: "vigie_alarm/capture_images", room, at })
    .then((r) => {
      let L = r.images || [];
      if (HD_ONLY && L.some((x) => x.hd)) L = L.filter((x) => x.hd);  // a camera without HD frames keeps its images
      return (capImgs[key] = { L, since: r.since, until: r.until });
    })
    .catch(() => (capImgs[key] = capImgs[key] || { L: [], since: at, until: at }));
}
function capWin(key, at) {  // the window if it holds `at`
  const W = capImgs[key];
  return W && at >= W.since && at <= W.until ? W : null;
}
async function capStep(key, room, cur, d) {
  // The capture image d steps (+1 newer, -1 older) from cur ({at, i}) in window `key`, fetching the next window past
  // an end: {at, i} of the image, or null (none further).
  const W = capWin(key, cur.at);
  if (!W || !W.L.length) return null;
  const i = cur.i + d;
  if (i >= 0 && i < W.L.length) return { at: W.L[i].t, i };
  const edge = d < 0 ? W.L[0].t : W.L[W.L.length - 1].t;
  const W2 = await loadCapImages(room, d < 0 ? edge - 0.001 : edge + 0.001, key);
  const j = d < 0 ? W2.L.findLastIndex((x) => x.t < edge) : W2.L.findIndex((x) => x.t > edge);
  return j >= 0 ? { at: W2.L[j].t, i: j } : null;
}
function capNearest(L, at) {
  let best = 0;
  L.forEach((x, i) => { if (Math.abs(x.t - at) < Math.abs(L[best].t - at)) best = i; });
  return best;
}

// ---- Cursors: synced (the header's align button, remembered), a moment picked on one card's timeline (a click,
// a motion key point, an event, ◀ ▶, back to live) is shown on every camera the capture or Frigate records; else on
// that card. lastRoom: the card last acted on (Space plays it).
let SYNC = false, lastRoom = null;
try { SYNC = localStorage.getItem("vigie_sync") === "1"; } catch (_) {}
const capRooms = () => (S?.cameras || []).filter((c) => c.capture).map((c) => c.room);
const recRooms = () => (S?.cameras || []).filter((c) => c.capture || recorded(c)).map((c) => c.room);  // the capture, Frigate or its own clips keep its past
function capShow(room, at) {  // the card on the capture's image at `at` (its window fetched when needed)
  const v = viewOf(room);
  v.t = 0; v.img = 0; v.imgSet = false; v.cap = { at, i: -1 };
  return capWin(room, at) ? Promise.resolve() : loadCapImages(room, at);
}
function toLive(room) { const v = viewOf(room); v.t = 0; v.cap = null; v.img = 0; v.imgSet = false; }
function cursorOf(room) {  // the moment a card shows (null: live)
  const v = view[room];
  return !v ? null : v.cap ? v.cap.at : v.t || null;
}
function followers(room) { return SYNC ? recRooms().filter((r) => r !== room) : []; }
function capGoto(room, at) {  // a moment picked on a card: that card and, synced, the others
  lastRoom = room;
  const rooms = [room, ...followers(room)];
  if (PLAY.on && (SYNC || PLAY.rooms.includes(room))) { PLAY.at = at; PLAY.rooms = SYNC ? recRooms() : [room]; for (const F of Object.values(FV)) F.jump = true; }  // playing: it goes on from there
  const all = rooms.map((r) => capShow(r, at));
  renderCams();
  Promise.all(all).then(() => renderCams());
}
function syncOthers(room) {  // after a card moved on its own (an event, ◀ ▶, live): the others follow, synced
  lastRoom = room;
  const at = cursorOf(room), rest = followers(room);
  if (!rest.length) return;
  if (at == null) { rest.forEach(toLive); renderCams(); return; }
  Promise.all(rest.map((r) => capShow(r, at))).then(() => renderCams());
  renderCams();
}
function setSync(on) {
  SYNC = on;
  try { localStorage.setItem("vigie_sync", on ? "1" : "0"); } catch (_) {}
  $("tl-sync").classList.toggle("on", on);
  if (on && lastRoom) syncOthers(lastRoom);  // everyone on the last card's moment
  if (PLAY.on) PLAY.rooms = on ? recRooms() : [lastRoom].filter(Boolean);
  renderCams();
}

// ---- Play: one clock (PLAY.at) for the cameras playing (the synced ones, or the card's own), at PLAY.speed × real
// time. At VID_MAX× or less, a camera with footage at that moment (Frigate's, or a clip of its own) plays it (footage.js: its video kept within
// a few seconds of the clock; the clock waits while a video it needs loads or buffers); otherwise it shows the capture's
// images, each card stepping to its last image at or before the clock once that image is signed and loaded (else it
// holds the one shown; the next ±15 min window is fetched 5 min before the end of the current one, at high speeds 3 s
// of real time before). In a gap in a camera's footage (VID_MAX× or less): its latest capture image, greyed, "no
// footage" (no capture image at all: its last frame, greyed). A stretch where no camera playing has anything is
// skipped, unless nothing comes after it (the clock goes on then). The period is no limit: the clock leaving it moves it along
// (playHold). Pause holds the pictures; ■ (or now) stops: the cards back on the capture's still
// of that moment. A moment picked on a timeline while playing: playing goes on from there.
// A camera's own clips: between two of them, the capture's images (no "no footage": such a camera records only what it
// notices); the next one is loaded a little before the clock reaches it. An event with a clip plays from the clip's start.
// Sound: at 1×, Frigate's footage of the camera last used, unless muted (its sound button, remembered). A browser may
// refuse it (nothing tapped yet): the film goes on muted and the button says so, until the next tap on it.
const SPEEDS = [1, 2, 4, 8, 15, 30, 60, 120, 240], VID_MAX = 8;
const PLAY = { on: false, paused: false, at: 0, rooms: [], speed: 1, timer: 0, last: 0, hold: false, grab: false, busy: {}, mode: {}, gap: {}, muted: false, refused: false };
try { PLAY.muted = localStorage.getItem("vigie_play_muted") === "1"; } catch (_) {}
try { PLAY.speed = +localStorage.getItem("vigie_play_speed") || 1; } catch (_) {}
if (!SPEEDS.includes(PLAY.speed)) PLAY.speed = 1;
const preImg = new Map();  // signed url -> Image (preloaded)
function preload(path) {
  const url = signedNow(path, false);
  if (!url) return false;
  let im = preImg.get(url);
  if (!im) { im = new Image(); im.src = url; preImg.set(url, im); if (preImg.size > 400) preImg.delete(preImg.keys().next().value); }
  return im.complete && im.naturalWidth > 0;
}
const playing = (room) => PLAY.on && PLAY.rooms.includes(room);
const playVidOn = (room) => playing(room) && PLAY.mode[room] === "vid";  // its card shows the video
const playHeld = () => PLAY.paused || PLAY.grab;  // the pictures held: paused, or the viewer's film bar pressed (grab: film_bar.js)
function playButtons() { if ($("zoom").open) zoomCtlPaint(); }  // the viewer's controls (the cards' are in their markup)
function playStart(room = lastRoom) {
  if (!room || !recRooms().includes(room)) return;
  lastRoom = room;
  if ($("zoom").open && Z.room === room) zoomPlayPrep();  // the viewer on that camera: its moment, the viewer follows
  const rooms = SYNC ? recRooms() : [room];
  const [t0] = tlRange();
  let at = (viewOf(room).t ? clipStart(room, viewOf(room).t) : cursorOf(room)) || t0;
  if (at >= nowS() - 10) at = t0;  // live: from the period's start
  clearInterval(PLAY.timer);
  Object.assign(PLAY, { on: true, paused: false, at, rooms, last: performance.now(), hold: false, grab: false, mode: {}, gap: {} });
  rooms.forEach((r) => capShow(r, at));
  PLAY.timer = setInterval(playTick, 250);
  playTick();
}
function playPause() {
  if (!PLAY.on) return;
  PLAY.paused = !PLAY.paused; PLAY.last = performance.now();
  playTick();
}
function playToggle(room) { if (PLAY.on && (!room || PLAY.rooms.includes(room))) playPause(); else playStart(room); }
function playStop() {
  if (!PLAY.on) return;
  PLAY.on = false; PLAY.grab = false; clearInterval(PLAY.timer);
  for (const r of Object.keys(FV)) vidDrop(r);
  PLAY.mode = {}; PLAY.gap = {};
  renderCams();
}
function setSpeed(sp) {
  PLAY.speed = sp;
  try { localStorage.setItem("vigie_play_speed", String(sp)); } catch (_) {}
  if (PLAY.on) playTick(); else renderCams();
}
function playWin(room) {  // the window holding the clock: the card's, else the prefetched one (then the card's)
  const W = capWin(room, PLAY.at);
  if (W) return W;
  const P = capWin("p:" + room, PLAY.at);
  if (P) { capImgs[room] = P; delete capImgs["p:" + room]; return P; }
  return null;
}
function playFetch(room, at, key) {
  const k = key + "@" + room;
  if (PLAY.busy[k]) return;
  PLAY.busy[k] = true;
  loadCapImages(room, at, key === "c" ? room : "p:" + room).finally(() => { delete PLAY.busy[k]; });
}
function wantsVid(r) {
  const c = cardOf(r);
  return PLAY.speed <= VID_MAX && recorded(c) && hasFootage(r, PLAY.at) && !vidBad(r, PLAY.at);
}
const BACK_LEAD = 180;  // going back past what is loaded: what is before is loaded too, for the next steps back
function playVid(r) {  // its footage at the clock
  const v = view[r], sp = PLAY.speed;
  v.cap.at = PLAY.at; v.cap.i = -1;
  let F = FV[r];
  const clip = clipAt(footCam(r), PLAY.at);
  const dur = F?.video.duration, past = F?.ready && dur > 0 && (F.video.ended || vodTime(F, PLAY.at) > dur - 1);  // beyond what it loaded
  if (clip && !clipLoaded(F, clip)) { clipLoad(r, clip); F = FV[r]; }
  else if (!clip && (!F || F.s == null || PLAY.at < F.s - 1 || PLAY.at > F.e - 3 || past)) {
    if (!(PLAY.grab && F?.waiting && !F.ready && F.s != null && !F.clip && Date.now() - F.since < VID_WAIT)) {  // dragging: one load at a time
      vidLoad(r, PLAY.at, F && F.s != null && PLAY.at < F.s ? Math.max(BACK_LEAD, filmWide()) : 0);
      F = FV[r];
    }
  }
  else if (F.ready && !F.waiting && !(F.jump && F.video.seeking) && (F.jump || Math.abs(vodClock(F, F.video.currentTime) - PLAY.at) > Math.max(3, 2 * sp))) { F.jump = false; F.video.currentTime = vodTime(F, PLAY.at); }
  const vid = F.video;
  if (vid.playbackRate !== sp) vid.playbackRate = sp;
  if (F.hls) F.hls.config.maxBufferLength = 30 * sp;
  const mute = !heard(r);
  if (vid.muted !== mute) vid.muted = mute;
  if (playHeld()) { if (!vid.paused) vid.pause(); }
  else if (vid.paused && (F.hls || (F.clip && F.fed && !vid.ended))) vid.play().catch((e) => {
    if (e?.name !== "NotAllowedError" || vid.muted) return;  // interrupted (a load, a pause): the next tick plays it
    PLAY.refused = true; vid.muted = true; vid.play().catch(() => {});
  });
  vid.classList.toggle("on", F.ready); vid.classList.remove("frozen");
  return true;
}
const heard = (r) => PLAY.speed === 1 && r === lastRoom && !PLAY.muted && !PLAY.refused;  // real time, the camera last used only
function soundLook(r) {  // its sound button (null: none, nothing to hear): [icon, what a tap does, class]
  if (PLAY.speed !== 1 || !playVidOn(r)) return null;
  if (FV[r]?.silent) return ["volume-off", $t("No sound in this recording"), "none"];
  if (heard(r)) return ["volume-high", $t("Mute"), ""];
  return ["volume-off", PLAY.refused && !PLAY.muted ? $t("The browser refused the sound: tap to hear it") : $t("Hear this camera"), ""];
}
function soundToggle(r) {  // heard: muted; else heard, it alone
  if (!playVidOn(r) || FV[r]?.silent) return;
  PLAY.muted = heard(r);
  PLAY.refused = false;
  if (!PLAY.muted) lastRoom = r;
  try { localStorage.setItem("vigie_play_muted", PLAY.muted ? "1" : "0"); } catch (_) {}
  playTick();
}
function playImg(r) {  // its capture images at the clock (or Frigate's frames, for a camera the capture doesn't take)
  const v = view[r], c = cardOf(r), next = PLAY.speed <= VID_MAX && !PLAY.paused ? clipAfter(c, PLAY.at) : null;
  if (next && next.a - PLAY.at < Math.max(5, 5 * PLAY.speed) && !clipLoaded(FV[r], next) && !vidBad(r, next.a)) clipLoad(r, next);
  const F = FV[r];
  if (F && !F.video.paused) F.video.pause();
  PLAY.gap[r] = PLAY.speed <= VID_MAX && !!c?.frigate && !hasFootage(r, PLAY.at);
  if (!c?.capture) { if (F) F.video.classList.remove("on"); if (v.cap.at !== PLAY.at) { v.cap.at = PLAY.at; return true; } return false; }
  const W = playWin(r);
  if (!W) { playFetch(r, PLAY.at, "c"); return false; }
  if (W.until - PLAY.at < Math.max(300, PLAY.speed * 3)) playFetch(r, W.until + 900, "p");  // the next window, ahead of time
  const L = W.L, frozen = !!F && F.ready && PLAY.gap[r] && !L.some((x) => x.t <= PLAY.at);  // no capture image yet: its last frame
  if (F) { F.video.classList.toggle("on", frozen); F.video.classList.toggle("frozen", frozen); }
  if (!L.length) return false;
  const want = Math.max(0, L.findLastIndex((x) => x.t <= PLAY.at));
  for (let j = want + 1; j <= want + 8 && j < L.length; j++) preload(L[j].path);
  const cur = L.findIndex((x) => x.t === v.cap.at);
  let pick = -1;
  for (let j = want; j > cur && j >= 0; j--) if (preload(L[j].path)) { pick = j; break; }  // the latest one ready
  if (pick < 0 && cur < 0 && preload(L[want].path)) pick = want;  // from video back to images: the one at the clock
  if (pick >= 0 && L[pick].t !== v.cap.at) { v.cap.at = L[pick].t; v.cap.i = pick; return true; }
  return false;
}
function playSpans() {  // the stretches where a camera playing has something to show
  return PLAY.rooms.flatMap((r) => {
    const c = cardOf(r), caps = c?.capture ? (c.captures || []).map((k) => [k.t0, k.t1 ?? nowS()]) : [];
    return recorded(c) && (PLAY.speed <= VID_MAX || !c.capture) ? [...caps, ...footSpans(r)] : caps;
  });
}
function footUnread(a, b) {  // the first moment of [a, b] whose footage isn't read yet, for a camera playing it (null: all known, or Frigate doesn't answer)
  const L = PLAY.rooms.map(cardOf).filter((c) => c?.frigate && (PLAY.speed <= VID_MAX || !c.capture) && !(Date.now() - FOOT.by[c.room]?.failed < FOOT_RETRY))
    .flatMap((c) => spanMissing(FOOT.by[c.room]?.seen || [], a, b).slice(0, 1).map(([x]) => x));
  return L.length ? Math.min(...L) : null;
}
function skipTo(at, spans = playSpans()) {  // in a stretch where no camera playing has anything: where the next one with something starts, or what isn't read yet (null: there is none, the clock goes on through it)
  if (!spans.length || spans.some(([a, b]) => at >= a && at <= b)) return null;
  const next = Math.min(...spans.map(([a]) => a).filter((a) => a > at));
  if (!(next < nowS())) return null;
  const unread = footUnread(at, next);
  return unread == null ? next : unread > at ? unread : null;
}
const HOLD_SLACK = 60;  // s: the live period's start slides, as fast as the clock at 1×: played from there, it stays live
function playHold() {  // the clock out of the period: the period moves along (long enough not to move again at once, at high speeds)
  if (PERIOD.last && PLAY.at >= tlRange()[0] - HOLD_SLACK) return;
  periodHold(PLAY.at, { playing: true, min: filmWide() });
}
// Back / forward by SKIP_REAL s of playing at the speed chosen (5 s at 1×, 10 s at 2×…), playing or paused.
const SKIP_REAL = 5;
const skipBy = () => SKIP_REAL * PLAY.speed;
const skipTip = (d) => (d < 0 ? $t`Back ${dur(skipBy())}` : $t`Forward ${dur(skipBy())}`);
const canSkip = (room) => playing(room);
function playSkip(room, d) {  // d: -1 back, +1 forward
  if (!canSkip(room)) return;
  let at = PLAY.at + d * skipBy();
  const spans = playSpans();
  if (d < 0 && skipTo(at, spans) != null) {  // into an empty stretch: over it (the clock would only come back)
    const from = Math.min(PLAY.at, ...spans.map(([a]) => a).filter((a) => a > at));
    const prev = spans.filter(([, b]) => b < at).sort((x, y) => y[1] - x[1])[0];
    at = prev ? Math.max(prev[0], prev[1] - (from - at)) : from;
  }
  capGoto(room, at);
  playTick();
}
// ← → while a camera plays or is paused: its skips, on the page (clicks.js) and in the viewer. Held down: one every KEY_EVERY ms.
const KEY_EVERY = 150;
let keySkipAt = 0;
function playArrow(ev, room) {  // true: the key was for the playing
  if (!canSkip(room) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return false;
  ev.preventDefault();
  if (ev.repeat && Date.now() - keySkipAt < KEY_EVERY) return true;
  keySkipAt = Date.now();
  playSkip(room, ev.key === "ArrowLeft" ? -1 : 1);
  return true;
}
function playTick() {
  if (!PLAY.on) return;
  const nowMs = performance.now(), dt = (nowMs - PLAY.last) / 1000;
  PLAY.last = nowMs;
  const end = nowS();
  PLAY.rooms = PLAY.rooms.filter((r) => view[r]?.cap);  // a card sent live or to an event leaves
  if (!PLAY.rooms.length) return playStop();
  for (const r of Object.keys(FV)) if (!PLAY.rooms.includes(r)) vidDrop(r);
  if (!playHeld() && !PLAY.hold) PLAY.at += dt * PLAY.speed;
  PLAY.at = skipTo(PLAY.at) ?? PLAY.at;
  if (PLAY.at >= end) { PLAY.at = end; playStop(); return; }
  if (!PLAY.grab) playHold();  // a drag: once released
  for (const r of PLAY.rooms) {
    const vid = wantsVid(r);
    if (vid && PLAY.mode[r] !== "vid" && FV[r]) FV[r].since = Date.now();  // a clip loaded ahead: its wait starts now
    PLAY.mode[r] = vid ? "vid" : "img";
    if (PLAY.mode[r] === "vid") { PLAY.gap[r] = false; playVid(r); } else playImg(r);
  }
  PLAY.hold = !playHeld() && PLAY.rooms.some((r) => PLAY.mode[r] === "vid" && vidHolding(r));
  renderCams();
}
function playPaint() {  // the clock on the cards showing their video, in place (the card's markup stays the same)
  for (const r of PLAY.rooms) {
    const el = document.querySelector(`.cam[data-room="${r}"] .ftime`);
    if (el) el.textContent = hhmmss(PLAY.at);
  }
}
function playControls(c, v, ev) {  // a card on a moment (a capture image, Frigate's frame, an event): ▶ / ❚❚, the speed, the sound, ■ while playing
  if ((!v.cap && !ev) || !(c.capture || recorded(c))) return "";
  const mine = playing(c.room), on = mine && !PLAY.paused, snd = soundLook(c.room);
  return `<span class="pctl"><button data-pplay="${c.room}" aria-label="${on ? $t("Pause") : $t("Play")}">${ic(on ? "pause" : "play")}</button>`
    + `<button class="pspeed" data-pspeed="${c.room}" aria-label="${$t("Speed")}">${PLAY.speed}×</button>`
    + (mine ? `<button data-pstop="${c.room}" aria-label="${$t("Stop")}">${ic("stop")}</button>` : "") + `</span>`
    + (snd ? `<span class="pctl r"><button data-pmute="${c.room}" class="psound ${snd[2]}" aria-label="${snd[1]}" data-tipid="snd-${esc(c.room)}" data-tip="${snd[1]}">${ic(snd[0])}</button></span>` : "");  // the sound: bottom right
}
// The speed: a menu under its button (the cards' and the viewer's). 1× (with sound) to 8×: the footage; above:
// the capture's images.
let smenu = null;
function speedMenu(btn) {
  if (smenu) { smenu.remove(); smenu = null; return; }
  const grp = (name, L) => `<div class="smh">${name}</div>` + L.map((sp) => `<button data-sp="${sp}"${sp === PLAY.speed ? ' class="on"' : ""}>${sp}×</button>`).join("");
  smenu = document.createElement("div");
  smenu.className = "smenu";
  smenu.innerHTML = grp($t("Footage"), SPEEDS.filter((x) => x <= VID_MAX)) + grp($t("Images"), SPEEDS.filter((x) => x > VID_MAX));
  (btn.closest("dialog") || document.body).append(smenu);
  const r = btn.getBoundingClientRect(), h = smenu.offsetHeight, w = smenu.offsetWidth;
  smenu.style.left = `${Math.max(4, Math.min(innerWidth - w - 4, r.left))}px`;
  smenu.style.top = `${r.top - h - 6 > 4 ? r.top - h - 6 : r.bottom + 6}px`;
}
document.addEventListener("click", (ev) => {
  if (!smenu) return;
  const b = ev.target.closest?.(".smenu [data-sp]");
  if (b) setSpeed(+b.dataset.sp);
  if (b || !ev.target.closest?.(".smenu, [data-pspeed], #zc-speed")) { smenu.remove(); smenu = null; }
}, true);
// Space: plays / pauses the card last used (in the viewer, the camera it shows; a clip there: the clip).
document.addEventListener("keydown", (ev) => {
  if (ev.key !== " " || ev.repeat || ev.target.closest?.("input, select, textarea, button, [contenteditable]")) return;
  if (document.querySelector("dialog[open]:not(#zoom)")) return;
  if ($("zoom").open) { if (!zoomTransport()) return; ev.preventDefault(); playToggle(Z.room); return; }
  if (!lastRoom || !recRooms().includes(lastRoom)) return;
  ev.preventDefault(); playToggle(lastRoom);
});

// ---- What ◀ ▶ (the cards) and ← → (the viewer) step through, for a camera the capture takes (the header's arrows
// button, remembered): events (an event's own pictures first in the viewer; from a capture image, the event before
// or after it), or every capture image (from an event or live, the one just before or after that moment).
let STEP_ALL = false;
try { STEP_ALL = localStorage.getItem("vigie_step") === "all"; } catch (_) {}
function stepButton() {
  const b = $("tl-step"), t = STEP_ALL ? $t("Arrows: all images") : $t("Arrows: events");
  b.innerHTML = ic(STEP_ALL ? "filmstrip" : "image-multiple-outline");
  b.classList.toggle("on", STEP_ALL);
  b.setAttribute("aria-label", t); b.dataset.tipid = "tl-step"; b.dataset.tip = t;
}
$("tl-step").onclick = () => {
  STEP_ALL = !STEP_ALL;
  try { localStorage.setItem("vigie_step", STEP_ALL ? "all" : "events"); } catch (_) {}
  stepButton(); showTip($("tl-step"));
  renderCams();
  if ($("zoom").open) showZoom();
};
stepButton();
$("tl-sync").onclick = () => setSync(!SYNC);
$("tl-sync").classList.toggle("on", SYNC);
const phoneMQ = matchMedia("(max-width: 700px)");
function placePlayback() {  // sync moves (its handler stays): header on wide screens, period card on phones
  if (zoomBarRoom()) return;  // the period bar is in the viewer: it's placed back when it closes
  $("hd-only").before($("tl-step"));  // the arrows button: always in the header, with HD
  if (phoneMQ.matches) $("p-pb").append($("tl-sync"));
  else $("tl-period").after($("tl-sync"));  // pin | sync, arrows | HD
}
phoneMQ.addEventListener("change", placePlayback);
placePlayback();

