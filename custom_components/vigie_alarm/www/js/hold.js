// ---- Holding ◀ ▶ or ⏮ ⏭, on a card or in the viewer (and − + in the window that goes to a date, goto.js): step after step, as holding ← or → does, with a finger or the mouse.
// One step as it is pressed, the next after HOLD_FIRST ms, then one every HOLD_EVERY ms at most, and never before the last
// picture is shown: a step is a promise, settled once its picture is (false: there is none further, the hold ends).
// The hold is on a room and a direction, not on the button: each step redraws the card and replaces it, and a pressed
// button that is gone never gets the release. So the pointer is captured by an element that stays (the cards' box, the
// viewer).
const HOLD_FIRST = 400, HOLD_EVERY = 120, HOLD_WAIT = 4000;  // HOLD_WAIT: a picture that never comes doesn't hold the next one longer
let hold = null, holdUp = null;  // holdUp: a ◀ ▶ is pressed (0), or when it was released
async function holdSteps(step, on) {  // step() again and again while on() says so
  for (let n = 0; on(); n++) {
    const t = Date.now();
    const more = await Promise.race([Promise.resolve(step()).catch(() => false), sleep(HOLD_WAIT)]);
    if (more === false) return;
    await sleep(Math.max(0, t + (n ? HOLD_EVERY : HOLD_FIRST) - Date.now()));
  }
}
const holdStop = () => { hold = null; };
const HOLD_BTN = ".cam .view .step, [data-evnav], #zoom .znav, #ev-prev, #ev-next, #goto-dlg [data-gmin]";
document.addEventListener("pointerdown", (ev) => {
  holdStop();  // (a second finger too)
  holdUp = null;
  const b = ev.isPrimary && ev.button === 0 && ev.target.closest?.(HOLD_BTN);
  if (!b || b.disabled) return;
  const { nav: room, evnav, dir, gmin } = b.dataset, me = hold = {};
  const [box, step] = room ? ["cams", () => stepCard(room, +dir)] : evnav ? ["cams", () => stepEvent(evnav, +dir)] : gmin ? ["goto-dlg", () => gotoMinute(+gmin)]
    : ["zoom", { "zoom-prev": () => stepZoom(-1), "zoom-next": () => stepZoom(1), "ev-prev": () => zoomEvent(-1), "ev-next": () => zoomEvent(1) }[b.id]];
  holdUp = 0;
  try { $(box).setPointerCapture(ev.pointerId); } catch (_) {}
  holdSteps(step, () => hold === me);
});
for (const e of ["pointerup", "pointercancel"]) document.addEventListener(e, () => { holdStop(); if (holdUp === 0) holdUp = Date.now(); });
document.addEventListener("click", (ev) => {  // the click that follows is no other step, nor a click on what is there by then
  if (!ev.detail || holdUp == null || Date.now() - holdUp > 400) return;  // (detail 0: the keyboard's)
  holdUp = null;
  ev.stopPropagation(); ev.preventDefault();
}, true);
document.addEventListener("contextmenu", (ev) => { if (ev.target.closest?.(HOLD_BTN)) ev.preventDefault(); });  // a long press
addEventListener("blur", holdStop);
document.addEventListener("visibilitychange", () => { if (document.hidden) holdStop(); });
document.addEventListener("close", (ev) => { if (ev.target.matches?.("#zoom, #goto-dlg")) holdStop(); }, true);  // the viewer or the window closed
