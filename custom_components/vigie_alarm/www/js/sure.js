// ---- "Are you sure?": a small window of the page's own, in place of the browser's confirm(). `text`: a question, then what it
// implies (shown under it, smaller); `yes`: what the button that does it says; `danger`: something is lost (in red, and Cancel
// has the focus). Resolves to true or false: Cancel, Escape and a click outside say no. Above any other window open.
let sureDone = null;
function sure(text, yes, { danger = false } = {}) {
  hideTip();
  sureDone?.(false);
  const d = $("sure-dlg"), [, q, more] = /^(.*?\?)\s+(.+)$/s.exec(text) || [null, text, ""];
  $("sure-q").textContent = q.replace(/\s\?$/, "\u00a0?");  // French: its "?" never alone on a line
  $("sure-more").textContent = more; $("sure-more").hidden = !more;
  $("sure-yes").textContent = yes;
  $("sure-yes").className = danger ? "danger" : "primary";
  if (!d.open) d.showModal();
  $(danger ? "sure-no" : "sure-yes").focus();
  return new Promise((done) => { sureDone = done; });
}
function sureEnd(ok) {
  const done = sureDone;
  sureDone = null;
  if ($("sure-dlg").open) $("sure-dlg").close();
  done?.(ok);
}
$("sure-yes").onclick = () => sureEnd(true);
$("sure-no").onclick = () => sureEnd(false);
$("sure-dlg").addEventListener("click", (ev) => { if (ev.target === $("sure-dlg")) sureEnd(false); });  // the backdrop
$("sure-dlg").addEventListener("close", () => { if (!$("sure-dlg").open) sureEnd(false); });  // Escape (not one asked again meanwhile)
$("sure-dlg").addEventListener("keydown", (ev) => ev.stopPropagation());  // its keys aren't the page's, nor the viewer's under it
