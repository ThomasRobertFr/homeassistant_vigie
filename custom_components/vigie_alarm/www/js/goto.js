// ---- Going to a date (the period bar's calendar button): a small window (sheet.js) with a month, a dot under a day per kind of
// incident it had, then the day picked as a bar of its hours, with its sessions and incidents as on the timelines.
// A day keeps the time of day; the bar (a tap, a drag), − and + (held: again and again, hold.js) set it; a tap on an incident goes to its
// start. The cameras follow on release (period_bar.js gotoMoment); the window stays open to adjust.
const G = { t: 0, month: 0, drag: null, moved: false };  // t: the moment picked; month: the first day shown; moved: t changed, the cameras not yet
const nextDay = (d) => dayStart(d + 30 * HOUR);  // the start of the day after the one starting at d (of 23, 24 or 25 h)
function sameTime(t, day) {  // t's time of day on another day
  const a = new Date(t * 1000), b = new Date(day * 1000);
  return new Date(b.getFullYear(), b.getMonth(), b.getDate(), a.getHours(), a.getMinutes()).getTime() / 1000;
}
const monthStart = (t, n = 0) => { const d = new Date(t * 1000); return new Date(d.getFullYear(), d.getMonth() + n, 1).getTime() / 1000; };
function monthDays(m) {  // the days of the month starting at m, by weeks from Monday: null before the 1st
  const d = new Date(m * 1000), out = new Array((d.getDay() + 6) % 7).fill(null);
  for (let x = m, end = monthStart(m, 1); x < end; x = nextDay(x)) out.push(x);
  return out;
}
function dayKinds(d0, d1) {  // the colours of the incidents of [d0, d1), one per kind (its most severe), the most severe first
  const by = {};
  for (const x of sessionsIn(d0, d1 - 1)) for (const g of sessionSegments(x)) {
    if (!g.span || g.t1 <= d0 || g.t0 >= d1) continue;
    const r = spanRank(g.span), k = g.span.kind;
    if (!by[k] || r > by[k].r) by[k] = { r, c: segLook(x, g).c };
  }
  return Object.values(by).sort((a, b) => b.r - a.r).map((x) => x.c);
}
function gotoLimits() {  // [the first day, now]: the journal's, a day back at least
  const now = Date.now() / 1000;
  return [dayStart(Math.min(S?.sessions?.[0]?.started ?? now, now - 86400)), now];
}
const gotoOpen = () => $("goto-dlg").open;
function gotoShow() {
  const [a, b] = tlRange(), now = Date.now() / 1000;
  G.t = (zoomBarRoom() ? zoomMoment() : lastRoom && cursorOf(lastRoom)) || (PERIOD.live ? now : (a + b) / 2);
  G.month = monthStart(G.t); G.drag = null; G.moved = false;
  hideTip();
  sheetOpen("goto-dlg", () => $("p-goto"));
  gotoPaint(); sheetPlace("goto-dlg");
  $("p-goto").setAttribute("aria-expanded", "true");
  $("goto-cal").querySelector("[aria-pressed=true]")?.focus();
}
function gotoSet(t) {  // the moment picked, shown here; the cameras follow at gotoApply. false: at a limit
  const [lo, hi] = gotoLimits(), was = G.t;
  G.t = Math.max(lo, Math.min(hi, t));
  if (dayStart(G.t) !== dayStart(was)) G.month = monthStart(G.t);
  G.moved ||= G.t !== was;
  gotoPaint();
  return G.t === t;
}
function gotoApply() { if (G.moved) { G.moved = false; gotoMoment(G.t); } }
const gotoMinute = async (d) => gotoSet((Math.floor(G.t / 60) + d) * 60);
function gotoPut(id, html) { const el = $(id); if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; } }
function gotoPaint() {  // with the period bar too (renderPeriod): the hours to come go by
  if (!gotoOpen()) return;
  const [lo, now] = gotoLimits(), day = dayStart(G.t), end = nextDay(day), today = dayStart(now);
  $("goto-month").textContent = new Date(G.month * 1000).toLocaleDateString(LOC, { month: "long", year: "numeric" });
  $("goto-prev").disabled = G.month <= lo; $("goto-next").disabled = monthStart(G.month, 1) > now;
  const names = Array.from({ length: 7 }, (_, i) => new Date(2024, 0, 1 + i).toLocaleDateString(LOC, { weekday: "short" }).slice(0, 2));  // 1 January 2024: a Monday
  gotoPut("goto-cal", names.map((n) => `<span class="g-wd">${n}</span>`).join("") + monthDays(G.month).map((d) => {
    if (d == null) return `<span></span>`;
    const off = d < lo || d > now, n = new Date(d * 1000);
    return `<button data-gday="${d}"${off ? " disabled" : ""} class="${d === today ? "today" : ""}" aria-pressed="${d === day}" tabindex="${d === day ? 0 : -1}"`
      + ` aria-label="${esc(n.toLocaleDateString(LOC, { weekday: "long", day: "numeric", month: "long" }))}">${n.getDate()}`
      + `<i>${off ? "" : dayKinds(d, nextDay(d)).map((c) => `<u style="background:${c}"></u>`).join("")}</i></button>`;
  }).join(""));
  $("goto-day").textContent = new Date(day * 1000).toLocaleDateString(LOC, { weekday: "short", day: "numeric", month: "long" });
  $("goto-time").textContent = hm(G.t);
  $("goto-dlg").querySelector('[data-gmin="1"]').disabled = G.t + 60 > now;
  const pct = (t) => Math.max(0, Math.min(100, (t - day) / (end - day) * 100));
  gotoPut("goto-bar", sessionBands(day, end, pct) + (now < end ? `<div class="future" style="left:${pct(now).toFixed(2)}%"></div>` : "") + `<span class="capcur" style="left:${pct(G.t).toFixed(2)}%"></span>`);
  $("goto-bar").setAttribute("aria-valuetext", hm(G.t));
  gotoPut("goto-axis", niceAxis(day, end, pct, false));
  $("goto-hint").textContent = gotoHint(now - G.t);
}
function gotoHint(age) {  // what the retention keeps of a moment `age` s old, in words
  const R = S?.storage?.rules;
  if (!R) return "";
  return age <= R.full ? $t("Every image is kept.")
    : age <= R.thin_until ? $t`One image per camera every ${engSpan(R.thin_every)}, and those of events.`
    : age <= R.keep ? $t("Only the pictures of events and incidents are left.")
    : $t("Nothing is left of that time.");
}
const gotoBarAt = (x) => {  // the moment under x on the bar
  const r = $("goto-bar").getBoundingClientRect(), day = dayStart(G.t);
  return day + Math.max(0, Math.min(1, (x - r.left) / (r.width || 1))) * (nextDay(day) - day);
};
function gotoIncidentAt(x) {  // the start of the incident under a tap on the bar (6 px around it), the nearest, then the most severe; null: none
  const day = dayStart(G.t), end = nextDay(day), pad = 6 * (end - day) / ($("goto-bar").clientWidth || 1), t = gotoBarAt(x);
  const far = (i) => Math.max(0, i.t0 - t, t - i.t1);
  return spansIn(day, end - 1).filter((i) => far(i) <= pad).sort((p, q) => far(p) - far(q) || spanRank(q) - spanRank(p))[0]?.t0 ?? null;
}
$("p-goto").onclick = () => gotoShow();
$("goto-prev").onclick = () => { G.month = monthStart(G.month, -1); gotoPaint(); sheetPlace("goto-dlg"); };
$("goto-next").onclick = () => { G.month = monthStart(G.month, 1); gotoPaint(); sheetPlace("goto-dlg"); };
{
  const d = $("goto-dlg");
  d.addEventListener("close", () => { $("p-goto").setAttribute("aria-expanded", "false"); G.drag = null; gotoApply(); });
  d.addEventListener("click", (ev) => {
    const b = ev.target.closest("button");
    if (b?.dataset.gday) { gotoSet(sameTime(G.t, +b.dataset.gday)); $("goto-cal").querySelector("[aria-pressed=true]")?.focus(); }
    else if (b?.dataset.gmin) gotoMinute(+b.dataset.gmin);  // the keyboard's; a press is hold.js's
    else return;
    gotoApply();
  });
  d.addEventListener("pointerdown", (ev) => {
    if (!ev.isPrimary || ev.button || !ev.target.closest("#goto-bar")) return;
    G.drag = { x: ev.clientX, moved: false, from: G.t };
    $("goto-bar").setPointerCapture(ev.pointerId);
  });
  d.addEventListener("pointermove", (ev) => {
    if (!G.drag || !ev.isPrimary || (!G.drag.moved && Math.abs(ev.clientX - G.drag.x) < 4)) return;
    G.drag.moved = true;
    gotoBarSet(gotoBarAt(ev.clientX));
  });
  const gotoBarSet = (t) => { const day = dayStart(G.t); gotoSet(Math.min(Math.round(t / 60) * 60, nextDay(day) - 60)); };  // to the minute, within the day
  document.addEventListener("pointerup", (ev) => {
    if (!gotoOpen() || !ev.isPrimary) return;
    const g = G.drag; G.drag = null;
    if (g && !g.moved) { const i = gotoIncidentAt(ev.clientX); if (i != null) gotoSet(Math.max(i, dayStart(G.t))); else gotoBarSet(gotoBarAt(ev.clientX)); }
    gotoApply();
  });
  document.addEventListener("pointercancel", (ev) => {  // the browser scrolls the window instead
    if (!gotoOpen() || !ev.isPrimary) return;
    if (G.drag) { const t = G.drag.from; G.drag = null; gotoSet(t); G.moved = false; } else gotoApply();
  });
  d.addEventListener("keydown", (ev) => {
    const by = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[ev.key];
    if (!by) return;
    const b = ev.target.closest("[data-gday]");
    if (b) {  // from day to day; Enter picks
      ev.preventDefault();
      const [lo, hi] = gotoLimits(), a = new Date(+b.dataset.gday * 1000), to = new Date(a.getFullYear(), a.getMonth(), a.getDate() + by).getTime() / 1000;
      if (to < lo || to > hi) return;
      G.month = monthStart(to); gotoPaint(); sheetPlace("goto-dlg");
      $("goto-cal").querySelector(`[data-gday="${to}"]`)?.focus();
    } else if (ev.target.id === "goto-bar" && Math.abs(by) === 1) { ev.preventDefault(); gotoMinute(by * 5).then(gotoApply); }
  });
}
