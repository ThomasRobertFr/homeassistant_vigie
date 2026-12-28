// ---- Tooltips: an element's data-tip (plain text, a line per \n) in a popup under it; data-tipid finds it again after a
// redraw. data-tip-html instead, for the few with a layout (an event's, a session's, an entity's): HTML whose every
// value its builder escapes.
const tip = $("tip"), TIPS = "[data-tip], [data-tip-html]"; let tipEl = null;
function showTip(el) {
  const html = el.dataset.tipHtml;
  tipEl = el; tip.hidden = false;
  tip.classList.toggle("text", html === undefined);
  if (html === undefined) tip.textContent = el.dataset.tip; else { tip.innerHTML = html; tickAgo(); }
  const r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.max(6, Math.min(innerWidth - w - 6, r.left + r.width / 2 - w / 2)) + "px";
  tip.style.top = (r.bottom + h + 10 < innerHeight ? r.bottom + 8 : Math.max(6, r.top - h - 8)) + "px";
}
// A touch screen: a tap is also a hover that never ends. A tapped button's tip (it only names what the tap just
// did) goes after 3 s; any other tip (a marker's details, a setting's help) stays until the next tap. With a mouse,
// a tip stays while hovered.
let touchAt = 0, tipTimer = 0;
document.addEventListener("pointerdown", (ev) => { touchAt = ev.pointerType === "touch" ? Date.now() : 0; }, true);
function hideTip() { clearTimeout(tipTimer); tip.hidden = true; tipEl = null; }
document.addEventListener("mouseover", (ev) => {
  const el = ev.target.closest?.(TIPS);
  if (el) {
    showTip(el);
    clearTimeout(tipTimer);
    if (Date.now() - touchAt < 1500 && el.closest("button, [role=slider]")) tipTimer = setTimeout(hideTip, 3000);
  }
  const m = ev.target.closest?.(".tl .m[data-tl]");  // a click is likely: have its picture signed
  if (m && S) {
    const e = cardOf(m.dataset.tl)?.history.find((h) => String(h.t) === m.dataset.t);
    if (e) { const { files, def } = evFiles(e); signedNow(files[def], false); }
  }
});
document.addEventListener("mouseout", (ev) => { if (ev.target.closest?.(TIPS)) hideTip(); });
let tipX = -1, tipY = -1;  // the pointer
for (const e of ["mouseover", "mousemove"]) document.addEventListener(e, (ev) => { tipX = ev.clientX; tipY = ev.clientY; }, { passive: true });
function keepTip() {  // the page was redrawn: the popup goes on with (and as) the element that replaced its own, under the pointer
  if (!tipEl || (tipEl.isConnected && tipEl.getClientRects().length)) return;  // not redrawn (the settings, a card that kept its element), nor hidden (⏭ once it plays): it stays
  const el = document.elementFromPoint(tipX, tipY)?.closest(TIPS);
  if (el && el.dataset.tipid === tipEl.dataset.tipid) showTip(el); else { tip.hidden = true; tipEl = null; }
}
