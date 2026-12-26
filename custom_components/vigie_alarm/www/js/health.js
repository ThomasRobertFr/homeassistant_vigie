// ---- Camera health: each camera's image requests and capture slots over time (vigie_alarm/camera_health: health.py,
// core/cam_metrics.py, one bucket per camera and minute, binned by the server). Two views:
// - Vigie tools › Monitoring › Camera health, "Per camera" (HEALTH.all false): a strip per camera over 1 h to 30 d (60 to 120 bins), made of
//   thin lanes, one per thing measured (HEALTH_LANES): ping, still images, HD images, footage (a camera with `frigate`),
//   signal (one with `signal`). Every lane has the same colours, from fine to worst (hCol; the scales: HSEV), so a lane
//   says what, a colour how bad; grey is private, hatched not measured. Over a strip, the camera in two words (camVerdict,
//   limits: HEALTH_LIMITS); over the lanes, their names; beside them (over them on a phone, without the p95: panel.css),
//   in columns, the median, the p95 and the share of errors (hFigures).
//   What the figures are for (hView): the bins selected (HEALTH.sel; a click: one, a drag: several, added up; a drag from inside them moves them), else the one
//   pointed at (any position in the strip picks one), else the whole period. A selection also shows while the pointer is
//   on it. Beside the strips (docked at the bottom of a narrower window, after them on a phone), one camera (HEALTH.cam:
//   the one pointed at, or selected on) for the same bins (hCamera). Over the strips, what is shown, Zoom in and Clear.
//   "Per type" (HEALTH.all, the default) turns it round: a strip per measure, a lane per camera, and beside them every camera's
//   distributions as lines on one chart per measure (hCompare), a colour per camera, the one pointed at drawn thicker.
// - the camera timelines (main page): a thin line under each, only where something went wrong (hState's classes).
// Frigate's footage is measured by Vigie less than a minute later (frigate.py); the camera timelines draw it from Frigate itself
// (timeline.js recGaps). Durations, ping times are histograms (the answer's `edges`, `ping_edges`): a percentile reads
// "≤ its bucket's upper edge".
// Alignment: a segment is `flex: <its bins>` with nothing else taking width (no border, gap or separator), so bin i
// spans exactly [i/n, (i+1)/n] of the strip, the same maths as the pointer (hBinAt), the glow, the selection and the ruler.

const HEALTH_RANGES = [["1 h", 3600, 60], ["3 h", 3 * 3600, 120], ["6 h", 6 * 3600, 180], ["24 h", 86400, 900], [`7 ${$t("d")}`, 7 * 86400, 7200], [`30 ${$t("d")}`, 30 * 86400, 21600]];
const HEALTH_REFRESH = 60e3, HEALTH_REFRESH_FINE = 20e3;  // ms; fine: bars of 3 min at most, where the last seconds show
const HEALTH = { range: 2, zoom: null, data: null, key: "", at: 0, busy: false, drawn: "", sel: null, drag: null, hover: null, detHtml: "", cam: null, all: true };  // sel: [first, last] bin selected; drag: {from, strip, room, id, was, move: the range being moved, moved}; cam: the one detailed; all: per type of measure, every camera (else per camera)
try {  // the span picked last (s)
  const i = HEALTH_RANGES.findIndex(([, span]) => span === +localStorage.getItem("vigie_health_span"));
  if (i >= 0) HEALTH.range = i;
} catch (_) {}

function healthWindow() {  // {since, until, step} of the card: the range picked, ending with the current bin; or a zoom
  if (HEALTH.zoom) return HEALTH.zoom;
  const [, span, step] = HEALTH_RANGES[HEALTH.range];
  const until = Math.ceil((Date.now() / 1000 + 1) / step) * step;
  return { since: until - span, until, step };
}
const hStepFor = (span) => { const s = Math.max(60, Math.ceil(span / 100 / 60) * 60); return s > 3600 ? Math.ceil(s / 3600) * 3600 : s; };

async function loadHealth(force = false) {
  const w = healthWindow(), key = `${w.since}|${w.until}|${w.step}`;
  if (HEALTH.busy || HEALTH.drag || (!force && key === HEALTH.key && Date.now() - HEALTH.at < (w.step <= 180 ? HEALTH_REFRESH_FINE : HEALTH_REFRESH))) return;
  HEALTH.busy = true;
  try {
    const old = HEALTH.data;
    HEALTH.data = await ws({ type: "vigie_alarm/camera_health", ...w });
    if (old && old.step === HEALTH.data.step) {  // the bars moved on: the selection stays on its moments
      const by = Math.round((HEALTH.data.since - old.since) / old.step), last = HEALTH.data.run.length - 1;
      const moved = (x) => !x || x[1] - by < 0 || x[0] - by > last ? null : [Math.max(0, x[0] - by), Math.min(last, x[1] - by)];
      HEALTH.sel = moved(HEALTH.sel);
      if (HEALTH.drag) { HEALTH.drag.from = Math.max(0, HEALTH.drag.from - by); HEALTH.drag.was = moved(HEALTH.drag.was); HEALTH.drag.move = moved(HEALTH.drag.move); }
    } else { HEALTH.sel = null; }
    HEALTH.error = null;
  } catch (e) { HEALTH.error = errText(e); }
  finally { HEALTH.key = key; HEALTH.at = Date.now(); HEALTH.busy = false; }
  HEALTH.drawn = "";
  renderCamStats();
  renderMonitor();  // its verdict names the cameras to watch
}

// ---- one bucket
const hSum = (a) => (a || []).reduce((x, y) => x + y, 0);
function hPct(hist, q, edges, unit = "s") {  // the q-th percentile of a histogram, as text ("≤0.25 s"); q 1: the longest
  const n = hSum(hist);
  if (!n) return null;
  let acc = 0;
  for (let i = 0; i < hist.length; i++) {
    acc += hist[i];
    if (acc >= q * n) return i < edges.length ? `≤${edges[i]} ${unit}` : `>${edges[edges.length - 1]} ${unit}`;
  }
  return null;
}
function hMid(hist, edges, q = 0.5) {  // the median, or another quantile, estimated inside its bucket (the lanes' colour and figures)
  const n = hSum(hist);
  if (!n) return null;
  let acc = 0;
  for (let i = 0; i < hist.length; i++) {
    if (hist[i] && acc + hist[i] >= q * n) {
      const lo = i ? edges[i - 1] : 0, hi = edges[i] ?? edges[edges.length - 1];
      return lo + (hi - lo) * (q * n - acc) / hist[i];
    }
    acc += hist[i];
  }
  return null;
}
function hSignal(r) {  // {dBm: readings} -> {mid, p95: the level 95 % of them are at or above, lo, hi}
  const v = Object.entries(r || {}).map(([k, n]) => [+k, n]).sort((x, y) => x[0] - y[0]), n = v.reduce((x, y) => x + y[1], 0);
  if (!n) return null;
  const at = (q) => { let acc = 0; return v.find(([, m]) => (acc += m) >= q * n)[0]; };
  return { mid: at(0.5), p95: at(0.05), lo: v[0][0], hi: v[v.length - 1][0] };
}
const dbmText = (v) => `−${Math.abs(v)}`;

// ---- how bad a bin was, 0 (fine) to 1 (worst), per lane; null: not measured; "off": private
const hShare = (f) => f > 0 ? Math.max(0.2, Math.min(1, Math.sqrt(f / 0.3))) : 0;  // a share failed or missing: 30 % is the worst, one failure shows
const HSEV = {
  ping(b, D, c) {
    const [got, lost] = b.g || [0, 0], down = b.x ? 0.5 + 0.5 * Math.min(1, b.x / (b.n || 1)) : 0;
    if (!(got + lost)) return c.ping || down ? down : null;  // before Vigie's own pings: up or down only
    const mid = hMid(b.gt, D.ping_edges), slow = mid == null ? 1 : Math.log(Math.max(25, mid) / 25) / Math.log(20);  // 25 ms fine, 500 ms worst
    return Math.max(down, slow, Math.min(1, lost / (got + lost) * 1.5));
  },
  still(b) {  // with the capture slots skipped or missed: they aren't known by kind
    const [ok, ko] = b.d || [0, 0], { slots, priv } = hCounts(b);
    if (!(ok + ko + slots)) return priv ? "off" : null;
    return Math.max(ok + ko ? hShare(ko / (ok + ko)) : 0, 0.6 * hShare(slots / (ok + ko + slots)));
  },
  hd(b) { const [ok, ko] = b.h || [0, 0]; return ok + ko ? hShare(ko / (ok + ko)) : b.p ? "off" : null; },
  footage(b) { return b.f && b.f[0] + b.f[1] ? hShare(hMissing(b)) : null; },
  signal(b) { const s = hSignal(b.r); return s ? Math.max(0, Math.min(1, (-55 - s.mid) / 30)) : null; },  // -55 dBm fine, -85 worst
};
function hCol(sev) {  // 0..1 -> a colour between --h0 and --h4 (24 steps: neighbours alike are drawn as one)
  const x = Math.round(Math.max(0, Math.min(1, sev)) * 24) / 6, k = Math.min(3, Math.floor(x));
  return `color-mix(in srgb, var(--h${k + 1}) ${Math.round((x - k) * 100)}%, var(--h${k}))`;
}
const HEALTH_LANES = { ping: ["ping", "Ping"], still: [$t("still"), $t("Still images")], hd: ["HD", $t("HD images")], footage: [$t("footage"), $t("Footage")], signal: [$t("signal"), $t("Wi-Fi signal")] };  // [on a lane, in full]
const hLanes = (c) => [(c.pinged || c.ping) && "ping", c.capture && "still", c.capture && c.hd && "hd", c.recorded && "footage", c.signal && "signal"].filter(Boolean);
function hFigures(lane, b, D) {  // a lane's [median, p95, share of errors (0..1), or null: it has none], of a bucket
  if (!b) return ["", "", null];
  if (lane === "footage") return ["", "", b.f && b.f[0] + b.f[1] ? hMissing(b) : null];
  if (lane === "signal") { const s = hSignal(b.r); return s ? [`${dbmText(s.mid)} dBm`, `${dbmText(s.p95)} dBm`, null] : ["", "", null]; }
  const [hist, edges, unit, [ok, ko]] = lane === "ping" ? [b.gt, D.ping_edges, "ms", b.g || [0, 0]] : lane === "still" ? [b.dt, D.edges, "s", b.d || [0, 0]] : [b.ht, D.edges, "s", b.h || [0, 0]];
  const num = (q) => { const v = hMid(hist, edges, q); return v == null ? "" : hNum(v, unit); };
  return [num(0.5), num(0.95), ok + ko ? ko / (ok + ko) : lane === "ping" && b.x ? Math.min(1, b.x / (b.n || 1)) : null];
}
const hShareText = (f) => f > 0 && f < 0.001 ? "<0.1 %" : hPercent(f);  // for a column, a badge
const hErrLevel = (share, limit = HEALTH_LIMITS.gaps) => !share ? "" : share >= limit ? "bad" : "warn";  // "": none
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
const HEALTH_ERRORS = { timeout: $t("timeout"), empty: $t("empty image"), hd_busy: $t("HD frame still running"), frozen: $t("frozen image"), not_picture: $t("not a picture") };
const hSpan = (s) => s % 86400 === 0 ? `${s / 86400} ${$t("d")}` : s % 3600 === 0 ? `${s / 3600} h` : `${Math.round(s / 60)} min`;
const hWhen = (t0, t1) => `${shortDay(t0)} ${hm(t0)}–${dayStart(t0) === dayStart(t1 - 1) ? "" : shortDay(t1) + " "}${hm(t1)}`;
function hProblems(b) {  // what went wrong in a bucket, in words ("" when nothing)
  const errs = Object.entries(b?.e || {}).sort((x, y) => y[1] - x[1]).map(([k, n]) => `${HEALTH_ERRORS[k] || k} ${n}`);
  return [errs.length && errs.join(", "), b?.s && $n(b.s, "# skipped", "# skipped ones"), b?.m && $n(b.m, "# missed", "# missed ones"),
    b?.p && $n(b.p, "# private", "# private ones"), b?.g?.[1] && $n(b.g[1], "# ping lost", "# pings lost"), b?.x && $t`down ${b.x} min`,
    b?.f?.[1] && $t`footage missing ${dur(b.f[1])}`].filter(Boolean).join(" · ");
}
function hTip(b, ran, mins, D, title) {  // a bucket's details as tooltip lines (the timelines' line)
  const out = [title];
  if (!ran) return out.concat($t("No data: Vigie wasn't running")).join("\n");
  if (!b) return out.concat($t("No request")).join("\n");
  for (const [name, c, hist] of [[$t("Still images"), b.d, b.dt], ["HD", b.h, b.ht]]) {
    if (c && c[0] + c[1]) out.push($t`${name}: ${hRate(c[0], c[1])} % ok of ${c[0] + c[1]} · median ${hPct(hist, 0.5, D.edges) || "—"}, p95 ${hPct(hist, 0.95, D.edges) || "—"}`);
  }
  if (b.gt) out.push($t`Ping median ${hPct(b.gt, 0.5, D.ping_edges, "ms")}, p95 ${hPct(b.gt, 0.95, D.ping_edges, "ms")}`);
  if (b.f) out.push($t`Frigate footage ${hRate(...b.f)} %`);
  const p = hProblems(b);
  if (p) out.push(p);
  if (ran < mins) out.push($t`Vigie ran ${ran} of ${mins} min`);
  return out.join("\n");
}

// ---- the card (Vigie tools › Monitoring)
function healthNow(c) {  // what the camera is doing now, when something is wrong: one pill, the details in its tooltip
  const im = c.images || {}, now = Date.now() / 1000, tips = [], kn = (k) => k === "hd" ? "HD" : $t("still");
  let cls = "", label = "";
  const back = Object.entries(im.backoff_until || {}), fails = Object.entries(im.fails || {}).filter(([, n]) => n);
  if (S.engine.lost.includes(c.room)) { cls = "bad"; label = $t("lost"); tips.push($t("Lost: it stopped answering its ping while armed")); }
  else if (c.privacy?.state === "on") { label = $t("private"); tips.push($t("Privacy on: not captured")); }
  if (back.length) { cls = cls || "warn"; label = label ? `${label} · ${$t("paused")}` : $t`paused ${dur(Math.max(...back.map(([, t]) => t)) - now)}`; }
  for (const [k, t] of back) tips.push($t`${kn(k)} images paused for ${dur(t - now)} after failures`);
  if (!back.length && fails.length) { cls = cls || "warn"; label = label || $t`${fails.reduce((a, [, n]) => a + n, 0)} failed in a row`; }
  for (const [k, n] of fails) tips.push($t`${kn(k)}: ${n} failed in a row`);
  if (c.footage_failing) {
    if (!label) { cls = cls || "warn"; label = $t("no Frigate"); }
    tips.push($t`Frigate hasn't answered for this camera since ${hm(c.footage_failing)}: its footage isn't measured`);
  }
  const le = im.last_error;
  if (le) tips.push($t`Last error ${ago(le.t)} (${kn(le.kind)}): ${le.error}`);
  if (!label) return le ? `<span class="small muted" data-tipid="hn-${c.room}" data-tip="${esc(tips.join("\n"))}">${$t`last error ${ago(le.t)}`}</span>` : "";
  return `<span class="pill sm ${cls}" data-tipid="hn-${c.room}" data-tip="${esc(tips.join("\n"))}">${esc(label)}</span>`;
}
function mergeBucket(into, b) {  // core/cam_metrics.merge_bucket
  for (const [k, v] of Object.entries(b || {})) {
    if (Array.isArray(v)) { const a = into[k] || (into[k] = []); v.forEach((x, i) => { a[i] = (a[i] || 0) + x; }); }
    else if (v && typeof v === "object") { const o = into[k] || (into[k] = {}); for (const [c, m] of Object.entries(v)) o[c] = (o[c] || 0) + m; }
    else into[k] = (into[k] || 0) + v;
  }
}
function hBetween(D, room, [i, j]) {  // a camera's bins i to j as one bucket; null: nothing measured
  const some = (D.rooms[room] || []).slice(i, j + 1).filter((b, k) => b && D.run[i + k]);
  if (some.length < 2) return some[0] || null;
  const out = {};
  some.forEach((b) => mergeBucket(out, b));
  return out;
}
const hIn = (sel, i) => !!sel && i >= sel[0] && i <= sel[1];
const hView = () => HEALTH.sel && (HEALTH.drag || HEALTH.hover == null || hIn(HEALTH.sel, HEALTH.hover)) ? HEALTH.sel  // the bins whose figures show; null: the whole period
  : HEALTH.hover != null ? [HEALTH.hover, HEALTH.hover] : null;

function healthCams() { return [...S.cameras].filter((c) => hLanes(c).length).sort((a, b) => camRank(a.room) - camRank(b.room)); }

function renderCamStats() {  // called at every vigie_alarm/state (3 s): the strips are drawn again only when their data changes
  const box = $("cam-health");
  if (VIEW !== "tools" || !box || box.closest("[data-pane]")?.hidden) return;
  loadHealth();
  const D = HEALTH.data, cams = healthCams(), w = healthWindow();
  const key = `${HEALTH.key}|${HEALTH.error}|${cams.map((c) => c.room)}|${HEALTH.range}|${!!HEALTH.zoom}|${!!D}`;
  if (key !== HEALTH.drawn) { box.innerHTML = healthHtml(D, cams, w); HEALTH.drawn = key; HEALTH.detHtml = ""; }
  healthDetails();  // the whole period's table carries each camera's state now: refreshed (only written when it changed)
}

// ---- a camera in two words, over the period shown (the row's end, and Monitoring's verdict: monitor.js)
const HEALTH_LIMITS = { gaps: 0.01, bad: 0.1, pings: 0.03, slow: 100, weak: -75 };  // shares failed or missing, pings lost, ms, dBm
const healthSpanName = () => HEALTH.zoom ? $t("in the period shown") : $t`last ${HEALTH_RANGES[HEALTH.range][0]}`;
const hShort = (s) => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
const hPercent = (f) => f > 0 && f < 0.001 ? $t("under 0.1 %") : `${f < 0.1 ? Math.round(1000 * f) / 10 : Math.round(100 * f)} %`;
function hWords(b) {  // what went wrong in a bucket, for a human, the worst first
  const { ok, ko, slots } = hCounts(b), [got, lost] = b.g || [0, 0], out = [];
  if (b.x) out.push([2 * b.x / (b.n || 1), $t`offline ${hShort(60 * b.x)}`]);
  if (ko) out.push([ko / (ok + ko), $t`${hPercent(ko / (ok + ko))} of images failed`]);
  if (b.f?.[1]) out.push([hMissing(b), $t`${hShort(b.f[1])} of footage missing`]);
  if (lost / (got + lost || 1) >= 0.01 && !b.x) out.push([lost / (got + lost) / 3, $t`${hPercent(lost / (got + lost))} of pings lost`]);
  if (!ko && slots) out.push([0, $n(slots, "# image skipped", "# images skipped")]);
  return out.sort((x, y) => y[0] - x[0]).map(([, t]) => t);
}
function hCountWords(b) {  // a good camera's few problems, counted over the period ("" when none)
  const { ko } = hCounts(b), lost = b.g?.[1] || 0;
  return [b.x && $t`offline ${hShort(60 * b.x)}`, ko && $n(ko, "# image failed", "# images failed"),
    b.f?.[1] && $t`${hShort(b.f[1])} of footage missing`, lost && !b.x && $n(lost, "# ping lost", "# pings lost")].filter(Boolean).slice(0, 2).join(", ");
}
function camVerdict(c) {  // {level: ok | warn | bad | off, label, why, now: it is so right now}, null while loading
  const D = HEALTH.data, b = D?.total[c.room];
  if (c.ping?.state === "off" || S.engine.lost.includes(c.room)) return { level: "bad", label: $t("Offline"), why: c.ping?.since ? $t`since ${hm(c.ping.since)}` : $t("no answer"), now: true };
  if (c.privacy?.state === "on") return { level: "off", label: $t("Private"), why: $t("not watching now"), now: true };
  if (Object.keys(c.images?.backoff_until || {}).length) return { level: "warn", label: $t("No images"), why: $t("it answers, but its images fail"), now: true };
  if (c.images?.backup) return { level: "warn", label: $t("Backup image"), why: $t("its usual image fails or is frozen"), now: true };
  if (!D) return null;
  if (!b) return { level: "off", label: $t("No data"), why: $t("nothing measured in this period") };
  const L = HEALTH_LIMITS, { ok, ko } = hCounts(b), [got, lost] = b.g || [0, 0], share = Math.max(ok + ko ? ko / (ok + ko) : 0, hMissing(b));
  const ms = hMid(b.gt, D.ping_edges), sig = hSignal(b.r), words = hWords(b);
  if (share >= L.bad) return { level: "bad", label: $t("Unreliable"), why: words[0] };
  if (share >= L.gaps || (got + lost && lost / (got + lost) >= L.pings)) return { level: "warn", label: $t("Some gaps"), why: words[0] };
  if (sig && sig.mid < L.weak) return { level: "warn", label: $t("Weak signal"), why: `${dbmText(sig.mid)} dBm` };
  if (ms > L.slow) return { level: "warn", label: $t("Slow"), why: $t`ping usually ${Math.round(ms)} ms` };
  return { level: "ok", label: $t("Good"), why: hCountWords(b) || $t("no problem") };
}

function healthHtml(D, cams, w) {
  const btns = (HEALTH.zoom ? `<button data-hrange="back" aria-pressed="true" data-tip="${$t`Back to the ${HEALTH_RANGES[HEALTH.range][0]}`}">${esc(hWhen(w.since, w.until))} ✕</button>` : "")  // first: in sight on a phone
    + HEALTH_RANGES.map(([label], i) => `<button data-hrange="${i}" aria-pressed="${!HEALTH.zoom && HEALTH.range === i}">${label}</button>`).join("");
  const head = `<div class="h-head tight"><h3>${$t("Camera health")}</h3><span class="seg">${btns}</span>`
    + `<span class="small muted hint">${$t`${hSpan(w.step)} per bar`}</span><span class="seg h-by">${[["type", $t("Per type"), HEALTH.all], ["camera", $t("Per camera"), !HEALTH.all]].map(([v, label, on]) => `<button data-hby="${v}" aria-pressed="${on}">${label}</button>`).join("")}</span></div>`;
  if (!D) return head + `<div class="small muted" style="margin-top:10px">${HEALTH.error ? esc(HEALTH.error) : $t("Loading…")}</div>`;
  const step = D.step, since = D.since, n = D.run.length, until = since + n * step;
  const pct = (t) => (t - since) / (until - since) * 100;
  const lane = (c, k, label) => {  // a camera's bins for a measure, runs of the same colour merged
    const bins = D.rooms[c.room] || [], look = (i) => {
      const v = D.run[i] && bins[i] ? HSEV[k](bins[i], D, c) : null;
      return v == null ? 'class="h-nd"' : v === "off" ? 'class="h-off"' : `style="background:${hCol(v)}"`;
    };
    let segs = "";
    for (let i = 0, j; i < n; i = j) {
      const st = look(i);
      for (j = i + 1; j < n && look(j) === st;) j++;
      segs += `<i ${st.startsWith("style") ? `${st.slice(0, -1)};flex:${j - i} 1 0"` : `${st} style="flex:${j - i} 1 0"`}></i>`;
    }
    return `<div class="h-lane" data-hroom="${c.room}">${segs}<span>${HEALTH.all ? `<b class="h-dot" style="background:${hCamColor(cams.indexOf(c))}"></b>` : ""}${esc(label)}</span></div>`;
  };
  const strip = (key, lanes) => `<div class="h-line"><div class="h-strip" data-hstrip="${key}"><div class="h-lanes">${lanes}</div><span class="h-pin" hidden></span><span class="h-cur" hidden></span></div>`
    + `<div class="h-figs"></div><div class="h-ruler" style="--n:${n}"></div></div>`;
  const rows = HEALTH.all
    ? Object.keys(HEALTH_LANES).map((k) => [k, cams.filter((c) => hLanes(c).includes(k))]).filter(([, cs]) => cs.length)
      .map(([k, cs]) => `<div class="h-row" data-hlane="${k}"><div class="h-measure">${HEALTH_LANES[k][1]}</div>${strip(k, cs.map((c) => lane(c, k, roomName(c.room))).join(""))}</div>`).join("")
    : cams.map((c) => `<div class="h-row" data-hrow="${c.room}"><button class="h-verdict" data-hcam="${c.room}"></button>${strip(c.room, hLanes(c).map((k) => lane(c, k, HEALTH_LANES[k][0])).join(""))}</div>`).join("");
  return head + `<div class="h-main"><div class="h-left"><div class="h-bar small"><b class="h-moment"></b><span class="muted h-tipdrag">${$t("drag to select")}</span><span class="h-btns" hidden><button data-hzoom>${$t("Zoom in")}</button><button data-hclear>${$t("Clear")}</button></span>`
    + `<span class="h-figs muted"><span data-tip="${$t("Half of them took less. For the Wi-Fi signal, its median.")}">${$t("median")}</span>`
    + `<span data-tip="${$t("95 % of them took less. For the Wi-Fi signal, the level it is at or above 95 % of the time.")}">p95</span>`
    + `<span data-tip="${$t("Pings lost, images failed, Frigate footage missing")}">${$t("errors")}</span></span></div>`
    + rows + `<div class="h-axis tlaxis">${niceAxis(since, until, pct)}</div></div>`
    + `<div class="h-det small" id="h-det"></div></div>`;
}

function healthDetails() {  // the glow, the selection, the lanes' figures and the camera's panel, for hView's bins
  const D = HEALTH.data, box = $("cam-health");
  if (!D || !box) return;
  const n = D.run.length, sel = HEALTH.sel, view = hView(), place = (el, bins) => {
    el.hidden = !bins;
    if (bins) { el.style.left = `${(100 * bins[0] / n).toFixed(3)}%`; el.style.width = `${(100 * (bins[1] - bins[0] + 1) / n).toFixed(3)}%`; }
  };
  box.querySelectorAll(".h-strip").forEach((s) => {
    place(s.querySelector(".h-cur"), view === sel ? null : view);
    place(s.querySelector(".h-pin"), sel);
  });
  const det = $("h-det");
  if (!det) return;
  if (!healthCams().some((c) => c.room === HEALTH.cam)) {  // the first with something to say
    const v = healthCams().map((c) => [c.room, camVerdict(c)?.level]);
    HEALTH.cam = (v.find(([, l]) => l === "bad") || v.find(([, l]) => l === "warn") || v[0] || [])[0];
  }
  box.querySelector(".h-main").classList.toggle("all", HEALTH.all);
  const buckets = {}, at = (room) => !view ? D.total[room] : room in buckets ? buckets[room] : (buckets[room] = hBetween(D, room, view));
  const t0 = view && D.since + view[0] * D.step, t1 = view && D.since + (view[1] + 1) * D.step;
  const moment = view ? hWhen(t0, t1) : $t("Whole period"), mo = box.querySelector(".h-moment"), btns = box.querySelector(".h-bar .h-btns");
  if (mo.textContent !== moment) mo.textContent = moment;
  btns.hidden = !sel || !!HEALTH.drag;
  box.classList.toggle("moving", !!HEALTH.drag?.move);
  box.querySelector(".h-tipdrag").hidden = !!sel;
  btns.querySelector("[data-hzoom]").hidden = !sel || (sel[0] === sel[1] ? D.step <= 60 : sel[1] - sel[0] + 1 === n);  // nothing closer to show
  const cams = healthCams(), put = (el, html) => { if (el.dataset.html !== html) { el.innerHTML = el.dataset.html = html; } };
  const figs = (c, k) => {
    const [mid, p95, err] = hFigures(k, at(c.room), D);
    return `<span>${esc(mid)}</span><span>${esc(p95)}</span><span class="${hErrLevel(err, k === "ping" ? HEALTH_LIMITS.pings : undefined)}">${err == null ? "" : hShareText(err)}</span>`;
  };
  box.querySelectorAll("[data-hrow]").forEach((row) => {
    const c = cams.find((x) => x.room === row.dataset.hrow) || { room: "" }, v = camVerdict(c);
    row.classList.toggle("on", row.dataset.hrow === HEALTH.cam);
    put(row.querySelector(".h-verdict"), `<b>${esc(roomName(c.room))}</b>` + (v ? `<span><span class="dot ${v.level === "off" ? "" : v.level}"></span> ${esc(v.label)}</span><span class="muted small">${esc(v.why)}</span>` : ""));
    put(row.querySelector(".h-figs"), hLanes(c).map((k) => figs(c, k)).join(""));
  });
  box.querySelectorAll("[data-hlane]").forEach((row) => {  // per type
    const k = row.dataset.hlane;
    put(row.querySelector(".h-figs"), cams.filter((c) => hLanes(c).includes(k)).map((c) => figs(c, k)).join(""));
    row.querySelectorAll("[data-hroom]").forEach((el) => el.classList.toggle("on", el.dataset.hroom === HEALTH.cam));
  });
  let title, note = "";
  if (!view) {
    const until = D.since + D.run.length * D.step;
    title = `<b>${$t("Whole period")}</b>`;
    note = hWhen(D.since, Math.min(until, Date.now() / 1000));
  } else {
    const mins = Math.max(1, Math.floor((Math.min(t1, Date.now() / 1000) - t0) / 60)), ran = hSum(D.run.slice(view[0], view[1] + 1));  // the minutes over
    title = `<b>${esc(moment)}</b>`;
    note = ran >= mins ? "" : ran ? $t`Vigie ran ${ran.toLocaleString(LOC)} of ${mins.toLocaleString(LOC)} min` : $t("no data");
  }
  const cam = cams.find((c) => c.room === HEALTH.cam);
  const html = `<div class="h-dhead">${HEALTH.all ? `<b class="h-name">${$t("All cameras")}</b>` : cam ? `<b class="h-name">${esc(roomName(cam.room))}</b>` : ""}${title}${note ? `<span class="muted">${esc(note)}</span>` : ""}</div>`
    + (HEALTH.all ? hCompare(cams, at, D) : cam ? hCamera(cam, at(cam.room), D, !view) : "");
  if (html !== HEALTH.detHtml) { det.innerHTML = HEALTH.detHtml = html; keepTip(); }
}

// One camera's bucket for a human: a block per time measured (its median and its share of errors, both large; how long
// nearly always, at worst; the distribution), then the rest in a line each.
const hNum = (v, unit) => unit === "ms" ? `${v < 10 ? v.toFixed(1) : Math.round(v)} ms` : v < 0.01 ? "<0.01 s" : `${v < 1 ? v.toFixed(2) : v.toFixed(1)} s`;
// The distributions' bars: between these limits, whatever the camera, the period or the moment, so that two charts
// compare; one more bar for what took longer. Each limit is an edge of core/cam_metrics.py's (PING_EDGES, DUR_EDGES).
// The images' have two sets: `old` for a period with measurements of the first, wider steps (DUR_EDGES_1; a bucket's `o`),
// which have no count between two of them: a bar there would look empty. The whole period decides, not the moment shown.
const HEALTH_BARS = { ping: [5, 10, 25, 50, 100, 250, 500, 1000], still: [0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 1, 2], hd: [2, 2.25, 2.5, 2.75, 3, 4, 6, 10],
  old: { still: [0.05, 0.15, 0.25, 0.4, 0.6, 1, 2, 4], hd: [2, 2.25, 2.5, 3, 4, 6, 10, 15] } };
// The per type view's lines: closer limits, as many cameras are alike. signal: -dBm, the weaker to the right, as the slower.
const HEALTH_LINES = { ping: [3, 5, 7, 10, 15, 20, 30, 50, 80, 125, 250, 500, 1000], still: [0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.8, 1, 1.5, 2, 3, 5],
  hd: [1.75, 2, 2.25, 2.5, 2.75, 3, 3.5, 4, 5, 6, 8, 10, 15], signal: [35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85],
  old: { still: [0.05, 0.15, 0.25, 0.4, 0.6, 1, 1.5, 2, 3, 6], hd: [1.5, 2, 2.25, 2.5, 3, 4, 6, 10, 15] } };
const hOld = (D) => Object.values(D.total).some((b) => b.o);
const hLimits = (set, k, D) => (hOld(D) && set.old[k]) || set[k];
const hOldNote = (D) => hOld(D) ? `<div class="muted small h-old">${$t("Images in wider steps: this period has older, less detailed measurements.")}</div>` : "";
const hCamColor = (i) => `var(--cam${i < 8 ? i : ""})`;  // a camera's, by its place in healthCams(): the same on its lanes, in the legend and the charts
function hRebin(hist, edges, limits) {  // a histogram's counts between coarser limits, the last: over them all
  const out = new Array(limits.length + 1).fill(0);
  (hist || []).forEach((v, i) => { const k = i < edges.length ? limits.findIndex((l) => edges[i] <= l) : -1; out[k < 0 ? limits.length : k] += v; });
  return out;
}
const hBarName = (k, limits, unit, sign = "") => !k ? $t`up to ${sign}${limits[0]} ${unit}` : k === limits.length ? $t`over ${sign}${limits[k - 1]} ${unit}` : $t`${sign}${limits[k - 1]} to ${sign}${limits[k]} ${unit}`;
const hAxis = (limits, unit, from = "0", sign = "") => `<div class="h-ends muted"><span style="left:0">${from}</span>${limits.map((l, k) => limits.length > 9 && k % 2 === (String(limits.at(-1)).length < 4 ? 1 : 0) ? "" : `<span style="left:${(100 * (k + 1) / (limits.length + 1)).toFixed(2)}%">${sign}${l}</span>`).join("")}<span style="left:100%">${unit}</span></div>`;  // each limit (one in two when there are many; not the last if it is so long that it would run into the unit) under the line, between two bars
function hChart(hist, edges, limits, unit) {  // the share of each bar over it
  const v = hRebin(hist, edges, limits), n = hSum(v), max = Math.max(1, ...v);
  return `<div class="h-big">${v.map((x, k) => `<div data-tipid="hb-${unit}${limits[0]}-${k}" data-tip="${esc(`${hBarName(k, limits, unit)}: ${x.toLocaleString(LOC)}${x ? ` (${hPercent(x / n)})` : ""}`)}">`
    + (x ? `<u>${x / n < 0.01 ? "<1" : Math.round(100 * x / n)}%</u><i style="height:${Math.max(2, Math.round(34 * x / max))}px"></i>` : "") + `</div>`).join("")}</div>` + hAxis(limits, unit);
}
// Every camera's distribution of a measure as a line, on one chart: at each step between two limits, the share of its
// measures there. The one pointed at (on a lane, in the legend, or the line nearest to the pointer: hNearest) is drawn over
// the others, thicker. HEALTH.plots keeps the shares, {measure: {top, steps: [[room, share]…] per step}}.
function hCompare(cams, at, D) {
  const of = {
    ping: (b) => hRebin(b?.gt, D.ping_edges, HEALTH_LINES.ping), still: (b) => hRebin(b?.dt, D.edges, hLimits(HEALTH_LINES, "still", D)), hd: (b) => hRebin(b?.ht, D.edges, hLimits(HEALTH_LINES, "hd", D)),
    signal(b) {
      const out = new Array(HEALTH_LINES.signal.length + 1).fill(0);
      for (const [dbm, m] of Object.entries(b?.r || {})) { const k = HEALTH_LINES.signal.findIndex((l) => -dbm <= l); out[k < 0 ? out.length - 1 : k] += m; }
      return out;
    },
  };
  HEALTH.plots = {};
  const legend = `<div class="h-legend">${cams.map((c, i) => `<span data-hroom="${c.room}"${c.room === HEALTH.cam ? ' class="on"' : ""}><i style="background:${hCamColor(i)}"></i>${esc(roomName(c.room))}</span>`).join("")}</div>`;
  return legend + `<div class="h-blocks">${Object.entries(of).map(([k, bins]) => {
    const all = cams.map((c, i) => ({ c, i })).filter(({ c }) => hLanes(c).includes(k)), limits = hLimits(HEALTH_LINES, k, D), n = limits.length + 1;
    if (!all.length) return "";
    const list = all.map((x) => { const v = bins(at(x.c.room)), sum = hSum(v); return { ...x, share: sum ? v.map((m) => m / sum) : null }; }).filter((x) => x.share);
    const max = Math.max(0, ...list.flatMap((x) => x.share)), top = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1].find((t) => max <= t) || 1;
    const line = ({ c, i, share }) => {  // from the step before its first value to the one after its last
      const a = Math.max(0, share.findIndex((f) => f) - 1), z = Math.min(n - 1, share.findLastIndex((f) => f) + 1);
      return `<polyline${c.room === HEALTH.cam ? ' class="on"' : ""} style="stroke:${hCamColor(i)}" points="${share.slice(a, z + 1).map((f, j) => `${10 * (a + j) + 5},${(100 - 100 * f / top).toFixed(1)}`).join(" ")}"/>`;
    };
    const [unit, sign] = k === "signal" ? ["dBm", "−"] : [k === "ping" ? "ms" : "s", ""];
    const name = (j) => k === "signal" && !j ? $t`−${limits[0]} dBm or better` : k === "signal" && j === n - 1 ? $t`under −${limits[j - 1]} dBm` : hBarName(j, limits, unit, sign);
    const steps = Array.from({ length: n }, (_, j) => list.map((x) => [x.c.room, x.share[j]]).sort((x, y) => y[1] - x[1]));
    HEALTH.plots[k] = { top, steps };
    return `<div class="h-block"><div class="h-bt"><b>${HEALTH_LANES[k][1]}</b><span class="muted">${list.length ? k === "signal" ? "dBm" : "" : $t("not measured")}</span></div>`
      + `<div class="h-plot"><span class="muted">${Math.round(100 * top)} %</span><svg viewBox="0 0 ${10 * n} 100" preserveAspectRatio="none" aria-hidden="true">${[...list].sort((x, y) => (x.c.room === HEALTH.cam) - (y.c.room === HEALTH.cam)).map(line).join("")}</svg>`
      + steps.map((st, j) => `<div data-hstep="${k}|${j}" data-tipid="hc-${k}-${j}" data-tip="${esc([name(j), ...st.map(([room, f]) => `${roomName(room)}: ${f ? hPercent(f) : $t("none")}`)].join("\n"))}"></div>`).join("") + `</div>`
      + (k === "signal" ? hAxis(limits, "", "", sign) : hAxis(limits, unit)) + `</div>`;
  }).join("")}</div>` + hOldNote(D);
}
function hNearest(el, y) {  // the camera whose line passes nearest to the pointer, at that step of a chart
  const [k, j] = el.dataset.hstep.split("|"), P = HEALTH.plots?.[k], box = el.getBoundingClientRect(), f = P && P.top * (1 - (y - box.top) / (box.height || 1));
  return P?.steps[+j].reduce((a, x) => !a || Math.abs(x[1] - f) < Math.abs(a[1] - f) ? x : a, null)?.[0];
}
const hErr = (ko, n, verb, limit) => `<span class="h-err ${hErrLevel(ko / (n || 1), limit)}"><b>${n ? hShareText(ko / n) : "—"}</b> ${verb}</span>`;
function hCamera(c, b, D, whole) {
  const x = b || {}, lanes = hLanes(c), sig = hSignal(x.r);
  const block = (name, [ok, ko], hist, limits, edges, unit, verb, limit, more = "") => {
    const n = hSum(hist), longest = () => { const t = hPct(hist, 1, edges, unit); return t[0] === ">" ? $t`over ${t.slice(1)}${""}` : $t`up to ${t.slice(1)}${""}`; };
    return `<div class="h-block"><div class="h-bt"><b>${name}</b><span class="muted">${ok + ko ? ko ? `${$t`${ko.toLocaleString(LOC)} of ${(ok + ko).toLocaleString(LOC)}`} ${verb}` : $t`all ${ok.toLocaleString(LOC)} worked` : ""}</span></div>`
      + `<div class="h-two"><span class="h-usual"><b>${n ? hNum(hMid(hist, edges), unit) : "—"}</b> <span class="muted">${n ? $t("median") : ko ? $t("no answer") : $t("not measured")}</span></span>${hErr(ko, ok + ko, verb, limit)}</div>`
      + hChart(hist, edges, limits, unit) + `<div class="muted small h-more">${n ? `p95 ${hNum(hMid(hist, edges, 0.95), unit)}, ${$t`longest ${longest()}`}` : "&nbsp;"}</div>${more}</div>`;
  };
  const signal = !lanes.includes("signal") ? "" : `<div class="h-sig"><span><b>${sig ? `${dbmText(sig.mid)} dBm` : "—"}</b> <span class="muted">${sig ? $t("signal") : $t("signal not measured")}</span></span>`
    + (sig ? `<span class="${sig.mid < HEALTH_LIMITS.weak ? "bad" : "muted"}">${sig.mid >= -60 ? $t("good") : sig.mid >= HEALTH_LIMITS.weak ? $t("fair") : $t("weak")}${sig.lo < sig.hi ? `, ${$t`${dbmText(sig.lo)} to ${dbmText(sig.hi)}`}` : ""}</span>` : "") + `</div>`;
  const ping = lanes.includes("ping");
  const blocks = [ping && block(signal ? $t("Ping and signal") : "Ping", x.g || [0, 0], x.gt, HEALTH_BARS.ping, D.ping_edges, "ms", $t("lost"), HEALTH_LIMITS.pings, signal),
    !ping && signal && `<div class="h-block">${signal}</div>`,
    lanes.includes("still") && block($t("Still images"), x.d || [0, 0], x.dt, hLimits(HEALTH_BARS, "still", D), D.edges, "s", $t("failed")),
    lanes.includes("hd") && block($t("HD images"), x.h || [0, 0], x.ht, hLimits(HEALTH_BARS, "hd", D), D.edges, "s", $t("failed"))].filter(Boolean).join("");
  const facts = [], errs = hProblems({ e: x.e, s: x.s, m: x.m, p: x.p });
  if (lanes.includes("footage")) facts.push([$t("Footage"), !x.f ? $t("not measured") : x.f[1] ? `${hErr(x.f[1], hSum(x.f), $t("missing"))} ${hShort(x.f[1])}` : $t("complete")]);
  if (x.x) facts.push([$t("Offline"), `<span class="bad">${hShort(60 * x.x)}</span>`]);
  if (errs) facts.push([$t("Image problems"), esc(errs)]);
  const now = whole ? healthNow(c) : "";
  if (now) facts.push([$t("Now"), now]);
  return `<div class="h-blocks">${blocks}</div><div class="h-facts">${facts.map(([k, v]) => `<div><span class="muted">${k}</span><span>${v}</span></div>`).join("")}</div>${hOldNote(D)}`;
}

function healthZoom(since, until) {
  const step = hStepFor(until - since);
  since = Math.floor(since / step) * step;
  HEALTH.zoom = { since, until: Math.max(since + step, Math.ceil(until / step) * step), step };
  HEALTH.sel = HEALTH.hover = null;
  loadHealth(true);
}
// The bin under the pointer: the same [i/n, (i+1)/n] split the segments are laid out on (no gap, border or padding).
const hBinAt = (strip, x) => { const r = strip.getBoundingClientRect(), n = HEALTH.data?.run.length || 1; return Math.max(0, Math.min(n - 1, Math.floor((x - r.left) / (r.width || 1) * n))); };
const hRoomAt = (ev, strip) => HEALTH.all ? ev.target.closest?.("[data-hroom]")?.dataset.hroom || HEALTH.cam : strip.dataset.hstrip;  // the camera of a strip, or of the lane pointed at
document.addEventListener("mousemove", (ev) => {
  if (HEALTH.drag) return;
  const s = ev.target.closest?.("#cam-health [data-hstrip]"), i = s ? hBinAt(s, ev.clientX) : null, step = ev.target.closest?.("#h-det [data-hstep]"),
    room = s && (HEALTH.all || !HEALTH.sel) ? hRoomAt(ev, s) : ev.target.closest?.("#h-det [data-hroom]")?.dataset.hroom || (step && hNearest(step, ev.clientY)) || HEALTH.cam;  // one camera's details stay with a selection
  if (s) s.classList.toggle("grab", hGrabs(i));
  if (i === HEALTH.hover && room === HEALTH.cam) return;
  HEALTH.hover = i; HEALTH.cam = room;
  healthDetails();
});
// Selecting: from where the pointer goes down to where it goes up, on that strip or beyond it; not moved: one bin. A finger
// too: only its sideways moves come here (.h-strip's touch-action), the others scroll the page (pointercancel).
// From inside a selected range: moves it, as long as it is (hGrabs; not moved: one bin, as anywhere).
const hGrabs = (i) => HEALTH.sel?.[1] > HEALTH.sel?.[0] && hIn(HEALTH.sel, i);
const hDragTo = (ev) => {
  const strip = [...document.querySelectorAll("#cam-health [data-hstrip]")].find((x) => x.dataset.hstrip === HEALTH.drag.strip);  // the strips may have been drawn again
  if (!strip) return;
  const { from: a, move } = HEALTH.drag, b = hBinAt(strip, ev.clientX);
  if (move && a !== b) HEALTH.drag.moved = true;
  const by = move && Math.max(-move[0], Math.min(HEALTH.data.run.length - 1 - move[1], b - a));  // stops at the ends
  const sel = move ? [move[0] + by, move[1] + by] : [Math.min(a, b), Math.max(a, b)];
  if (HEALTH.sel && HEALTH.sel[0] === sel[0] && HEALTH.sel[1] === sel[1]) return;
  HEALTH.sel = sel;
  healthDetails();
};
const hDragEnd = (keep) => {
  if (!keep) HEALTH.sel = HEALTH.drag.was;
  HEALTH.drag = HEALTH.hover = null;
  healthDetails();
};
document.addEventListener("pointerdown", (ev) => {
  const s = ev.target.closest?.("#cam-health [data-hstrip]");
  if (!s || HEALTH.drag || !HEALTH.data || ev.button || !ev.isPrimary) return;
  const from = hBinAt(s, ev.clientX);
  HEALTH.drag = { from, strip: s.dataset.hstrip, room: hRoomAt(ev, s), id: ev.pointerId, was: HEALTH.sel, move: hGrabs(from) ? HEALTH.sel : null, moved: false };
  if (ev.pointerType === "mouse") { if (!HEALTH.drag.move) HEALTH.sel = [from, from]; HEALTH.cam = HEALTH.drag.room; healthDetails(); }  // a finger may be about to scroll
});
document.addEventListener("pointermove", (ev) => { if (HEALTH.drag?.id === ev.pointerId) hDragTo(ev); });
document.addEventListener("pointerup", (ev) => {
  if (HEALTH.drag?.id !== ev.pointerId) return;
  HEALTH.cam = HEALTH.drag.room;
  hDragTo(ev);
  if (HEALTH.drag.move && !HEALTH.drag.moved) HEALTH.sel = [HEALTH.drag.from, HEALTH.drag.from];
  hDragEnd(true);
});
document.addEventListener("pointercancel", (ev) => { if (HEALTH.drag?.id === ev.pointerId) hDragEnd(false); });
document.addEventListener("click", (ev) => {
  const r = ev.target.closest?.("[data-hrange]");
  if (r) {
    if (r.dataset.hrange !== "back") {
      HEALTH.range = +r.dataset.hrange;
      try { localStorage.setItem("vigie_health_span", HEALTH_RANGES[HEALTH.range][1]); } catch (_) {}
    }
    HEALTH.zoom = null; HEALTH.sel = HEALTH.hover = null;
    loadHealth(true);
    return;
  }
  const cam = ev.target.closest?.("[data-hcam]");
  if (cam) {
    HEALTH.cam = cam.dataset.hcam; HEALTH.all = false; HEALTH.drawn = ""; renderCamStats();
    if (!cam.closest("#cam-health")) $("c-health").scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  const by = ev.target.closest?.("[data-hby]");
  if (by) { HEALTH.all = by.dataset.hby === "type"; HEALTH.drawn = ""; renderCamStats(); return; }
  if (ev.target.closest?.("[data-hclear]")) { HEALTH.sel = null; healthDetails(); return; }
  if (ev.target.closest?.("[data-hzoom]") && HEALTH.data && HEALTH.sel) {  // the selection; a single bin, with as much again on each side
    const D = HEALTH.data, [i, j] = HEALTH.sel, pad = i === j ? 1 : 0;
    healthZoom(D.since + (i - pad) * D.step, D.since + (j + 1 + pad) * D.step);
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
      + ` data-tipid="hl-${c.room}-${a}" data-tip="${esc(hTip(b, D.run[i], D.step / 60, D, `${$t("Camera health")} · ${hWhen(a, a + D.step)}`))}"></span>`;
  }
  return out;
}
