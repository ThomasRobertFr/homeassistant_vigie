// ---- The period: the camera timelines cover a start and an end, always shown in the period bar (#pbar). By default
// the live preset, the last `panel.timeline_hours` (3 h) (`last`: its start slides with now; the bar's live button); a
// drag, a zoom, a session (journal or bar) make it a chosen period; closing that session, or live, go back to it.
// The header's timeline-clock button pins / unpins the bar to the top.
let PERIOD = { s: 0, e: 0, live: true, sid: null, last: true };  // live: the end follows now; sid: the journal session it still matches
const PV = { a: 0, b: 0 };    // what the period bar shows (its zoom)
const HOUR = 3600, MIN_SPAN = 300;
const nowS = () => Math.floor(Date.now() / 30000) * 30;  // rounded so the markup stays the same between polls
function tlRange() {  // [start, end] of the camera timelines
  const now = nowS();
  if (PERIOD.last) return [now - tlHours() * 3600, now];
  return [PERIOD.s, PERIOD.live ? Math.max(now, PERIOD.s + MIN_SPAN) : PERIOD.e];
}

// ---- The period bar (#pbar): on the page every zone's timeline together (timeline.js houseTrack), in a camera's viewer that zone's
// (zoneTrack). It shows the period alone, edge to edge, as the cards do, or zoomed out, some room on each side of it: a tenth of the bar's
// width more at each press of the zoom-out button (pPad), then twice as much time, up to 24 h (zoomSpans); the zoom-in one goes back. The period is then a window with two
// handles (drag them, or the window; ←/→ on a focused handle: 5 min, with ⇧: 1 h). The room stays the same when the period moves.
// While a handle is dragged the bar stays put (else the
// handle runs away from the pointer); the period is centred again on release. While a video plays in the viewer, the bar shows the moments
// around the clock: film_bar.js. Its gestures, the cards' too: tracks.js.
let pSnap = { s: false, e: false }, pAnim = 0, pFitting = false, pFrame = 0;  // pFitting: its zoom is sliding to the period's (fitBar)
let pPad = 0, pMoved = false;  // pPad: the room before the period, and after it, as a share of the bar (0: none); pMoved: slid away from the period (tracks.js)
const PADS = [0, 0.1, 0.2, 0.3, 0.4], DAY_VIEW = 24 * HOUR, VIEW_MAX = 7 * DAY_VIEW;  // the steps; then twice as much shown at each, up to 24 h; at most a week
const zoomFit = () => pPad === 0;
const viewSpan = (pad) => { const [s, e] = tlRange(); return (e - s) / (1 - 2 * pad); };
function zoomSpans() {  // what the bar shows at each step, in s, from the period alone
  const L = PADS.map(viewSpan).filter((x, i) => !i || x <= VIEW_MAX);
  while (L.at(-1) < DAY_VIEW) L.push(Math.min(DAY_VIEW, L.at(-1) * 2));
  return L;
}
const zoomMax = () => Math.max(SPAN_MAX, zoomSpans().at(-1));  // the most it shows: with a pinch (tracks.js), further than the buttons
const padOf = (span) => Math.max(0, (1 - viewSpan(0) / span) / 2);  // the room on each side when the bar shows `span` s
function zoomStep(d) {  // pPad once zoomed out (d > 0) or in by a step; null: no further
  const L = zoomSpans(), now = viewSpan(pPad), to = d > 0 ? L.find((x) => x > now * 1.01) : L.findLast((x) => x < now / 1.01);
  return to == null ? null : padOf(to);
}
function pStop() { pAnim++; pFitting = false; }  // stops a re-fit in progress
function periodDay(t) {  // "Today", "Yesterday", "Thu 27 Nov"
  const k = Math.round((dayStart(Date.now() / 1000) - dayStart(t)) / 86400);
  return k === 0 ? $t("Today") : k === 1 ? $t("Yesterday") : sessionDay(t);
}
function periodDayShort(t) {  // phones: "" (today), "Yest.", "Thu 27"
  const k = Math.round((dayStart(Date.now() / 1000) - dayStart(t)) / 86400);
  if (k === 0) return "";
  if (k === 1) return $t("Yest.");
  const d = new Date(t * 1000);
  return `${d.toLocaleDateString(LOC, { weekday: "short" })} ${d.getDate()}`;
}
const dayBoth = (t, trailing = " ") => {  // both forms, CSS shows one (.dl wide, .ds phones)
  const sh = periodDayShort(t);
  return `<span class="dl">${esc(periodDay(t))}${trailing}</span><span class="ds">${sh ? esc(sh) + trailing : ""}</span>`;
};
function setPeriod(s, e, o = {}) {
  // o.sid: the journal session it comes from; o.live: the end follows now (default: when e is now);
  // o.playing: playing goes on; o.refit (default true): re-fit the bar's zoom; o.render (default true): redraw and fetch
  const now = nowS();
  e = Math.min(e, now);
  const live = o.live ?? e >= now - 30;
  s = Math.min(s, e - MIN_SPAN);
  let sid = o.sid ?? null;
  if (o.sid === undefined && selectedSession) {  // still exactly the session opened in the journal?
    const x = (S?.sessions || []).find((y) => y.id === selectedSession);
    if (x && x.started === s && (x.ended == null ? live : !live && x.ended === e)) sid = x.id;
  }
  PERIOD = { s, e, live, sid, last: !!o.last };
  if (!o.playing) playStop();
  if (o.refit !== false) fitBar();
  if (o.render !== false) { renderCams(); load(); }
}
const EDGE_PX = 34;  // what ⏮ or ⏭ covers of a card's timeline (27 px, panel.css .tlbtn), and half an event's mark
let cardWidth = 360;
const cardW = () => cardWidth;  // a card's timeline, in px (they are all as wide), as last measured
function cardMeasure() { return (cardWidth = [...document.querySelectorAll(".cam .tlb > .tl")].find((el) => el.clientWidth)?.clientWidth || cardWidth); }
const edgeShare = () => Math.min(0.2, EDGE_PX / cardMeasure());  // the same, as a share of a card's timeline
function periodAround(t0, t1, live) {  // [start, end] of the period that shows a session or a span: some room on each side, clear of ⏮ ⏭ (none
  // after now), and at least MIN_SPAN
  const now = nowS(), k = edgeShare(), len = t1 - t0;
  const e = live ? now : Math.min(now, Math.ceil(t1 + Math.max(len * k / (1 - 2 * k), (MIN_SPAN - len) / 2)));
  return [Math.floor(Math.min(t0 - (e - t0) * k / (1 - k), e - MIN_SPAN)), e];
}
function sessionPeriod(x, o = {}) {  // the period becomes a session's
  const live = x.ended == null;
  setPeriod(...periodAround(x.started, sessEnd(x), live), { sid: x.id, live, ...o });
}
function periodHold(t, o = {}) {  // the period moves to a moment outside it, keeping its length (o.min: at least that long)
  const [a, b] = tlRange(), len = Math.max(b - a, o.min || 0);
  if (!t || (t >= a && t <= b)) return;
  const e = Math.min(nowS(), t + len / 2);
  setPeriod(e - len, e, o);
}
const FOLLOW_MARGIN = 0.1;
function periodFollow(t) {  // ⏮ ⏭ to a moment: the period slides just enough to keep it in sight, a tenth of its length left beyond it (clear of the buttons; never
  // past now). A session's own period moves only for a moment outside it.
  const [a, b] = tlRange(), len = b - a, now = nowS(), m = len * FOLLOW_MARGIN, edge = PERIOD.sid ? 0 : m - 1;
  if (!t || PLAY.on || (t >= a + edge && (t <= b - edge || PERIOD.live))) return;  // playing: the period follows the clock (playback.js)
  const e = t < a + edge ? t - m + len : Math.min(now, t + m);
  setPeriod(e - len, e, { last: e >= now && Math.abs(len - tlHours() * HOUR) < 60 });  // back where the live preset is: live again
}
function lastHours(o = {}) {  // back to the live preset
  const now = nowS();
  setPeriod(now - tlHours() * 3600, now, { live: true, sid: null, last: true, ...o });
}
function fitTarget() {  // what the bar shows: the period, with the room pPad gives on each side; what would be to come goes before it
  pPad = Math.min(pPad, padOf(zoomMax()));  // a longer period: no further than that
  const [s, e] = tlRange(), len = viewSpan(pPad), b = Math.min(e + pPad * len, Math.max(e, nowS() + pPad * AHEAD * len));
  return { a: zoomFit() ? s : b - len, b };
}
const AHEAD = 0.25;  // the room after now, as a share of the room asked: enough to hold the end's handle
function fitBar(animate = true) {
  pStop(); pMoved = false;
  const T = fitTarget(), id = pAnim;
  if (!animate || !PV.b) { PV.a = T.a; PV.b = T.b; return; }
  pFitting = true;
  const A = { ...PV }, t0 = performance.now();
  const step = (now) => {
    if (id !== pAnim) return;
    const k = Math.min(1, (now - t0) / 260), f = 1 - Math.pow(1 - k, 3);
    PV.a = A.a + (T.a - A.a) * f; PV.b = A.b + (T.b - A.b) * f;
    pFitting = k < 1;
    drawBar();
    if (k < 1) requestAnimationFrame(step); else ensureMotion();  // what waited for it
  };
  requestAnimationFrame(step);
}
function periodFetchRange() {  // what the bar may show: the events to fetch (vigie_alarm/state since / until)
  const T = fitTarget(), [s, e] = tlRange(), pad = Math.max(1800, (e - s) * 0.35);  // a margin's events too (the viewer's arrows)
  const a = Math.min(PV.a || T.a, T.a, s - pad), b = Math.max(PV.b, T.b, e + pad);
  return { since: Math.floor(a / 600) * 600, until: PERIOD.live ? null : Math.ceil(b / 600) * 600 + 600 };
}

function renderPeriod() {  // the bar and its live button (with renderCams: every poll, every change)
  updatePbarStuck();
  if (PERIOD.last) { const [s0, e0] = tlRange(); Object.assign(PERIOD, { s: s0, e: e0, live: true }); }
  $("p-live").classList.toggle("on", PERIOD.last);
  const from = PERIOD.sid && (S?.sessions || []).find((x) => x.id === PERIOD.sid);
  const over = from && PERIOD.live && from.ended != null;  // it was disarmed meanwhile
  if (over) { PERIOD.live = false; PERIOD.e = from.ended; }
  if (from && PERIOD.s < from.started) [PERIOD.s, PERIOD.e] = periodAround(from.started, sessEnd(from), PERIOD.live);  // its room follows: it goes on, or ended just now
  if (over) fitBar();
  if (PERIOD.live) PERIOD.e = nowS();
  if (!PV.b) fitBar(false);
  const [s, e] = tlRange(), sameDay = dayStart(s) === dayStart(e);
  $("p-when").innerHTML = `<span>${dayBoth(s)}${hm(s)} →</span> <span>${PERIOD.live ? `<span class="pill sm info">${ic("broadcast")} ${$t("now")}</span>` : `${sameDay ? "" : dayBoth(e)}${hm(e)}`}</span>`;
  $("p-dur").textContent = "· " + dur(e - s);
  const sess = S?.sessions || [];
  const match = PERIOD.sid && sess.find((x) => x.id === PERIOD.sid);
  $("p-match").innerHTML = match ? `<span class="pill sm info">${sessionIcon(match)} ${$t`${esc(sessionName(match))} session`}</span>` : "";
  drawBar();
  gotoPaint();
}
// Pinned (the header's timeline-clock button, once in period mode), the bar sticks under the header; once stuck (the marker just
// above it went under the header), it gets a shadow.
// Not on a phone on its side: too low for it. --pbar-h: what it covers under the header (0 when it doesn't
// stick), for what scrolls to just under it (the journal's detail).
let hdrH = 0, pPinned = false;
const lowMQ = matchMedia("(max-height: 500px)");
function updatePbarStuck() {
  const bar = $("pbar"), tb = $("tl-period"), sticks = pPinned && !lowMQ.matches;
  bar.classList.toggle("pinned", sticks);
  tb.classList.toggle("on", pPinned);
  tb.classList.toggle("pinned", pPinned);
  bar.classList.toggle("stuck", sticks && !!bar.offsetParent && $("pbar-top").getBoundingClientRect().top < hdrH + 4);  // the bar (2 px below the marker) sticks 6 px under the header
  pbarRoom();
}
function pbarRoom() {
  const bar = $("pbar"), root = document.documentElement.style, sticks = bar.classList.contains("pinned");
  if (bar.closest("#zoom") || !bar.offsetParent) return;  // in a camera's viewer: the page's comes back with it
  root.setProperty("--pbar-h", sticks ? `${Math.ceil(bar.offsetHeight) + 6}px` : "0px");
}
new ResizeObserver(pbarRoom).observe($("pbar"));
lowMQ.addEventListener("change", updatePbarStuck);
function hdrRoom() {
  hdrH = document.querySelector("header").offsetHeight;
  document.documentElement.style.setProperty("--hdr-h", `${hdrH}px`);
  updatePbarStuck();
}
new ResizeObserver(hdrRoom).observe(document.querySelector("header"));
addEventListener("scroll", updatePbarStuck, { passive: true });

const barW = () => $("ptrack").clientWidth || 600;
const barBands = (w) => ({ icon: 1700 / w, name: 9000 / w });  // px an icon and a name need, in % of it
function barCursor() {  // the moment the page's bar has its line at: the one dragged to, the one played, else the one every camera shows (null: they differ, or live)
  if (TG.at != null) return TG.at;
  if (PLAY.on) return PLAY.at;
  const L = recRooms().map(cursorOf);
  return L.length && L.every((t) => t != null && Math.abs(t - L[0]) < 1) ? L[0] : null;
}
function drawBar() {
  if (!S) return;
  const film = filmSync(), now = nowS();  // a video playing in the viewer: a strip around the clock (film_bar.js)
  if (!film && !pFitting && !pMoved && TG.p?.mode !== "window") Object.assign(PV, fitTarget());  // the period slides with now
  const tr = $("ptrack"), [s, e] = tlRange(), va = film ? filmCut() : PV.a, vb = film ? va + 3 * filmWide() : PV.b;
  const zr = zoomBarRoom(), zc = zr && cardOf(zr), wide = !zoomFit() && !film;  // zc: in a camera's viewer, that zone
  const raw = (t) => (t - va) / (vb - va) * 100, a = raw(s), b = raw(e), cl = (x) => Math.max(0, Math.min(100, x)), f = (x) => cl(x).toFixed(2);
  tr.classList.toggle("zt", !!zc);
  let under = "", over = "";  // zoomed out: the period as a window with its handles, the rest dimmed
  if (wide) {
    const edge = (which, t, x, off, label) => `<div class="h${pSnap[which] ? " snap" : ""}${off ? " off" : ""}" data-pdrag="${which}" tabindex="0" role="slider" aria-label="${label}" aria-valuetext="${t}" style="left:${f(x)}%"></div>`;
    under = `<div class="win" data-pdrag="m" style="left:${f(a)}%;width:${(cl(b) - cl(a)).toFixed(2)}%"></div>`;
    over = `<div class="dim" style="left:0;width:${f(a)}%"></div><div class="dim" style="left:${f(b)}%;right:0"></div>`
      + edge("s", hm(s), a, a < 0, $t("start of the period")) + edge("e", PERIOD.live ? $t("now") : hm(e), b, b > 100, $t("end of the period"));
  }
  const opts = { over, bands: barBands(film ? 3 * barW() : barW()), out: wide ? (t) => t < s - 1 || t > e + 60 : null };
  let h = under + (zc ? zoneTrack(zc, va, vb, film ? 3 * barW() : barW(), { ...opts, sel: Z.evT, id: "z", tab: false,
    cursor: film ? null : TG.at ?? ZS.show ?? (Z.capt ? Z.capt.at : Z.foot || null) })  // the capture image, or the footage's moment (footage.js); a drag: under the pointer
    : houseTrack(va, vb, film ? 3 * barW() : barW(), { ...opts, cursor: barCursor() }));
  if (TG.p?.mode === "window") {
    const bubble = (x, t) => `<span class="bubble" style="left:${Math.max(4, Math.min(96, x)).toFixed(2)}%">${t}</span>`;
    if (TG.p.edge !== "e") h += bubble(a, hm(s));
    if (TG.p.edge !== "s") h += bubble(b, PERIOD.live ? $t("now") : hm(e));
  }
  for (const w of document.querySelectorAll("#pbar [data-pzoom]")) {  // zoom out, zoom in; while a video plays in the viewer: the whole period, or around the clock
    const out = +w.dataset.pzoom > 0, play = filmable();
    const t = play ? (out ? $t("Zoom out: the whole period") : $t("Zoom in: around the moment played")) : out ? $t("Zoom out: more before and after the period") : $t("Zoom in: less before and after the period");
    if (w.dataset.tip !== t) { w.dataset.tip = t; w.setAttribute("aria-label", t); }
    w.disabled = play ? out === FB.full : zoomStep(+w.dataset.pzoom) == null;
  }
  if (film) h = filmHtml(h, va);
  if (tr.dataset.html === h) { if (film) filmPlace(); return; }  // unchanged: the hover (tooltips) and the focus stay
  const focused = document.activeElement?.closest?.("#ptrack") ? document.activeElement.dataset.pdrag : null;
  tr.dataset.html = h; tr.innerHTML = h;
  if (focused) tr.querySelector(`[data-pdrag="${focused}"]`)?.focus();
  const pct = tlPct(va, vb);
  $("paxis").innerHTML = film ? filmAxis(va, vb, pct) : niceAxis(va, vb, pct, !wide, PERIOD.live ? $t("now") : "");  // the period's start and end labelled at the edges
  if (film) filmPlace();
  keepTip();
}

function pSnapTo(t, which) {  // to a session's or an incident's edge, or now, within 9 px; else to the minute (5 min zoomed out)
  const thr = 9 * (PV.b - PV.a) / ($("ptrack").clientWidth || 1), now = nowS();
  const cands = [now, ...(S?.sessions || []).flatMap((x) => [x.started, sessEnd(x)]), ...spansIn(PV.a, PV.b).flatMap((i) => [i.t0, i.t1])];
  let best = null;
  for (const c of cands) if (Math.abs(c - t) < thr && (best == null || Math.abs(c - t) < Math.abs(best - t))) best = c;
  pSnap[which] = best != null;
  if (best != null) return best;
  const unit = PV.b - PV.a > 12 * HOUR ? 300 : 60;
  return Math.round(t / unit) * unit;
}
const pRedraw = () => { if (!pFrame) pFrame = requestAnimationFrame(() => { pFrame = 0; renderCams(); }); };
$("ptrack").addEventListener("keydown", (ev) => {
  const k = ev.target.dataset?.pdrag;
  if ((k !== "s" && k !== "e") || (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight")) return;
  ev.preventDefault();
  const d = (ev.key === "ArrowLeft" ? -1 : 1) * (ev.shiftKey ? HOUR : 300), [s, e] = tlRange();
  if (k === "s") setPeriod(s + d, e); else setPeriod(s, Math.max(e + d, s + MIN_SPAN));
});
document.querySelectorAll("#pbar [data-pzoom]").forEach((b) => b.onclick = () => {
  if (filmable()) { filmFull(); return; }
  const to = zoomStep(+b.dataset.pzoom);
  if (to == null) return;
  pPad = to;
  fitBar(); drawBar(); load();
});
$("tl-period").onclick = () => { pPinned = !pPinned; updatePbarStuck(); };  // pins / unpins the bar to the top

// Go to a date and a time (the calendar button): the period moves around that moment, its length kept, and every camera
// shows it, synced or not; in a camera's viewer, that camera alone. The window that picks it: goto.js.
function gotoMoment(t, { rooms = recRooms(), center = true } = {}) {
  const [a, b] = tlRange(), len = b - a, now = nowS();
  t = Math.min(t, now);
  if (center || t < a || t > b) { const e = Math.min(now, t + len / 2); setPeriod(e - len, e, { sid: null, render: false }); }
  if (zoomBarRoom()) { load(); return zoomPickMoment(t); }
  playStop();
  const shown = rooms.map((r) => capShow(r, t));
  renderCams(); load();
  return Promise.all(shown).then(() => renderCams());
}

// The live button: back to the live preset, the last `panel.timeline_hours` (3 h), its start sliding with now,
// and every card's cursor back to now (live), the film stopped.
$("p-live").onclick = () => {
  if (selectedSession && journalTab === "sessions") { selectedSession = null; renderJournal(); }  // the session no longer drives the period
  const zoomed = zoomBarRoom();  // the button of the viewer's bar: the viewer goes live too
  if (zoomed) Z.follow = false;  // the film's end must not bring the viewer back to its last image
  playStop();
  Object.keys(view).forEach(toLive);
  lastHours();
  renderCams();
  if (zoomed) zoomToLive(zoomed);
};
