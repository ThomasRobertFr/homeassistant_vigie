// ---- The film strip: while a camera plays or is paused, its card's timeline, and the period bar in the viewer that follows
// it, show only FILM_REAL s of playing around the clock (at the speed chosen: 1.5 min at 1×, 3 min at 2×…), whose line
// stays in the middle: the timeline slides under it. A drag slides it (the video follows, held, and goes on once
// released), a click brings that moment to the middle, a click on an event opens it as usual. The zoom button (the bar's,
// or the one over the end of a card's timeline) goes to the whole period and back, everywhere (to move far). The buttons
// that skip SKIP_REAL s of playing (playback.js) are over its ends (in the viewer, « » give way). ■: the period again.
// Drawn (period_bar.js drawBar, timeline.js timelineHtml) as a strip three times as wide as its timeline, cut at round
// moments, so its markup changes only once per width played; between two draws it is only moved (filmPlace, at each
// frame). One clock, so one position for all of them.
const FILM_REAL = 90;
const filmWide = () => FILM_REAL * PLAY.speed;  // s shown
const filmHalf = () => filmWide() / 2;
const FB = { full: false, any: false, was: false, pos: 0, frame: 0, at: 0, drag: null };  // full: zoomed out on the period; any: a strip is shown; was: the viewer's bar is one; pos: the moment in the middle, as drawn; at: ms of the last frame
const filmRoom = (room) => !FB.full && canSkip(room);  // its timeline is a strip
const filmAny = () => PLAY.on && PLAY.rooms.some(filmRoom);
const filmable = () => !!Z.follow && !!zoomBarRoom() && canSkip(Z.room);
const filmOn = () => filmable() && !FB.full;
const filmCut = () => (Math.floor(FB.pos / filmWide()) - 1) * filmWide();  // where the strip drawn starts: half a width fits on both sides of pos
function filmFull() {  // the zoom button: the whole period, or around the clock
  FB.full = !FB.full;
  fitBar(false); renderCams();
}
function filmClock() {  // the moment to show in the middle: the one dragged to, else the clock (it moves 4 times a second: in between, where it is by now)
  if (FB.drag) return FB.drag.at;
  const still = playHeld() || PLAY.hold;
  return PLAY.at + (still ? 0 : Math.min(0.5, (performance.now() - PLAY.last) / 1000) * PLAY.speed);
}
function filmMove() {  // pos towards the clock: a jump (a skip, a click) slides, a far one or a drag is at once
  const now = performance.now(), dt = now - FB.at, to = filmClock(), d = to - FB.pos;
  FB.at = now;
  FB.pos = FB.drag || dt > 300 || Math.abs(d) > filmWide() ? to : FB.pos + d * (1 - Math.exp(-dt / 70));
  if (filmOn()) { PV.a = FB.pos - filmHalf(); PV.b = FB.pos + filmHalf(); }
}
function filmSync() {  // before the timelines are drawn (drawBar, first in renderCams). True: the viewer's bar is a strip; its range set, or given back to the period
  if (!PLAY.on) FB.full = false;
  const any = filmAny(), on = filmOn();
  if (on) { pAnim++; if (!FB.was) pWide = false; }  // no re-fit meanwhile
  if (any) {
    if (!FB.any) FB.at = 0;
    filmMove();
    if (!FB.frame) FB.frame = requestAnimationFrame(filmTick);
  } else if (FB.drag) { clearTimeout(FB.drag.timer); FB.drag = null; PLAY.grab = false; }
  if (!on && FB.was) Object.assign(PV, fitTarget());
  FB.any = any; FB.was = on;
  $("pbar").classList.toggle("skips", filmable());
  $("pbar").classList.toggle("film", on);
  for (const [id, d] of [["film-back", -1], ["film-fwd", 1]]) {  // what they skip, at this speed
    const b = $(id), t = skipTip(d);
    if (b.dataset.tip !== t) { b.dataset.tipid = id; b.dataset.tip = t; b.setAttribute("aria-label", t); b.innerHTML = icSkip(d, skipBy()); }
  }
  return on;
}
function filmTick() {
  FB.frame = 0;
  if (!FB.any) return;
  if (!filmAny()) { drawBar(); return; }
  filmMove();
  if (filmOn() && $("ptrack").firstElementChild?.dataset.cut !== String(filmCut())) drawBar();  // past the strip drawn: the next one (the cards are drawn again 4 times a second)
  filmPlace();
  if (!FB.frame) FB.frame = requestAnimationFrame(filmTick);
}
function filmPlace() {
  for (const el of document.querySelectorAll(".fstrip")) {
    const x = `translateX(${(-(FB.pos - filmHalf() - el.dataset.cut) / (3 * filmWide()) * 100).toFixed(4)}%)`;
    if (el.style.transform !== x) el.style.transform = x;
  }
  for (const b of document.querySelectorAll(".film-t")) {  // the moment dragged to, on the timeline dragged
    const on = !!FB.drag && b.dataset.of === FB.drag.of;
    b.hidden = !on;
    if (on) b.textContent = hhmmss(FB.drag.at);
  }
}
const FILM_STEPS = [[30, 10], [60, 15], [120, 30], [300, 60], [600, 120], [900, 300], [1800, 600], [3600, 900], [7200, 1800], [10800, 3600]];  // s between two times written, between two ticks
function filmAxis(a, b, pct) {  // two to four times written in the width shown
  const [step, tick] = FILM_STEPS.find(([x]) => filmWide() / x <= 3.2) || FILM_STEPS.at(-1), off = -new Date(a * 1000).getTimezoneOffset() * 60;
  let out = "";
  for (let l = Math.ceil((a + off) / tick) * tick; l - off <= b; l += tick) {
    const t = l - off, x = pct(t).toFixed(2), mid = dayStart(t) === t;
    out += `<span class="tick" style="left:${x}%"></span>` + (l % step ? "" : `<span${mid ? ' class="day"' : ""} style="left:${x}%;top:4px">${mid ? shortDay(t) : step < 60 ? hhmmss(t) : hm(t)}</span>`);
  }
  return `<div class="fstrip" data-cut="${a}">${out}</div>`;
}
function filmHtml(h, cut, of = "bar") {  // the strip, the line in the middle, and the name of what goes on there (the bands' own names would slide away)
  const x = (S.sessions || []).find((y) => FB.pos >= y.started && FB.pos <= sessEnd(y));
  const g = x && sessionSegments(x).find((k) => FB.pos >= k.t0 && FB.pos <= k.t1), L = g && segLook(x, g);
  return `<div class="fstrip" data-cut="${cut}" data-wide="${filmWide()}">${h}</div>` + (L ? `<div class="${of === "bar" ? "sb" : "ss"} fname" style="--c:${L.c}"><span class="nm">${L.icon} ${esc(L.name)}</span></div>` : "")
    + `<span class="capcur" style="left:50%"></span><span class="bubble film-t" data-of="${of}" style="left:50%" hidden></span>`;
}
function filmEdges(pct) {  // a card's strip: outside the period dimmed (playing stays in it), what hasn't happened yet hatched
  const [s, e] = tlRange(), a = pct(s), b = pct(e), n = pct(nowS());
  return (a > 0 ? `<div class="dim" style="left:0;width:${a.toFixed(2)}%"></div>` : "") + (b < 100 ? `<div class="dim" style="left:${b.toFixed(2)}%;right:0"></div>` : "")
    + (n < 100 ? `<div class="future" style="left:${n.toFixed(2)}%"></div>` : "");
}
function filmSkips(room) {  // the skips over the ends of a card's timeline while it plays, and the zoom button
  return !canSkip(room) ? "" : [-1, 1].map((d) => `<button class="tlbtn ${d < 0 ? "l" : "r"}" data-pskip="${room}" data-dir="${d}" data-tipid="skip${d}-${esc(room)}" data-tip="${skipTip(d)}" aria-label="${skipTip(d)}">${icSkip(d, skipBy())}</button>`).join("") + filmButton(room);
}
function filmButton(room) {
  const t = FB.full ? $t("Zoom in: around the moment played") : $t("Zoom out: the whole period");
  return `<button class="tlbtn z" data-pfilm="${room}" data-tipid="film-${esc(room)}" data-tip="${t}" aria-label="${t}">${ic(FB.full ? "magnify-plus-outline" : "magnify-minus-outline")}</button>`;
}
const filmIn = (t) => { const [s, e] = tlRange(); return Math.max(s, Math.min(t, Math.min(e, nowS()) - 1)); };  // where playing can go
// A drag along a strip `w` px wide (`of`: the viewer's "bar", or the card's room), started at x
function filmDragStart(room, of, x, w) {
  FB.drag = { room, of, x0: x, at0: FB.pos, at: FB.pos, w: w || 1, moved: false, timer: 0, sent: 0 };
  PLAY.grab = true;  // held until it is released
  playTick();
}
function filmDragMove(x) {
  const d = FB.drag;
  if (!d) return;
  d.moved = true;
  d.at = filmIn(d.at0 - (x - d.x0) / d.w * filmWide());
  if (!d.timer) d.timer = setTimeout(filmSeek, Math.max(0, d.sent + DRAG_EVERY - Date.now()));
}
function filmSeek() {  // the clock where the drag is, at most every DRAG_EVERY ms (its last moment on release)
  const d = FB.drag;
  if (!d) return;
  d.timer = 0; d.sent = Date.now();
  capGoto(d.room, d.at); playTick();
}
function filmDragEnd() {
  const d = FB.drag;
  if (!d) return;
  clearTimeout(d.timer);
  if (d.moved) filmSeek();
  FB.drag = null; PLAY.grab = false; PLAY.last = performance.now();
  playTick();
}
for (const [id, d] of [["film-back", -1], ["film-fwd", 1]]) $(id).onclick = () => playSkip(Z.room, d);
// The viewer's bar (the cards' timelines: footage.js, their drag)
let filmPress = null;  // {id, x, left, w, zt, mk}
for (const el of [$("ptrack"), $("paxis")]) {  // before period_bar.js's own (included after): theirs don't see the film's
  el.addEventListener("pointerdown", (ev) => {
    if (!filmOn()) return;
    ev.stopImmediatePropagation(); ev.preventDefault();
    if (ev.button > 0 || !ev.isPrimary || FB.drag) return;
    tlHov.hidden = true;
    const r = $("ptrack").getBoundingClientRect();
    filmPress = { id: ev.pointerId, x: ev.clientX, left: r.left, w: r.width || 1, zt: ev.target.closest("[data-zt]")?.dataset.zt, mk: ev.target.closest(".mk, .ownclip.pick")?.dataset.t };
    el.setPointerCapture(ev.pointerId);
    filmDragStart(Z.room, "bar", ev.clientX, r.width);
  });
  el.addEventListener("pointermove", (ev) => {
    if (!filmPress) return;
    ev.stopImmediatePropagation();
    if (ev.pointerId === filmPress.id && (FB.drag?.moved || Math.abs(ev.clientX - filmPress.x) >= 4)) filmDragMove(ev.clientX);
  });
  for (const e of ["pointerup", "pointercancel"]) el.addEventListener(e, (ev) => {
    const p = filmPress, d = FB.drag;
    if (!p || ev.pointerId !== p.id) return;
    ev.stopImmediatePropagation();
    filmPress = null;
    filmDragEnd();
    if (!d || d.moved || e === "pointercancel") return;
    if (p.zt) { zoomPickEvent(+p.zt); return; }
    capGoto(Z.room, filmIn(p.mk ? +p.mk : d.at0 + ((p.x - p.left) / p.w * 2 - 1) * filmHalf()));
    playTick();
  });
}
