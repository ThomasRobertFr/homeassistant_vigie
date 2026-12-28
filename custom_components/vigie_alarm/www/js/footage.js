// ---- Frigate's footage (zones.<key>.camera.frigate; the camera's `frigate`: {instance, camera} in vigie_alarm/state).
// Where Frigate has footage (timeline.js recGaps draws it with the capture: hatched where neither, amber where it
// is missing although captured), read by the page from Frigate's integration (frigate/recordings/get) for the
// timelines' window and FOOT_PAD s around it (playing goes past its ends), on demand: Vigie keeps nothing. Each camera's 10-s segments are merged into spans; what was read is kept (`got`), except the
// newest FOOT_RECENT s, read again every minute (Frigate files its segments late). At most FOOT_MAX s of a window are read (the latest), by requests of FOOT_CHUNK s, one camera at a time.
// A read that fails leaves that part unread, and is made again FOOT_RETRY ms later (ensureFootage runs at each draw).
// Stills: a moment picked on a timeline shows Vigie's capture image of it (within capture.every / 2) or, when there
// is none, Frigate's frame at that second (vigie_alarm/frigate_still: a signed URL, fetched from Frigate by Vigie).
// One request in flight per camera; a newer moment replaces the one waiting, never a burst (Frigate decodes each).
const FOOT_PAD = 1800, FOOT_MAX = 48 * 3600, FOOT_CHUNK = 6 * 3600, FOOT_LIVE = 60e3, FOOT_RECENT = 600, FOOT_JOIN = 3, FOOT_RETRY = 60e3;
const FOOT = { busy: false, by: {} };  // by: room -> {key, spans: [[a, b]], got: [[a, b]] read for good, seen: read at least once, at: ms of the last recent read, edge: where it began (s),
                                     // failed: ms of the last read that failed: this camera isn't asked for FOOT_RETRY ms}
const frigateCams = () => (S?.cameras || []).filter((c) => c.frigate);

function spanMerge(L, gap = FOOT_JOIN) {  // [[a, b]] sorted and joined where they touch (within `gap` s)
  const out = [];
  for (const [a, b] of [...L].sort((x, y) => x[0] - y[0])) {
    const last = out[out.length - 1];
    if (last && a <= last[1] + gap) last[1] = Math.max(last[1], b);
    else out.push([a, b]);
  }
  return out;
}
function spanMissing(got, t0, t1) {  // the parts of [t0, t1] not in `got`
  const out = [];
  let at = t0;
  for (const [a, b] of got) {
    if (b <= at) continue;
    if (a >= t1) break;
    if (a > at) out.push([at, a]);
    at = Math.max(at, b);
  }
  if (at < t1) out.push([at, t1]);
  return out.filter(([a, b]) => b - a >= 1);
}
function footState(c) {
  const key = `${c.frigate.instance}/${c.frigate.camera}`;
  let F = FOOT.by[c.room];
  if (!F || F.key !== key) F = FOOT.by[c.room] = { key, spans: [], got: [], seen: [], at: 0, edge: 0, failed: 0 };
  return F;
}
async function footRead(c, a, b) {  // Frigate's segments of [a, b] -> spans
  const r = await ws({ type: "frigate/recordings/get", instance_id: c.frigate.instance, camera: c.frigate.camera,
                       after: Math.floor(a), before: Math.ceil(b) });
  const segs = typeof r === "string" ? JSON.parse(r) : r || [];
  return segs.map((s) => [s.start_time, s.end_time]).filter(([x, y]) => y > x);
}
function ensureFootage() {
  const cams = frigateCams();
  if (!cams.length || FOOT.busy) return;
  const [w0, w1] = tlRange(), now = nowS(), t1 = Math.min(w1 + FOOT_PAD, now), t0 = Math.max(w0 - FOOT_PAD, t1 - FOOT_MAX);
  // The newest FOOT_RECENT s are never kept as read: Frigate files its segments late, so they are read again once a
  // minute (`at`), and only then: between two reads, what must be read stops where that part began (`edge`), or the few
  // seconds the clock moved would be missing at every poll.
  const edge = Math.max(t0, Math.min(t1, now - FOOT_RECENT));
  for (const c of cams) {
    const F = footState(c);
    if (Date.now() - F.failed < FOOT_RETRY) continue;
    const live = t1 > edge, due = live && Date.now() - F.at > FOOT_LIVE;
    let todo = spanMissing(F.got, t0, live && !due ? Math.min(edge, F.edge) : edge), recent = null;
    if (due) {
      recent = [edge, t1];
      todo = spanMerge([...todo, recent], 0);
      F.at = Date.now(); F.edge = edge;
    }
    if (!todo.length) continue;
    const [a, b] = todo[todo.length - 1], s = Math.max(a, b - FOOT_CHUNK);  // the latest part first
    const keep = Math.min(b, edge);  // what stays read: not the recent part
    FOOT.busy = true;
    footRead(c, s, b)
      .then((L) => {
        if (recent) F.spans = spanSub(F.spans, [[Math.max(s, edge), b]], -Infinity, Infinity);  // read again: what it says now
        F.spans = spanMerge([...F.spans, ...L]);
        if (keep > s) F.got = spanMerge([...F.got, [s, keep]], 0);
        F.seen = spanMerge([...F.seen, [s, b]], 0);
        renderCams();
      })
      .catch(() => { F.failed = Date.now(); if (recent) F.at = 0; })  // stays unread, neither footage nor a gap: asked again later
      .finally(() => { FOOT.busy = false; setTimeout(ensureFootage, 50); });
    return;  // one request at a time, the others follow
  }
}
// The other source: the clips a camera uploads itself (`clips` in vigie_alarm/state), each on its recording event (`clip`:
// [start, end], `video`: the file), or in its camera's `footage` when it is no event (recordings.events: false). A camera Frigate records too plays Frigate's.
const footCam = (room) => (S?.cameras || []).find((c) => c.room === room);
const recorded = (c) => !!(c?.frigate || c?.clips);  // its card plays videos of the past
const clipLists = new WeakMap();  // a camera's history -> its clips (the history is new at each poll)
function clipsOf(c) {  // [{a, b, path}], by their start
  if (!c?.clips || c.frigate || !c.history) return [];
  let L = clipLists.get(c.history);
  if (!L) clipLists.set(c.history, L = [...c.history, ...(c.footage || [])].filter((e) => e.clip && e.video).map((e) => ({ a: e.clip[0], b: e.clip[1], path: e.video })).sort((x, y) => x.a - y.a));
  return L;
}
const clipAt = (c, t) => clipsOf(c).findLast((k) => t >= k.a && t < k.b) || null;  // two overlap: the one that started last
const clipAfter = (c, t) => clipsOf(c).find((k) => k.a > t) || null;
function clipStart(room, t) {  // an event's moment -> where ▶ starts: its clip's first second (a few before its picture), if it has one
  const c = footCam(room), e = c?.clips && !c.frigate ? (c.history || []).find((h) => h.t === t) : null;
  return e?.clip ? e.clip[0] : t;
}
const footSpans = (room) => { const c = footCam(room); return c?.clips && !c.frigate ? clipsOf(c).map((k) => [k.a, k.b]) : FOOT.by[room]?.spans || []; };
const hasFootage = (room, t) => { const c = footCam(room); return c?.clips && !c.frigate ? !!clipAt(c, t) : (FOOT.by[room]?.spans || []).some(([a, b]) => t >= a - 1 && t <= b + 1); };
const footMaybe = (room, t) => hasFootage(room, t)  // footage there, or not read yet
  || !(FOOT.by[room]?.seen || []).some(([a, b]) => t >= a && t <= b);

// ---- Stills: {room: {want: the second asked, url, t: the second of `url`, busy}}
const STILL = {};
function frigateStillNow(room, at) {
  // Frigate's frame of `room` at second `at`: its signed URL if known, else "" (asked, the cards redrawn when it comes).
  const t = Math.round(at), st = STILL[room] || (STILL[room] = { want: 0, url: "", t: 0, busy: false, failed: 0 });
  if (st.t === t && st.url) return st.url;
  st.want = t;
  if (!st.busy && !(st.failed === t)) stillFetch(room, st);
  return "";
}
const frigateStillFailed = (room, at) => STILL[room]?.failed === Math.round(at);  // Frigate has no frame there
function stillFetch(room, st) {
  const t = st.want;
  st.busy = true;
  ws({ type: "vigie_alarm/frigate_still", room, t })
    .then((r) => new Promise((ok) => {  // loaded before it is shown: no blank between two stills
      if (!r?.url) return ok(null);
      const im = new Image();
      im.onload = () => ok(r.url); im.onerror = () => ok(null); im.src = r.url;
    }))
    .then((url) => { if (url) Object.assign(st, { url, t }); else st.failed = t; })
    .catch(() => { st.failed = t; })
    .finally(() => {
      st.busy = false;
      if (st.want !== t && st.failed !== st.want) stillFetch(room, st);  // a newer moment waited: it now
      scheduleCams();
    });
}

// ---- The footage's videos, played by playback.js (its clock): one <video> per camera. A camera's own clip: its file, as it
// is (`clip`: its path; its one piece is its span). Frigate's footage: fed by hls.js (www/vendor/,
// loaded on the first play, served beside the page) from Frigate's HLS playlist of [a moment, the end of what was read
// of its footage] (at most VOD_MAX s; vigie_alarm/frigate_vod), its requests carrying the token of the connection the page
// borrows. The playlist skips the gaps in the footage, so the video's time isn't the clock's: the footage's spans map
// one to the other (vodClock, vodTime). The video sits in its card over the still (footAttach), or in the viewer while
// the viewer follows that camera (viewer.js zoomHost: `hosted`). Nothing is fetched before ▶.
const VOD_MAX = 2 * 3600, VID_WAIT = 8000;  // VOD_MAX: Frigate fails (a 502) on a playlist of more than 1080 of its segments, 3 h of 10 s ones; the next one is loaded where this one ends
const FV = {};  // room -> {video, hls, clip: the path of the clip loaded, fed: its file is in the video (not the previous clip's any more), s, e, pieces, ready, waiting, since: ms it started waiting, jump: the clock was moved (playVid seeks, however near), bad: [a, b] that failed, silent: what was loaded has no sound, poster, hosted, tok}
let hlsP = null;
function loadHls() {
  if (window.Hls) return Promise.resolve(window.Hls);
  return hlsP || (hlsP = new Promise((ok, ko) => {
    const el = document.createElement("script");
    el.src = "vigie_panel_hls.js";  // beside the page (const.py HLS_URL)
    el.onload = () => (window.Hls ? ok(window.Hls) : ko(new Error("hls.js didn't load")));
    el.onerror = () => { hlsP = null; ko(new Error("hls.js didn't load")); };
    document.head.append(el);
  }));
}
async function haAuth() {  // the frontend's auth of the connection the page borrows (none in the demo)
  try { const hc = await window.parent.hassConnection; return hc?.auth || null; } catch (_) { return null; }
}
function vodPieces(room, s, e) {  // the footage the playlist holds, in order: the spans of [s, e]
  return (FOOT.by[room]?.spans || []).filter(([a, b]) => b > s && a < e).map(([a, b]) => [Math.max(a, s), Math.min(b, e)]);
}
function vodClock(F, vt) {  // the video's time -> the clock's
  let left = vt;
  for (const [a, b] of F.pieces) { if (left <= b - a) return a + left; left -= b - a; }
  return F.pieces.length ? F.pieces[F.pieces.length - 1][1] : F.s + vt;
}
function vodTime(F, t) {  // the clock's -> the video's (a moment in a gap: where the footage goes on)
  let vt = 0;
  for (const [a, b] of F.pieces) { if (t < a) return vt; if (t <= b) return vt + t - a; vt += b - a; }
  return vt;
}
function vidOf(room) {  // the camera's video element (made once)
  let F = FV[room];
  if (F) return F;
  const video = document.createElement("video");
  video.className = "fvid"; video.playsInline = true; video.preload = "auto"; video.muted = true;
  F = FV[room] = { video, hls: null, clip: "", fed: false, s: null, e: 0, pieces: [], ready: false, waiting: false, since: 0, bad: null, silent: false, poster: "", hosted: false, tok: 0 };
  video.addEventListener("playing", () => { F.ready = true; F.waiting = false; });
  for (const e of ["loadeddata", "seeked"]) video.addEventListener(e, () => { if (playHeld()) { F.ready = true; F.waiting = false; } });  // loaded while held: its frame shows without playing
  video.addEventListener("waiting", () => { if (!F.waiting) { F.waiting = true; F.since = Date.now(); } });
  for (const e of ["canplay", "ended"]) video.addEventListener(e, () => { F.waiting = false; });  // ended: a clip's last frame, held till the clock leaves it
  video.addEventListener("error", () => { if (F.clip) { F.bad = [F.s, F.e]; F.waiting = false; } });  // gone, or a codec the browser can't play: the capture
  return F;
}
const clipLoaded = (F, k) => !!F && F.clip === k.path && F.s === k.a;
async function clipLoad(room, clip) {  // one of its own clips, from the clock (ahead of it: from its start)
  const F = vidOf(room), tok = ++F.tok;
  F.video.pause();
  Object.assign(F, { clip: clip.path, fed: false, s: clip.a, e: clip.b, pieces: [[clip.a, clip.b]], ready: false, waiting: true, jump: false, since: Date.now(),
                     poster: document.querySelector(`.cam[data-room="${room}"] .view > img`)?.getAttribute("src") || F.poster });
  const url = await mediaUrl(clip.path);
  if (F.tok !== tok) return;  // stopped, or another clip, meanwhile
  if (!url) { F.bad = [F.s, F.e]; F.waiting = false; return; }
  F.video.src = url; F.fed = true;
  F.video.addEventListener("loadedmetadata", () => {
    if (F.tok !== tok) return;
    F.video.style.aspectRatio = `${F.video.videoWidth} / ${F.video.videoHeight}`;  // whole in the viewer, whatever its shape
    F.video.currentTime = vodTime(F, PLAY.at);
  }, { once: true });
}
async function vidLoad(room, at, lead = 0) {  // its footage from `at` (a new playlist, from `lead` s before)
  const F = vidOf(room), s = Math.floor(at - lead), read = (FOOT.by[room]?.seen || []).find(([a, b]) => at >= a && at <= b)?.[1] ?? at;  // beyond, its gaps aren't known: vodPieces would be wrong
  const e = Math.max(s + 60 + lead, Math.min(s + VOD_MAX, read, nowS() - 15)), tok = ++F.tok;
  try { F.hls?.destroy(); } catch (_) {}
  Object.assign(F, { hls: null, s, e, pieces: vodPieces(room, s, e), ready: false, waiting: true, jump: false, since: Date.now() });
  if (!F.poster) F.poster = document.querySelector(`.cam[data-room="${room}"] .view > img`)?.getAttribute("src") || "";
  const fail = () => { if (F.tok === tok) { F.bad = [s, e]; F.waiting = false; } };  // that stretch plays from the capture
  try {
    const [Hls, r, auth] = await Promise.all([loadHls(), ws({ type: "vigie_alarm/frigate_vod", room, start: s, end: e }), haAuth()]);
    if (F.tok !== tok) return;
    if (!r?.url || !Hls.isSupported()) return fail();
    if (auth?.expired) await auth.refreshAccessToken();
    if (F.tok !== tok) return;  // stopped, or moved elsewhere, meanwhile
    clearInterval(F.refresh);
    F.refresh = setInterval(() => { if (auth?.expired) auth.refreshAccessToken().catch(() => {}); }, 60e3);
    F.jump = lead > 0;
    F.hls = new Hls({ ...(lead ? { startPosition: vodTime(F, PLAY.at) } : {}), maxBufferLength: 30 * Math.max(1, PLAY.speed), backBufferLength: 30,
                      xhrSetup: (xhr) => { if (auth?.accessToken) xhr.setRequestHeader("Authorization", `Bearer ${auth.accessToken}`); } });
    F.hls.on(Hls.Events.ERROR, (_e, d) => { if (d.fatal) fail(); });
    F.hls.on(Hls.Events.BUFFER_CODECS, (_e, d) => {  // the recording's tracks (one with both: its codecs, "video,audio")
      F.silent = !d.audio && !/mp4a|opus|ac-3|ec-3|flac/i.test(`${d.audiovideo?.codec || ""},${d.audiovideo?.levelCodec || ""}`);
    });
    F.hls.loadSource(r.url);
    F.hls.attachMedia(F.video);
  } catch (_) { fail(); }
}
const vidBad = (room, t) => { const b = FV[room]?.bad; return !!b && t >= b[0] && t <= b[1]; };
function vidHolding(room) {  // its video is loading or buffering: the clock waits (VID_WAIT at most, then it plays from the capture)
  const F = FV[room];
  if (!F || !(F.waiting || !F.ready)) return false;
  if (Date.now() - F.since < VID_WAIT) return true;
  F.bad = [F.s ?? PLAY.at, F.e]; F.waiting = false;
  return false;
}
function vidDrop(room) {
  const F = FV[room];
  if (!F) return;
  delete FV[room];
  F.tok++; clearInterval(F.refresh);
  try { F.hls?.destroy(); } catch (_) {}
  if (F.clip) { F.clip = ""; F.video.removeAttribute("src"); F.video.load(); }  // its download stops
  F.video.remove();
}
function footAttach() {  // after the cards are drawn: each video back in its card, just above the still (same task: it doesn't pause)
  for (const [room, F] of Object.entries(FV)) {
    if (F.hosted) continue;
    const box = document.querySelector(`.cam[data-room="${room}"] .view`);
    const under = box?.querySelector(":scope > img, :scope > .noimg");
    if (box && (F.video.parentNode !== box || F.video.previousElementSibling !== under)) {
      if (under) under.after(F.video); else box.prepend(F.video);
    }
  }
  playPaint();
}
const FOOT_STEP = 10;  // the viewer's ← → on Frigate's frames (viewer.js)

// ---- Dragging along a card's timeline (Frigate cameras and captured ones): the moment under the pointer, as a click
// would show it, at most every DRAG_EVERY ms (a Frigate frame: one request in flight, the newest waiting), then where it
// is released. It may start on a mark (a finger often lands on one); a tap there, without moving, opens the mark. The
// card is redrawn meanwhile: the pointer is captured by the cards' box, which stays, or its release would be lost.
const DRAG_EVERY = 120;
let tlDrag = null, tlDragged = 0;  // tlDragged: when the last one ended
const tlOf = (room) => document.querySelector(`.cam[data-room="${room}"] .tl[data-room]`);  // as drawn now
document.addEventListener("pointerdown", (ev) => {
  if (!ev.isPrimary) return;  // a second finger changes nothing
  const tl = ev.target.closest?.(".cam .tl[data-room]");
  tlDrag = tl && ev.button === 0 ? { room: tl.dataset.room, x: ev.clientX, at: 0, moved: false } : null;
});
document.addEventListener("pointermove", (ev) => {
  if (!tlDrag || !ev.isPrimary || !(ev.buttons & 1) || Math.abs(ev.clientX - tlDrag.x) < 4 && !tlDrag.moved) return;
  if (!tlDrag.moved) { tlDrag.moved = true; try { $("cams").setPointerCapture(ev.pointerId); } catch (_) {} }
  if (!tlDrag.film && !tlDrag.at && filmRoom(tlDrag.room)) {  // playing: its strip slides (film_bar.js)
    tlDrag.film = true;
    filmDragStart(tlDrag.room, tlDrag.room, tlDrag.x, tlOf(tlDrag.room)?.clientWidth);
  }
  if (tlDrag.film) { filmDragMove(ev.clientX); return; }
  if (Date.now() - tlDrag.at < DRAG_EVERY) return;
  tlDrag.at = Date.now();
  tlDragTo(ev.clientX);
});
function tlDragTo(x) {
  const tl = tlOf(tlDrag.room);
  if (tl) capGoto(tlDrag.room, Math.min(tlAt(tl, x), nowS()));
}
document.addEventListener("pointerup", (ev) => {
  if (!tlDrag || !ev.isPrimary) return;
  if (tlDrag.moved) { tlDragged = Date.now(); if (tlDrag.film) filmDragEnd(); else tlDragTo(ev.clientX); }
  tlDrag = null;
  if (ev.pointerType === "touch") tlHov.hidden = true;
});
document.addEventListener("pointercancel", (ev) => { if (ev.isPrimary) { if (tlDrag?.film) filmDragEnd(); tlDrag = null; tlHov.hidden = true; } });  // the browser scrolls the page instead
document.addEventListener("click", (ev) => {  // a drag isn't a click: not on the mark it started on
  if (Date.now() - tlDragged < 100 && ev.target.closest?.("#cams")) { ev.stopPropagation(); ev.preventDefault(); }
}, true);

// ---- An incident opened (journal.js openSpan): each camera with footage shows its start on its card (its
// capture image or Frigate's frame), its ▶ playing the incident from there.
function footIncident(t0) {
  for (const c of (S?.cameras || []).filter((x) => x.frigate || (x.clips && x.capture))) capShow(c.room, Math.min(t0, nowS()));
}
