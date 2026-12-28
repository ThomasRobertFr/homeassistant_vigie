// ---- What the pointer does on a timeline, the same on the three: a card's, the page's bar (every zone's together), the bar in a camera's viewer.
//
// | On | Does |
// | an event | opens it: on its card, or in the viewer |
// | a session's or an incident's name (a band too narrow for one: anywhere on it) | opens it: its period, its journal entry |
// | elsewhere on the track: a click, a drag | that moment: on the card (synced: on every card), in the viewer, or from the page's bar on every card |
// | the hours: a drag; sideways with a wheel or a trackpad | slides what the timeline shows |
// | ctrl + wheel (a trackpad's pinch), two fingers | zooms it around the pointer |
//
// What a timeline shows is the period (every card follows), except on the bar zoomed out (period_bar.js pPad): only what is around the
// period then moves, whose window and handles are dragged there. While a camera plays, its timeline is a strip that slides under the
// clock (film_bar.js): a drag or a wheel moves the clock.
//
// The cards and the bar are drawn again meanwhile: what was pressed is read at once (trackHit), the pointer is captured by a box that stays,
// and a click is a release that didn't move (the browser's own click is dropped; the keyboard's goes through clicks.js).
const DRAG_EVERY = 120, DRAG_PX = 4;  // ms between two moments asked while dragging; px before a press is a drag
const SPAN_MAX = 48 * HOUR;  // the most a wheel or a pinch shows (the handles go further)
const TG = { p: null, pts: new Map(), at: null, busy: false, stop: false, ended: 0, nav: { at: -1e3, x: 0 }, timer: 0, shown: null, film: null };
// p: the press; pts: the fingers down, id -> x; at: the moment dragged to on the bar; busy: what a timeline shows is being moved (nothing is fetched
// meanwhile); stop: the gesture reached its end; ended: when a press ended, for the click that follows; nav: the last press of a button over a timeline's end; shown: [from, to] so far, unrounded; film: a wheel moving the clock

function trackOf(el) {  // the timeline under an element: {of: "bar" or the card's room, bar, room (null: the page's bar), axis: on its hours}
  const box = el?.closest?.(".cam .tlb, #pbar .ptrack-wrap"), part = box && el.closest(".tl, .tlaxis");
  if (!part) return null;
  const bar = box.classList.contains("ptrack-wrap"), room = bar ? zoomBarRoom() : box.closest(".cam").dataset.room;
  return { of: bar ? "bar" : room, bar, room, axis: part.classList.contains("tlaxis") };
}
const trackEl = (T) => T.bar ? $("ptrack") : document.querySelector(`.cam[data-room="${T.room}"] .tlb > .tl`);  // as drawn now
const trackFilm = (T) => T.bar ? filmOn() : filmRoom(T.room);
const trackRange = (T) => trackFilm(T) ? [FB.pos - filmHalf(), FB.pos + filmHalf()] : T.bar ? [PV.a, PV.b] : tlRange();
const trackPast = (T) => T.room ? recRooms().includes(T.room) : recRooms().length > 0;  // it has past moments to show
function trackTime(T, x) {  // the moment under x
  const r = trackEl(T)?.getBoundingClientRect(), [a, b] = trackRange(T);
  return r ? a + Math.max(0, Math.min(1, (x - r.left) / (r.width || 1))) * (b - a) : a;
}

// ---- What a click does
function trackHit(T, x, y) {  // what is pressed: {ev: {room, t}} an event, {mk: t} a zone's activity bar (its first pulse) or a clip, {sess, span} a band, else nothing; and `edge`: the window or a handle under it
  const L = document.elementsFromPoint(x, y).filter((el) => el.closest(".tl")), find = (sel) => L.find((el) => el.matches(sel))?.dataset;
  const edge = find("[data-pdrag]")?.pdrag || null, ev = find(".m[data-tl]"), mk = find(".acts i[data-mk], .ownclip.pick"), band = find("[data-psess]");
  return { edge, ...(ev ? { ev: { room: ev.tl, t: +ev.t } } : mk ? { mk: +mk.t } : band ? { sess: band.psess, span: band.pspan ? +band.pspan : null } : {}) };
}
function trackTap(T, hit, x) {
  if (T.axis) return;
  hideTip();
  if (hit.ev) {
    if (T.room && T.bar) return zoomPickEvent(hit.ev.t);
    cardEvent(hit.ev.room, hit.ev.t);
    if (T.bar && view[hit.ev.room]?.t === hit.ev.t) { periodHold(hit.ev.t); cardInSight(hit.ev.room); }  // from the page's bar: its card may be off the screen
    return;
  }
  if (hit.sess) return openBand(hit.sess, hit.span);
  if (hit.edge === "s" || hit.edge === "e") return;
  trackGoto(T, hit.mk ?? trackTime(T, x));
}
function trackGoto(T, t) {  // a moment picked on a timeline
  if (!trackPast(T)) return;
  const film = trackFilm(T);
  t = film ? filmIn(t) : Math.min(t, nowS());
  if (T.bar && T.room && !film) { zoomPickMoment(t); return; }
  if (T.room) capGoto(T.room, t); else { houseShow(t); periodHold(t, { playing: PLAY.on }); }
  if (PLAY.on) playTick();
}
function openBand(sid, span) {  // a session's band, or its span's: that alone (its card, its period)
  if (span != null) return openSpan(sid, span, false, false);
  if (sid !== selectedSession || selectedSpan != null) return openJournal(sid, false, false);
  const x = (S?.sessions || []).find((y) => y.id === sid);
  if (x) sessionPeriod(x);
}
const cardInSight = (room) => document.querySelector(`.cam[data-room="${room}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });

// ---- A moment on every card, from the page's bar. While it is dragged: one moment at a time, the newest waiting, and Vigie's own images only
// (houseDrag, cards.js): a frame per camera from Frigate at each move would be too much for it. Frigate's frames come on release.
const HS = { busy: false, want: null, on: false };
const houseDrag = () => HS.on;
function houseShow(t) {
  if (PLAY.on) { PLAY.at = t; for (const F of Object.values(FV)) F.jump = true; }  // playing: it goes on from there
  const all = recRooms().map((r) => capShow(r, t));
  renderCams();
  return Promise.all(all).then(() => renderCams());
}
function houseScrub(t) {
  HS.want = t;
  if (HS.busy) return;
  HS.busy = true; HS.want = null;
  houseShow(t).catch(() => {}).finally(() => setTimeout(() => {
    HS.busy = false;
    if (HS.want != null) houseScrub(HS.want);
  }, DRAG_EVERY));
}

// ---- What a timeline shows, moved: [a, b]
function trackShow(T, a, b, wide = T.bar && !zoomFit()) {  // wide: the bar was zoomed out
  if (TG.stop) return;
  const now = nowS(), over = Math.max(0, b - now - (wide ? pPad * AHEAD * (b - a) : 0));  // never past now (a little, zoomed out)
  a -= over; b -= over;
  TG.busy = true; TG.shown = [a, b];
  if (wide && zoomFit()) { TG.stop = true; fitBar(false); drawBar(); return; }  // zoomed in down to the period: this gesture goes no further
  if (wide) { pStop(); pMoved = true; PV.a = a; PV.b = b; drawBar(); return; }
  const len = Math.max(MIN_SPAN, b - a), unit = len >= 2 * HOUR ? 60 : 1, live = b >= now - unit, e = live ? now : Math.round(b / unit) * unit;
  if (e === tlRange()[1] && Math.abs(e - len - tlRange()[0]) < unit) return;
  pStop();
  setPeriod(Math.round(e - len), e, { live, last: live && Math.abs(len - tlHours() * HOUR) < 60, refit: false, render: false });  // back where the live preset is: live again
  pRedraw();
}
function trackZoom(T, t, k, [a, b]) {  // k times as long, `t` staying where it is
  const len = b - a, wide = T.bar && !zoomFit(), to = TG.stop ? len : trackSpan(T, len * k, len);
  trackShow(T, t - (t - a) * to / len, t + (b - t) * to / len, wide);
}
function trackSpan(T, len, was = 0) {  // the length a zoom may give what a timeline shows; the bar zoomed out: its room follows (pPad), down to the period alone
  if (!T.bar || zoomFit()) return Math.max(MIN_SPAN, Math.min(Math.max(SPAN_MAX, was), len));
  const own = viewSpan(0), to = Math.max(own, Math.min(zoomMax(), len)), pad = (1 - own / to) / 2;
  pPad = pad < 0.01 ? 0 : pad;
  return to;
}
function trackSettle() {  // it stays there: what it shows now is fetched
  clearTimeout(TG.timer);
  TG.timer = 0; TG.busy = TG.stop = false; TG.shown = null;
  renderCams(); load();
}

// ---- What a drag does: {start, move, end}, by its kind
function dragKind(p) {
  return p.film ? "film" : p.axis ? "pan" : p.edge ? "window" : trackPast(p) ? "scrub" : "none";
}
const DRAGS = {
  film: {
    start: (p) => filmDragStart(p.room, p.of, p.x0, trackEl(p)?.clientWidth),
    move: (p, x) => filmDragMove(x),
    end: () => filmDragEnd(),
  },
  scrub: {  // the moment under the pointer, as a click would show it
    start: () => { if (PLAY.on) PLAY.grab = true; },  // held until it is released
    move(p, x) {
      const t = Math.min(trackTime(p, x), nowS());
      if (p.bar) {
        TG.at = t; drawBar();
        if (p.room) zoomScrub(t); else { HS.on = true; houseScrub(t); }
      } else if (Date.now() - p.sent >= DRAG_EVERY) { p.sent = Date.now(); capGoto(p.room, t); }
    },
    end(p, x) {
      const t = Math.min(trackTime(p, x), nowS());
      TG.at = null; HS.on = false; HS.want = null;
      if (PLAY.on) { PLAY.grab = false; PLAY.last = performance.now(); }
      if (p.bar && p.room) { zoomScrub(t); drawBar(); } else trackGoto(p, t);
    },
  },
  pan: {
    start(p) { p.range = trackRange(p); p.w = trackEl(p)?.clientWidth || 1; },
    move(p, x) { const [a, b] = p.range, d = (x - p.x0) / p.w * (b - a); trackShow(p, a - d, b - d); },  // like a map: right = earlier
    end: () => trackSettle(),
  },
  window: {  // zoomed out: a handle, or the window
    start(p) { pStop(); [p.s, p.e] = tlRange(); p.w = barW(); },
    move(p, x) {
      const dt = (x - p.x0) / p.w * (PV.b - PV.a), now = nowS();
      pSnap = { s: false, e: false };
      let s = PERIOD.s, e = tlRange()[1];
      if (p.edge === "s") s = Math.min(pSnapTo(p.s + dt, "s"), e - MIN_SPAN);
      else if (p.edge === "e") e = Math.max(Math.min(pSnapTo(p.e + dt, "e"), now), s + MIN_SPAN);
      else { const len = p.e - p.s; s = Math.min(pSnapTo(p.s + dt, "s"), now - len); e = s + len; }
      setPeriod(s, e, { refit: false, render: false });
      pRedraw();
    },
    end() { pSnap = { s: false, e: false }; fitBar(); renderCams(); load(); },
  },
  none: { start() {}, move() {}, end() {} },
};
function dragEnd(p, x) { const D = DRAGS[p.mode]; p.mode = null; D.end(p, x); }

document.addEventListener("pointerdown", (ev) => {
  if (ev.target.closest?.(".tlbtn")) TG.nav = { at: performance.now(), x: ev.clientX };
  const T = trackOf(ev.target);
  if (!T || ev.button > 0) return;
  TG.ended = 0;
  if (performance.now() - TG.nav.at < 500 && Math.abs(ev.clientX - TG.nav.x) < 20) { ev.preventDefault(); TG.ended = performance.now(); return; }  // ⏭ pressed again, gone since: not this moment
  if (!ev.isPrimary) {  // a second finger, on the same timeline: a pinch
    if (TG.p?.of === T.of && !TG.p.pinch && !TG.p.film) { TG.pts.set(ev.pointerId, ev.clientX); pinchStart(TG.p); }
    return;
  }
  if (TG.film) filmWheelEnd();
  TG.pts.clear(); TG.pts.set(ev.pointerId, ev.clientX);
  const hit = trackHit(T, ev.clientX, ev.clientY);
  TG.p = { ...T, id: ev.pointerId, x0: ev.clientX, hit, edge: hit.edge, film: trackFilm(T), moved: false, mode: null, sent: 0 };
  if (T.bar) {
    pStop(); ev.preventDefault();  // the focus stays, or goes to the handle
    if (hit.edge && hit.edge !== "m") $("ptrack").querySelector(`[data-pdrag="${hit.edge}"]`)?.focus({ preventScroll: true });
  }
  try { (T.bar ? $(T.axis ? "paxis" : "ptrack") : $("cams")).setPointerCapture(ev.pointerId); } catch (_) {}
});
document.addEventListener("pointermove", (ev) => {
  const p = TG.p;
  if (!p || !TG.pts.has(ev.pointerId)) return;
  TG.pts.set(ev.pointerId, ev.clientX);
  if (p.pinch) { pinchMove(p); return; }
  if (!p.moved && Math.abs(ev.clientX - p.x0) < DRAG_PX) return;
  if (!p.moved) { p.moved = true; hideTip(); p.mode = dragKind(p); DRAGS[p.mode].start(p); }
  p.x = ev.clientX;
  DRAGS[p.mode].move(p, ev.clientX);
});
function trackUp(ev, cancelled) {
  const p = TG.p;
  if (!p || !TG.pts.delete(ev.pointerId)) return;
  TG.p = null; TG.pts.clear(); TG.ended = performance.now();
  if (ev.pointerType === "touch") tlHov.hidden = true;
  if (p.pinch) trackSettle();
  else if (p.moved) dragEnd(p, cancelled ? p.x : ev.clientX);
  else if (!cancelled) trackTap(p, p.hit, ev.clientX);
}
document.addEventListener("pointerup", (ev) => trackUp(ev, false));
document.addEventListener("pointercancel", (ev) => trackUp(ev, true));  // the browser scrolls the page instead
document.addEventListener("click", (ev) => {  // the click that follows a press: done already
  if (!TG.ended || !ev.detail || performance.now() - TG.ended > 350 || !ev.target.closest?.("#cams, #pbar")) return;
  TG.ended = 0; ev.stopPropagation(); ev.preventDefault();
}, true);

// ---- Two fingers: the moments under them stay under them
function pinchStart(p) {
  if (p.moved) { if (p.mode === "scrub") { TG.at = null; HS.on = false; HS.want = null; PLAY.grab = false; } else dragEnd(p, p.x); }
  const x = [...TG.pts.values()];
  p.moved = true; p.mode = null; hideTip(); tlHov.hidden = true;
  p.pinch = x.map((v) => trackTime(p, v)); p.gap = Math.abs(x[1] - x[0]) || 1;
}
function pinchMove(p) {
  const x = [...TG.pts.values()], r = trackEl(p)?.getBoundingClientRect(), [t0, t1] = p.pinch;
  if (!r || Math.abs(t1 - t0) < 1) return;
  const d = Math.max(24, Math.abs(x[1] - x[0])) * Math.sign(t1 - t0), wide = p.bar && !zoomFit();
  if (TG.stop) return;
  const len = trackSpan(p, (t1 - t0) / d * r.width);
  const mid = ((x[0] + x[1]) / 2 - r.left) / (r.width || 1), a = (t0 + t1) / 2 - mid * len;
  trackShow(p, a, a + len, wide);
}

// ---- The wheel, a trackpad: sideways (or with ⇧) slides, with ctrl (what a trackpad's pinch sends) zooms; up and down stays the page's
document.addEventListener("wheel", (ev) => {
  const T = trackOf(ev.target);
  if (!T) return;
  const px = ev.deltaMode === 1 ? 16 : 1, zoom = ev.ctrlKey || ev.metaKey, side = ev.shiftKey && !ev.deltaX ? ev.deltaY : ev.deltaX;
  if (!zoom && (!side || (!ev.shiftKey && Math.abs(side) <= Math.abs(ev.deltaY)))) return;
  ev.preventDefault();
  if (TG.p) return;
  hideTip();
  const w = trackEl(T)?.clientWidth || 1;
  if (trackFilm(T)) { if (!zoom) filmWheel(T, side * px, w); return; }
  if (PLAY.on) return;  // moving the period would stop it
  const R = TG.shown || trackRange(T);
  if (zoom) {
    const r = trackEl(T).getBoundingClientRect(), at = Math.max(0, Math.min(1, (ev.clientX - r.left) / w));
    trackZoom(T, R[0] + at * (R[1] - R[0]), Math.exp(Math.max(-50, Math.min(50, ev.deltaY * px)) * 0.01), R);
  } else { const d = side * px / w * (R[1] - R[0]); trackShow(T, R[0] + d, R[1] + d); }
  clearTimeout(TG.timer); TG.timer = setTimeout(trackSettle, 250);
}, { passive: false });
function filmWheel(T, dx, w) {  // the clock moves, as with a drag
  if (!TG.film) { TG.film = { x: 0, timer: 0 }; filmDragStart(T.room, T.of, 0, w); }
  TG.film.x -= dx;
  filmDragMove(TG.film.x);
  clearTimeout(TG.film.timer); TG.film.timer = setTimeout(filmWheelEnd, 200);
}
function filmWheelEnd() { clearTimeout(TG.film?.timer); TG.film = null; filmDragEnd(); }

// ---- The time under the pointer, just above the timeline, with a film where its camera has footage at that second, Frigate's or a clip of its
// own (a finger: while it drags along)
const tlHov = document.createElement("div");
tlHov.className = "tlhov"; tlHov.hidden = true;
document.body.append(tlHov);
document.addEventListener("pointermove", (ev) => {
  const p = TG.p, T = p ? (p.mode === "scrub" || (!p.moved && ev.pointerType !== "touch") ? p : null) : ev.pointerType !== "touch" ? trackOf(ev.target) : null;
  const el = T && !T.axis && !TG.film ? trackEl(T) : null, r = el?.getBoundingClientRect();
  const x = r ? Math.max(r.left, Math.min(r.right, ev.clientX)) : 0, t = r ? trackTime(T, x) : 0;
  if (!r || (t > nowS() && !p)) { tlHov.hidden = true; return; }
  const host = el.closest("dialog") || document.body;  // the viewer is in the top layer
  if (tlHov.parentNode !== host) host.append(tlHov);
  tlHov.innerHTML = hhmmss(Math.min(t, nowS())) + (T.room && hasFootage(T.room, t) ? ` ${ic("filmstrip")}` : "");
  tlHov.style.left = `${x}px`; tlHov.style.top = `${r.top}px`;
  tlHov.hidden = false;
}, { passive: true });
document.addEventListener("pointerleave", () => { tlHov.hidden = true; });
