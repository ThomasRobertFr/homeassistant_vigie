// ---- Camera health: each camera's image requests and capture slots over time (vigie_alarm/camera_health: health.py,
// core/cam_metrics.py, one bucket per camera and minute, binned by the server). Two views:
// - Vigie tools › Monitoring › Camera health: a strip per camera over 6 h, 24 h, 7 d or 30 d (about 100 bins), the
//   neighbouring bins in the same state merged into one segment. The pointer's position picks a moment (no bin to aim
//   at): a cursor on every strip, and that moment for every camera in the panel below; a click pins it (Zoom in, Unpin).
//   Each camera's name sits on its strip's start. With nothing hovered or pinned, the panel shows the whole period,
//   each camera with what it does now when something is wrong (vigie_alarm/state's `images`, the engine's lost cameras).
//   Then the period's worst moments (a click zooms on one).
// - the camera timelines (main page): a thin line under each, only where something went wrong.
// Colours: the theme's (HA's success, warning, error, disabled, deep orange colours: applyTheme). Failed requests: the
// error colour lightened, as is, darkened by their share of the bin (under 5 %, under 25 %, more); ping down, a deep
// orange band along the top. Frigate's missing footage (a camera with `frigate`; measured by Vigie ~10 min later:
// frigate.py): an amber band along the bottom, higher with its share of the bin. It isn't in the bin's state (hState):
// the camera timelines draw it from Frigate itself (timeline.js recGaps). A ruler under each strip ticks every bar; the hovered bar glows, the pinned one is boxed.
// Durations are histograms (the answer's `edges`): a percentile reads "≤ its bucket's upper edge". The text is kept
// short: the legend's red shades explain themselves in its tooltip.
// Alignment: a segment is `flex: <its bins>` with nothing else taking width (no border, gap or separator), so bin i
// spans exactly [i/n, (i+1)/n] of the strip, the same maths as the pointer (hBinAt), the glow, the pin and the ruler.

const HEALTH_RANGES = [["6 h", 6 * 3600, 180], ["24 h", 86400, 900], ["7 d", 7 * 86400, 7200], ["30 d", 30 * 86400, 21600]];
const HEALTH_REFRESH = 60e3;  // ms: a new minute is written every minute
const HEALTH = { range: 0, zoom: null, data: null, key: "", at: 0, busy: false, drawn: "", pin: null, hover: null, detHtml: "" };
try { HEALTH.range = Math.max(0, Math.min(3, +(localStorage.getItem("vigie_health_range") ?? 0))); } catch (_) {}

function healthWindow() {  // {since, until, step} of the card: the range picked, ending with the current bin; or a zoom
  if (HEALTH.zoom) return HEALTH.zoom;
  const [, span, step] = HEALTH_RANGES[HEALTH.range];
  const until = Math.ceil((Date.now() / 1000 + 1) / step) * step;
  return { since: until - span, until, step };
}
const hStepFor = (span) => { const s = Math.max(60, Math.ceil(span / 100 / 60) * 60); return s > 3600 ? Math.ceil(s / 3600) * 3600 : s; };

async function loadHealth(force = false) {
  const w = healthWindow(), key = `${w.since}|${w.until}|${w.step}`;
  if (HEALTH.busy || (!force && key === HEALTH.key && Date.now() - HEALTH.at < HEALTH_REFRESH)) return;
  HEALTH.busy = true;
  try {
    HEALTH.data = await ws({ type: "vigie_alarm/camera_health", ...w });
    HEALTH.error = null;
  } catch (e) { HEALTH.error = e.message || String(e); }
  finally { HEALTH.key = key; HEALTH.at = Date.now(); HEALTH.busy = false; }
  HEALTH.drawn = "";
  renderCamStats();
}

// ---- one bucket
const hSum = (a) => (a || []).reduce((x, y) => x + y, 0);
function hPct(hist, q, edges) {  // the q-th percentile of a duration histogram, as text ("≤0.25 s")
  const n = hSum(hist);
  if (!n) return null;
  let acc = 0;
  for (let i = 0; i < hist.length; i++) {
    acc += hist[i];
    if (acc >= q * n) return i < edges.length ? `≤${edges[i]} s` : `>${edges[edges.length - 1]} s`;
  }
  return null;
}
function hCounts(b) {
  const d = b?.d || [0, 0], h = b?.h || [0, 0];
  return { ok: d[0] + h[0], ko: d[1] + h[1], slots: (b?.s || 0) + (b?.m || 0), priv: b?.p || 0, down: b?.x || 0 };
}
const hRate = (ok, ko) => ok + ko === 0 ? null : ko ? Math.floor(1000 * ok / (ok + ko)) / 10 : 100;  // never "100" with a failure
function hState(b, ran) {  // a bin's state: its class on the strip
  if (!ran) return "h-nd";
  if (!b) return "h-idle";
  const { ok, ko, slots, priv } = hCounts(b);
  if (ko) { const s = ko / (ok + ko); return s >= 0.25 ? "h-bad3" : s >= 0.05 ? "h-bad2" : "h-bad1"; }
  if (slots) return "h-warn";
  if (ok) return "h-ok";
  return priv ? "h-off" : b.f?.[0] ? "h-ok" : "h-idle";  // not captured but recorded by Frigate: fine
}
const hMissing = (b) => { const [got, miss] = b?.f || [0, 0]; return miss ? miss / (got + miss) : 0; };  // the share of Frigate's footage missing
const HEALTH_ERRORS = { timeout: "timeout", empty: "empty image", hd_busy: "HD frame still running" };
const hSpan = (s) => s % 86400 === 0 ? `${s / 86400} d` : s % 3600 === 0 ? `${s / 3600} h` : `${Math.round(s / 60)} min`;
const hWhen = (t0, t1) => `${shortDay(t0)} ${hm(t0)}–${dayStart(t0) === dayStart(t1 - 1) ? "" : shortDay(t1) + " "}${hm(t1)}`;
function hProblems(b) {  // what went wrong in a bucket, in words ("" when nothing)
  const errs = Object.entries(b?.e || {}).sort((x, y) => y[1] - x[1]).map(([k, n]) => `${HEALTH_ERRORS[k] || k} ${n}`);
  return [errs.length && errs.join(", "), b?.s && `${b.s} skipped`, b?.m && `${b.m} missed`,
    b?.p && `${b.p} private`, b?.x && `ping down ${b.x} min`,
    b?.f?.[1] && `footage missing ${dur(b.f[1])}`].filter(Boolean).join(" · ");
}
function hTip(b, ran, mins, edges, title) {  // a bucket's details as tooltip lines (the timelines' line)
  const out = [title];
  if (!ran) return out.concat("No data: Vigie wasn't running").join("\n");
  if (!b) return out.concat("No request").join("\n");
  for (const [name, c, hist] of [["Direct", b.d, b.dt], ["HD", b.h, b.ht]]) {
    if (c && c[0] + c[1]) out.push(`${name} ${hRate(c[0], c[1])} % ok of ${c[0] + c[1]} · median ${hPct(hist, 0.5, edges) || "—"}, p95 ${hPct(hist, 0.95, edges) || "—"}`);
  }
  if (b.f) out.push(`Frigate footage ${hRate(...b.f)} %`);
  const p = hProblems(b);
  if (p) out.push(p);
  if (ran < mins) out.push(`Vigie ran ${ran} of ${mins} min`);
  return out.join("\n");
}

// ---- the card (Vigie tools › Monitoring)
function healthNow(c) {  // what the camera is doing now, when something is wrong: one pill, the details in its tooltip
  const im = c.images || {}, now = Date.now() / 1000, tips = [], kn = (k) => k === "hd" ? "HD" : k;
  let cls = "", label = "";
  const back = Object.entries(im.backoff_until || {}), fails = Object.entries(im.fails || {}).filter(([, n]) => n);
  if (S.engine.lost.includes(c.room)) { cls = "bad"; label = "lost"; tips.push("Lost: it stopped answering its ping while armed"); }
  else if (c.privacy?.state === "on") { label = "private"; tips.push("Privacy on: not captured"); }
  if (back.length) { cls = cls || "warn"; label = label ? `${label} · paused` : `paused ${dur(Math.max(...back.map(([, t]) => t)) - now)}`; }
  for (const [k, t] of back) tips.push(`${kn(k)} images paused for ${dur(t - now)} after failures`);
  if (!back.length && fails.length) { cls = cls || "warn"; label = label || `${fails.reduce((a, [, n]) => a + n, 0)} failed in a row`; }
  for (const [k, n] of fails) tips.push(`${kn(k)}: ${n} failed in a row`);
  if (c.footage_failing) {
    if (!label) { cls = cls || "warn"; label = "no Frigate"; }
    tips.push(`Frigate hasn't answered for this camera since ${hm(c.footage_failing)}: its footage isn't measured`);
  }
  const le = im.last_error;
  if (le) tips.push(`Last error ${ago(le.t)} (${kn(le.kind)}): ${le.error}`);
  if (!label) return le ? `<span class="small muted" data-tipid="hn-${c.room}" data-tip="${esc(lines(tips.join("\n")))}">last error ${ago(le.t)}</span>` : "";
  return `<span class="pill sm ${cls}" data-tipid="hn-${c.room}" data-tip="${esc(lines(tips.join("\n")))}">${esc(label)}</span>`;
}
function mergeBucket(into, b) {  // core/cam_metrics.merge_bucket
  for (const [k, v] of Object.entries(b || {})) {
    if (Array.isArray(v)) { const a = into[k] || (into[k] = []); v.forEach((x, i) => { a[i] = (a[i] || 0) + x; }); }
    else if (v && typeof v === "object") { const o = into[k] || (into[k] = {}); for (const [c, m] of Object.entries(v)) o[c] = (o[c] || 0) + m; }
    else into[k] = (into[k] || 0) + v;
  }
}
function hWorst(D) {  // the period's worst moments: runs of bins in trouble, by their minutes of trouble; and Vigie's gaps
  const out = [], mins = D.step / 60, n = D.run.length;
  for (const [room, bins] of Object.entries(D.rooms)) {
    let cur = null;
    for (let i = 0; i <= n; i++) {
      const b = i < n ? bins[i] : null, { ok, ko, down } = hCounts(b), bad = (ko && ko / (ok + ko) >= 0.02) || hMissing(b) >= 0.1;  // footage: not for the odd segment lost
      if (!bad && !down) { if (cur) { out.push(cur); cur = null; } continue; }
      cur = cur || { room, i, j: i, b: {}, score: 0 };
      cur.j = i;
      mergeBucket(cur.b, b);
      cur.score += (ok + ko ? ko / (ok + ko) : 0) * (b.n || mins) + down + (b.f?.[1] || 0) / 60;
    }
  }
  // Vigie not running for most of a bin: every camera. Only between the period's first bin with data and the last bin
  // over (before: no data kept yet, or older than retention.metrics; the bin in progress isn't over).
  const first = D.run.findIndex((r) => r >= mins / 2), done = Math.floor((Date.now() / 1000 - D.since) / D.step);
  let gap = null;
  for (let i = Math.max(0, first); first >= 0 && i <= Math.min(n, done); i++) {
    if (i < Math.min(n, done) && D.run[i] < mins / 2) { gap = gap || { room: null, i, j: i, score: 0 }; gap.j = i; gap.score += mins - D.run[i]; continue; }
    if (gap) { out.push(gap); gap = null; }
  }
  return out.sort((x, y) => y.score - x.score).slice(0, 3);
}

function healthCams() { return [...S.cameras].filter((c) => c.capture || c.recorded).sort((a, b) => camRank(a.room) - camRank(b.room)); }

function renderCamStats() {  // called at every vigie_alarm/state (3 s): the strips are drawn again only when their data changes
  const box = $("cam-health");
  if (VIEW !== "tools" || !box || box.closest("[data-pane]")?.hidden) return;
  loadHealth();
  const D = HEALTH.data, cams = healthCams(), w = healthWindow();
  const key = `${HEALTH.key}|${HEALTH.error}|${cams.map((c) => c.room)}|${HEALTH.range}|${!!HEALTH.zoom}|${!!D}`;
  if (key !== HEALTH.drawn) { box.innerHTML = healthHtml(D, cams, w); HEALTH.drawn = key; HEALTH.detHtml = ""; }
  healthDetails();  // the whole period's table carries each camera's state now: refreshed (only written when it changed)
}

function healthHtml(D, cams, w) {
  const btns = HEALTH_RANGES.map(([label], i) => `<button data-hrange="${i}" aria-pressed="${!HEALTH.zoom && HEALTH.range === i}">${label}</button>`).join("")
    + (HEALTH.zoom ? `<button data-hrange="back" aria-pressed="true" data-tip="Back to the ${HEALTH_RANGES[HEALTH.range][0]}">${esc(hWhen(w.since, w.until))} ✕</button>` : "");
  const head = `<div class="h-head"><h3>Camera health</h3><span class="seg">${btns}</span>`
    + `<span class="small muted hint">${hSpan(w.step)} per bar</span></div>`;
  if (!D) return head + `<div class="small muted" style="margin-top:10px">${HEALTH.error ? esc(HEALTH.error) : "loading…"}</div>`;
  const step = D.step, since = D.since, n = D.run.length, until = since + n * step;
  const pct = (t) => (t - since) / (until - since) * 100;
  const rows = cams.map((c) => {
    const bins = D.rooms[c.room] || [];
    let segs = "", bands = "";
    for (let i = 0; i < n;) {
      const st = hState(bins[i], D.run[i]);
      let j = i;
      while (j + 1 < n && hState(bins[j + 1], D.run[j + 1]) === st) j++;
      segs += `<span class="h-seg ${st}" style="flex:${j - i + 1} 1 0"></span>`;
      i = j + 1;
    }
    for (let i = 0; i < n; i++) {
      if (bins[i]?.x) bands += `<span class="h-down" style="left:${(100 * i / n).toFixed(3)}%;width:${(100 / n).toFixed(3)}%"></span>`;
    }
    const high = (i) => { const m = hMissing(bins[i]); return !m ? 0 : m >= 0.25 ? 11 : m >= 0.05 ? 7 : 3; };  // px
    for (let i = 0, j; i < n; i = j) {  // bins of the same height in one band
      for (j = i + 1; j < n && high(j) === high(i);) j++;
      if (high(i)) bands += `<span class="h-nofoot" style="left:${(100 * i / n).toFixed(3)}%;width:${(100 * (j - i) / n).toFixed(3)}%;height:${high(i)}px"></span>`;
    }
    return `<div class="h-row"><div class="h-strip" data-hstrip="${c.room}"><div class="h-bars">${segs}${bands}</div>`
      + `<span class="h-label">${esc(roomName(c.room))}</span><span class="h-pin" hidden></span><span class="h-cur" hidden></span></div>`
      + `<div class="h-ruler" style="--n:${n}"></div></div>`;
  }).join("");
  const sw = (cls, label) => `<span><span class="h-sw ${cls}"></span>${label}</span>`;
  const legend = `<div class="h-legend small muted">${sw("h-ok", "fine")}<span data-tip="${esc(lines("Failed requests: under 5 %, under 25 %, more"))}"><span class="h-sw h-bad1"></span><span class="h-sw h-bad2"></span><span class="h-sw h-bad3"></span>failed</span>`
    + `${sw("h-warn", "skipped")}${sw("h-off", "private")}${sw("h-nd", "no data")}${sw("h-ping", "ping down")}`
    + (cams.some((c) => c.recorded) ? `<span data-tip="${esc(lines("Frigate's footage missing: under 5 %, under 25 %, more (the band's height). Known about 10 min later"))}"><span class="h-sw h-sw-foot"></span>footage missing</span>` : "") + `</div>`;
  const worst = hWorst(D);
  HEALTH.worst = worst;
  const wm = worst.length ? worst.map((x, k) => {
    const t0 = since + x.i * step, t1 = since + (x.j + 1) * step;
    if (!x.room) return `<div class="h-wm small" data-hworst="${k}"><span class="h-sw h-nd"></span><b>All cameras</b><span class="muted">${esc(hWhen(t0, t1))}</span><span class="muted">no data</span></div>`;
    const { ok, ko } = hCounts(x.b), r = hRate(ok, ko), st = hState(x.b, 1);
    const what = [ko && `${Math.round(100 - r)} % failed`, hProblems({ e: x.b.e, x: x.b.x, f: x.b.f })].filter(Boolean).join(" · ");  // "72 % failed · timeout 90 · ping down 5 min"
    return `<div class="h-wm small" data-hworst="${k}"><span class="h-sw ${ok + ko && ko / (ok + ko) >= 0.02 || x.b.x ? st === "h-ok" || st === "h-idle" ? "h-bad3" : st : "h-sw-foot"}"></span><b>${esc(roomName(x.room))}</b>`
      + `<span class="muted">${esc(hWhen(t0, t1))}</span><span class="muted">${esc(what)}</span></div>`;  // its swatch: its worst state
  }).join("") : `<div class="small muted">None</div>`;
  return head + rows + `<div class="h-axis tlaxis">${niceAxis(since, until, pct)}</div>` + legend
    + `<div class="h-det small" id="h-det"></div>`
    + `<div class="h-worst"><div class="small muted" style="margin-bottom:4px">Worst moments</div>${wm}</div>`;
}

function healthDetails() {  // the glow, the pin and the panel under the strips: the moment hovered, else the pinned one
  const D = HEALTH.data, box = $("cam-health");
  if (!D || !box) return;
  const n = D.run.length, place = (el, i) => {
    el.hidden = i == null;
    if (i != null) { el.style.left = `${(100 * i / n).toFixed(3)}%`; el.style.width = `${(100 / n).toFixed(3)}%`; }
  };
  box.querySelectorAll(".h-strip").forEach((s) => {
    place(s.querySelector(".h-cur"), HEALTH.hover);
    place(s.querySelector(".h-pin"), HEALTH.pin === HEALTH.hover ? null : HEALTH.pin);
  });
  const det = $("h-det"), i = HEALTH.hover ?? HEALTH.pin;
  if (!det) return;
  // Always the same frame: a one-line header (its buttons hidden, not removed) and a two-line row per camera. Nothing
  // hovered or pinned: the whole period, each camera with what it is doing now under its name.
  const cams = healthCams(), pinned = HEALTH.pin != null && (HEALTH.hover == null || HEALTH.hover === HEALTH.pin);
  const nw = (s) => s ? `<span class="nw">${esc(s)}</span>` : "";
  const cellsOf = (b) => {  // [rate, durations, problems] of a bucket
    if (!b) return ["no request", "", ""];
    const { ok, ko } = hCounts(b), r = hRate(ok, ko);
    const durs = (name, hist) => { const p50 = hPct(hist, 0.5, D.edges); return p50 ? `${nw(`${name} ${p50},`)} ${nw(`p95 ${hPct(hist, 0.95, D.edges)}`)}` : ""; };
    const probs = hProblems(b).split(" · ").filter(Boolean);
    const foot = b.f ? `<br>footage ${hRate(...b.f)} %` : "";
    return [(r == null ? "no request" : `<span${ko ? ' class="bad"' : ""}>${r} % ok</span> <span class="muted nw">(${ok + ko})</span>`) + foot,
      [durs("direct", b.dt), durs("HD", b.ht)].filter(Boolean).join("<br>"), probs.length ? probs.map((x) => x.split(", ").map(nw).join(", ")).join(" · ") : "fine"];
  };
  let title, note = "";
  const rows = {};
  if (i == null) {
    const until = D.since + D.run.length * D.step;
    title = `<b>Whole period</b>`;
    note = hWhen(D.since, Math.min(until, Date.now() / 1000));
    for (const c of cams) {
      const now = healthNow(c);
      rows[c.room] = [`${esc(roomName(c.room))}${now ? `<br>${now}` : ""}`, ...cellsOf(D.total[c.room])];
    }
  } else {
    const t0 = D.since + i * D.step, mins = D.step / 60, ran = D.run[i];
    title = `<b>${esc(hWhen(t0, t0 + D.step))}</b>`;
    note = ran >= mins ? "" : ran ? `Vigie ran ${ran} of ${mins} min` : "no data";
    for (const c of cams) rows[c.room] = [esc(roomName(c.room)), ...(ran ? cellsOf(D.rooms[c.room]?.[i]) : ["—", "", ""])];
  }
  const btns = `<span class="h-btns"${pinned ? "" : " hidden"}>${i != null && D.step > 60 ? `<button data-hzoom="${i}">Zoom in</button>` : ""}<button data-hunpin>Unpin</button></span>`;
  const html = `<div class="h-dhead">${title}${note ? `<span class="muted">${esc(note)}</span>` : ""}${btns}</div>`
    + `<table><colgroup><col style="width:19%"><col style="width:17%"><col style="width:30%"><col></colgroup>`
    + cams.map((c) => `<tr>${rows[c.room].map((x) => `<td><div>${x}</div></td>`).join("")}</tr>`).join("") + `</table>`;
  if (html !== HEALTH.detHtml) { det.innerHTML = HEALTH.detHtml = html; keepTip(); }
}

function healthZoom(since, until) {
  const step = hStepFor(until - since);
  since = Math.floor(since / step) * step;
  HEALTH.zoom = { since, until: Math.max(since + step, Math.ceil(until / step) * step), step };
  HEALTH.pin = HEALTH.hover = null;
  loadHealth(true);
}
// The bin under the pointer: the same [i/n, (i+1)/n] split the segments are laid out on (no gap, border or padding).
const hBinAt = (strip, x) => { const r = strip.getBoundingClientRect(), n = HEALTH.data?.run.length || 1; return Math.max(0, Math.min(n - 1, Math.floor((x - r.left) / (r.width || 1) * n))); };
document.addEventListener("mousemove", (ev) => {
  const s = ev.target.closest?.("#cam-health [data-hstrip]"), i = s ? hBinAt(s, ev.clientX) : null;
  if (i !== HEALTH.hover && (s || HEALTH.hover != null)) { HEALTH.hover = i; healthDetails(); }
});
document.addEventListener("click", (ev) => {
  const r = ev.target.closest?.("[data-hrange]");
  if (r) {
    if (r.dataset.hrange !== "back") {
      HEALTH.range = +r.dataset.hrange;
      try { localStorage.setItem("vigie_health_range", HEALTH.range); } catch (_) {}
    }
    HEALTH.zoom = null; HEALTH.pin = HEALTH.hover = null;
    loadHealth(true);
    return;
  }
  const s = ev.target.closest?.("#cam-health [data-hstrip]");
  if (s) { HEALTH.pin = hBinAt(s, ev.clientX); healthDetails(); return; }
  if (ev.target.closest?.("[data-hunpin]")) { HEALTH.pin = null; healthDetails(); return; }
  const z = ev.target.closest?.("[data-hzoom]");
  if (z && HEALTH.data) {  // the pinned bin, with as much again on each side
    const D = HEALTH.data, t0 = D.since + +z.dataset.hzoom * D.step;
    healthZoom(t0 - D.step, t0 + 2 * D.step);
    return;
  }
  const wm = ev.target.closest?.("[data-hworst]");
  if (wm && HEALTH.data && HEALTH.worst) {  // the moment, with at least as much around it
    const D = HEALTH.data, x = HEALTH.worst[+wm.dataset.hworst], t0 = D.since + x.i * D.step, t1 = D.since + (x.j + 1) * D.step;
    const pad = Math.max(t1 - t0, 1800);
    healthZoom(t0 - pad, t1 + pad);
  }
});

// ---- the camera timelines' health line (main page): the bins with failures, skipped or missed slots, or the
// ping down, as short coloured marks along the bottom; nothing where all is fine.
const TLH = { key: "", at: 0, busy: false, data: null };
function ensureTlHealth() {
  const [t0, t1] = tlRange(), step = hStepFor((t1 - t0) / 3);  // about 300 bins
  const since = Math.floor(t0 / step) * step, until = Math.ceil((t1 + 1) / step) * step, key = `${since}|${until}|${step}`;
  if (TLH.busy || (key === TLH.key && Date.now() - TLH.at < HEALTH_REFRESH)) return;
  TLH.busy = true;
  ws({ type: "vigie_alarm/camera_health", since, until, step })
    .then((r) => { TLH.data = r; scheduleCams(); })
    .catch(() => {})  // no health line: tried again in a minute
    .finally(() => { Object.assign(TLH, { key, at: Date.now(), busy: false }); });
}
function tlHealth(c, t0, t1, pct) {
  const D = TLH.data, bins = D?.rooms[c.room];
  if (!bins) return "";
  let out = "";
  for (let i = 0; i < bins.length; i++) {
    const b = bins[i], a = D.since + i * D.step;
    if (!b || a + D.step <= t0 || a >= t1) continue;
    const st = hState(b, D.run[i]), down = !!b.x;
    if (!down && !["h-bad1", "h-bad2", "h-bad3", "h-warn"].includes(st)) continue;
    const x0 = pct(Math.max(t0, a)), x1 = pct(Math.min(t1, a + D.step));
    out += `<span class="hl ${down && !st.startsWith("h-bad") ? "h-ping" : st}" style="left:${x0.toFixed(2)}%;width:${Math.max(0.4, x1 - x0).toFixed(2)}%"`
      + ` data-tipid="hl-${c.room}-${a}" data-tip="${esc(lines(hTip(b, D.run[i], D.step / 60, D.edges, `Camera health · ${hWhen(a, a + D.step)}`)))}"></span>`;
  }
  return out;
}
