// ---- A small window opened by a button (a <dialog class="sheet">): a sheet at the bottom of a phone, elsewhere a bubble under
// its button (over it where there is no room under). Modal, so it is above the viewer too; ✕, Escape or a tap outside closes it.
// Its button may be redrawn meanwhile: it is found again by `anchor()`.
const SHEETS = {};  // dialog id -> anchor()
function sheetOpen(id, anchor) {
  const d = $(id);
  SHEETS[id] = anchor;
  if (!d.open) d.showModal();
  sheetPlace(id);
}
const sheetClose = (id) => { if ($(id).open) $(id).close(); };
function sheetPlace(id) {
  const d = $(id), a = SHEETS[id]?.();
  if (!d.open) return;
  if (phoneMQ.matches || !a) { d.style.left = d.style.top = d.style.maxHeight = ""; return; }  // a phone: panel.css
  const r = a.getBoundingClientRect(), below = innerHeight - r.bottom - 16, above = r.top - 16;
  d.style.maxHeight = "";
  const h = d.scrollHeight, up = h > below && above > below;
  const low = Math.max(above, below) < Math.min(h, 260);  // neither has room (a phone on its side): over it, as high as the window
  d.style.maxHeight = `${low ? innerHeight - 16 : up ? above : below}px`;
  d.style.left = `${Math.max(8, Math.min(innerWidth - d.offsetWidth - 8, r.right - d.offsetWidth < 8 ? r.left : r.right - d.offsetWidth))}px`;
  d.style.top = `${Math.max(8, low ? innerHeight - d.offsetHeight - 8 : up ? r.top - d.offsetHeight - 8 : r.bottom + 8)}px`;
}
const sheetsPlace = () => { for (const id of Object.keys(SHEETS)) sheetPlace(id); };
addEventListener("resize", sheetsPlace);
addEventListener("scroll", sheetsPlace, { passive: true });
for (const d of document.querySelectorAll("dialog.sheet")) {
  d.addEventListener("click", (ev) => { if (ev.target === d || ev.target.closest(".sheet-x")) d.close(); });  // the backdrop, ✕
  d.addEventListener("keydown", (ev) => ev.stopPropagation());  // its keys aren't the page's, nor the viewer's under it
  d.addEventListener("close", () => { delete SHEETS[d.id]; });
}
