// ---- Camera health: each camera's image requests and capture slots over time (vigie_alarm/camera_health: health.py,
// core/cam_metrics.py, one bucket per camera and minute, binned by the server). Two views:
// - Vigie tools › Monitoring › Camera health: a strip per camera over 1 h to 30 d (60 to 120 bins), made of
//   thin lanes, one per thing measured: ping, images, footage (a camera with `frigate`), signal (one with `signal`).
//   Every lane has the same colours, from fine to worst (hCol; the scales: hSev), so a lane says what, a colour how bad;
//   grey is private, hatched not measured. Names and the period's figures are written over the lanes. The pointer's
//   position picks a moment (no bin to aim at): a cursor on every strip, and that moment for every camera below. A row
//   ends with the camera in two words (camVerdict, limits: HEALTH_LIMITS). Beside the strips, or docked at the bottom of
//   a narrower window so that they show whatever the number of cameras, one camera (HEALTH.cam: the
//   one pointed at, or clicked) at that moment, else over the whole period (hCamera); "Compare all": the table of every
//   camera. A click on a strip pins the moment (Zoom in, Unpin). Then the period's worst moments (a click zooms on one).
// - the camera timelines (main page): a thin line under each, only where something went wrong (hState's classes).
// Frigate's footage is measured by Vigie less than a minute later (frigate.py); the camera timelines draw it from Frigate itself
// (timeline.js recGaps). Durations, ping times are histograms (the answer's `edges`, `ping_edges`): a percentile reads
// "≤ its bucket's upper edge".
// Alignment: a segment is `flex: <its bins>` with nothing else taking width (no border, gap or separator), so bin i
// spans exactly [i/n, (i+1)/n] of the strip, the same maths as the pointer (hBinAt), the glow, the pin and the ruler.

const HEALTH_RANGES = [["1 h", 3600, 60], ["3 h", 3 * 3600, 120], ["6 h", 6 * 3600, 180], ["24 h", 86400, 900], ["7 d", 7 * 86400, 7200], ["30 d", 30 * 86400, 21600]];
const HEALTH_REFRESH = 60e3, HEALTH_REFRESH_FINE = 20e3;  // ms; fine: bars of 3 min at most, where the last seconds show
const HEALTH = { range: 2, zoom: null, data: null, key: "", at: 0, busy: false, drawn: "", pin: null, hover: null, detHtml: "", cam: null, all: false };  // cam: the one detailed; all: the table of every camera instead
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
  if (HEALTH.busy || (!force && key === HEALTH.key && Date.now() - HEALTH.at < (w.step <= 180 ? HEALTH_REFRESH_FINE : HEALTH_REFRESH))) return;
  HEALTH.busy = true;
  try {
    const old = HEALTH.data;
    HEALTH.data = await ws({ type: "vigie_alarm/camera_health", ...w });
    if (HEALTH.pin != null && old?.step === HEALTH.data.step) {  // the bars moved on: the pin stays on its moment
      const i = HEALTH.pin - Math.round((HEALTH.data.since - old.since) / old.step);
      HEALTH.pin = i >= 0 && i < HEALTH.data.run.length ? i : null;
    }
    HEALTH.error = null;
  } catch (e) { HEALTH.error = e.message || String(e); }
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
function hMid(hist, edges) {  // the median, estimated inside its bucket (the lanes' colour and figure)
  const n = hSum(hist);
  if (!n) return null;
  let acc = 0;
  for (let i = 0; i < hist.length; i++) {
    if (acc + hist[i] >= n / 2) {
      const lo = i ? edges[i - 1] : 0, hi = edges[i] ?? edges[edges.length - 1];
      return lo + (hi - lo) * (n / 2 - acc) / hist[i];
    }
    acc += hist[i];
  }
  return null;
}
function hDist(hist, edges, unit) {  // a histogram as small bars, its counts in the tooltip
  const n = hSum(hist);
  if (!n) return "";
  const a = hist.findIndex((x) => x), used = hist.slice(a), max = Math.max(...used);
  const tip = used.map((x, i) => x ? `${a + i < edges.length ? `≤${edges[a + i]}` : `>${edges[edges.length - 1]}`} ${unit}: ${x} (${x / n < 0.001 ? "<0.1" : Math.round(1000 * x / n) / 10} %)` : "").filter(Boolean);
  return `<span class="h-dist" data-tip="${esc(lines(tip.join("\n")))}">${used.map((x) => `<i style="height:${x ? Math.max(12, Math.round(100 * Math.sqrt(x / max))) : 0}%"></i>`).join("")}</span>`;
}
function hSignal(r) {  // {dBm: readings} -> {mid, lo, hi}
  const v = Object.entries(r || {}).map(([k, n]) => [+k, n]).sort((x, y) => x[0] - y[0]), n = v.reduce((x, y) => x + y[1], 0);
  if (!n) return null;
  let acc = 0;
  return { mid: v.find(([, m]) => (acc += m) >= n / 2)[0], lo: v[0][0], hi: v[v.length - 1][0] };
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
  images(b) {
    const { ok, ko, slots, priv } = hCounts(b);
    if (!(ok + ko + slots)) return priv ? "off" : null;
    return Math.max(ok + ko ? hShare(ko / (ok + ko)) : 0, 0.6 * hShare(slots / (ok + ko + slots)));
  },
  footage(b) { return b.f && b.f[0] + b.f[1] ? hShare(hMissing(b)) : null; },
  signal(b) { const s = hSignal(b.r); return s ? Math.max(0, Math.min(1, (-55 - s.mid) / 30)) : null; },  // -55 dBm fine, -85 worst
};
function hCol(sev) {  // 0..1 -> a colour between --h0 and --h4 (24 steps: neighbours alike are drawn as one)
  const x = Math.round(Math.max(0, Math.min(1, sev)) * 24) / 6, k = Math.min(3, Math.floor(x));
  return `color-mix(in srgb, var(--h${k + 1}) ${Math.round((x - k) * 100)}%, var(--h${k}))`;
}
const hLanes = (c) => [(c.pinged || c.ping) && "ping", c.capture && "images", c.recorded && "footage", c.signal && "signal"].filter(Boolean);
function hFigure(lane, b, D) {  // the period's figure at a lane's end
  if (!b) return "";
  if (lane === "ping") { const m = hMid(b.gt, D.ping_edges); return m == null ? "" : `${m < 10 ? m.toFixed(1) : Math.round(m)} ms`; }
  if (lane === "images") { const { ok, ko } = hCounts(b), r = hRate(ok, ko); return r == null ? "" : `${r} %`; }
  if (lane === "footage") return b.f ? `${hRate(...b.f)} %` : "";
  const s = hSignal(b.r);
  return s ? `${dbmText(s.mid)} dBm` : "";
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
    b?.p && `${b.p} private`, b?.g?.[1] && `${b.g[1]} ping${b.g[1] > 1 ? "s" : ""} lost`, b?.x && `down ${b.x} min`,
    b?.f?.[1] && `footage missing ${dur(b.f[1])}`].filter(Boolean).join(" · ");
}
function hTip(b, ran, mins, D, title) {  // a bucket's details as tooltip lines (the timelines' line)
  const out = [title];
  if (!ran) return out.concat("No data: Vigie wasn't running").join("\n");
  if (!b) return out.concat("No request").join("\n");
  for (const [name, c, hist] of [["Direct", b.d, b.dt], ["HD", b.h, b.ht]]) {
    if (c && c[0] + c[1]) out.push(`${name} ${hRate(c[0], c[1])} % ok of ${c[0] + c[1]} · median ${hPct(hist, 0.5, D.edges) || "—"}, p95 ${hPct(hist, 0.95, D.edges) || "—"}`);
  }
  if (b.gt) out.push(`Ping median ${hPct(b.gt, 0.5, D.ping_edges, "ms")}, p95 ${hPct(b.gt, 0.95, D.ping_edges, "ms")}`);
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
      const b = i < n ? bins[i] : null, { ok, ko, down } = hCounts(b), [got, lost] = b?.g || [0, 0], pings = lost / (got + lost || 1);
      const bad = (ko && ko / (ok + ko) >= 0.02) || hMissing(b) >= 0.1 || pings >= 0.2;  // not for the odd segment or ping lost
      if (!bad && !down) { if (cur) { out.push(cur); cur = null; } continue; }
      cur = cur || { room, i, j: i, b: {}, score: 0 };
      cur.j = i;
      mergeBucket(cur.b, b);
      cur.score += (ok + ko ? ko / (ok + ko) : 0) * (b.n || mins) + down + (b.f?.[1] || 0) / 60 + (down ? 0 : pings * (b.n || mins) / 2);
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
const healthSpanName = () => HEALTH.zoom ? "in the period shown" : `last ${HEALTH_RANGES[HEALTH.range][0]}`;
const hShort = (s) => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
const hPercent = (f) => f > 0 && f < 0.001 ? "under 0.1 %" : `${f < 0.1 ? Math.round(1000 * f) / 10 : Math.round(100 * f)} %`;
function hWords(b) {  // what went wrong in a bucket, for a human, the worst first
  const { ok, ko, slots } = hCounts(b), [got, lost] = b.g || [0, 0], out = [];
  if (b.x) out.push([2 * b.x / (b.n || 1), `offline ${hShort(60 * b.x)}`]);
  if (ko) out.push([ko / (ok + ko), `${hPercent(ko / (ok + ko))} of images failed`]);
  if (b.f?.[1]) out.push([hMissing(b), `${hShort(b.f[1])} of footage missing`]);
  if (lost / (got + lost || 1) >= 0.01 && !b.x) out.push([lost / (got + lost) / 3, `${hPercent(lost / (got + lost))} of pings lost`]);
  if (!ko && slots) out.push([0, `${slots} image${slots > 1 ? "s" : ""} skipped`]);
  return out.sort((x, y) => y[0] - x[0]).map(([, t]) => t);
}
function camVerdict(c) {  // {level: ok | warn | bad | off, label, why, now: it is so right now}, null while loading
  const D = HEALTH.data, b = D?.total[c.room];
  if (c.ping?.state === "off" || S.engine.lost.includes(c.room)) return { level: "bad", label: "Offline", why: c.ping?.since ? `since ${hm(c.ping.since)}` : "no answer", now: true };
  if (c.privacy?.state === "on") return { level: "off", label: "Private", why: "not watching now", now: true };
  if (Object.keys(c.images?.backoff_until || {}).length) return { level: "warn", label: "No images", why: "it answers, but its images fail", now: true };
  if (!D) return null;
  if (!b) return { level: "off", label: "No data", why: "nothing measured in this period" };
  const L = HEALTH_LIMITS, { ok, ko } = hCounts(b), [got, lost] = b.g || [0, 0], share = Math.max(ok + ko ? ko / (ok + ko) : 0, hMissing(b));
  const ms = hMid(b.gt, D.ping_edges), sig = hSignal(b.r), words = hWords(b);
  if (share >= L.bad) return { level: "bad", label: "Unreliable", why: words[0] };
  if (share >= L.gaps || (got + lost && lost / (got + lost) >= L.pings)) return { level: "warn", label: "Some gaps", why: words[0] };
  if (sig && sig.mid < L.weak) return { level: "warn", label: "Weak signal", why: `${dbmText(sig.mid)} dBm` };
  if (ms > L.slow) return { level: "warn", label: "Slow", why: `ping usually ${Math.round(ms)} ms` };
  const bins = D.rooms[c.room] || [];
  let last = -1;
  bins.forEach((x, i) => { if (x && (hCounts(x).ko || hMissing(x) > 0.02 || x.x)) last = i; });
  return { level: "ok", label: "Good", why: last < 0 ? "no problem" : `last hiccup ${dayStart(D.since + last * D.step) === dayStart(Date.now() / 1000) ? "" : shortDay(D.since + last * D.step) + " "}${hm(D.since + last * D.step)}` };
}

function healthHtml(D, cams, w) {
  const btns = HEALTH_RANGES.map(([label], i) => `<button data-hrange="${i}" aria-pressed="${!HEALTH.zoom && HEALTH.range === i}">${label}</button>`).join("")
    + (HEALTH.zoom ? `<button data-hrange="back" aria-pressed="true" data-tip="Back to the ${HEALTH_RANGES[HEALTH.range][0]}">${esc(hWhen(w.since, w.until))} ✕</button>` : "");
  const head = `<div class="h-head"><h3>Camera health</h3><span class="seg">${btns}</span>`
    + `<span class="small muted hint">${hSpan(w.step)} per bar</span><button data-hall aria-pressed="${HEALTH.all}">Compare all</button></div>`;
  if (!D) return head + `<div class="small muted" style="margin-top:10px">${HEALTH.error ? esc(HEALTH.error) : "loading…"}</div>`;
  const step = D.step, since = D.since, n = D.run.length, until = since + n * step;
  const pct = (t) => (t - since) / (until - since) * 100;
  const rows = cams.map((c) => {
    const bins = D.rooms[c.room] || [], total = D.total[c.room];
    const lanes = hLanes(c).map((lane) => {
      const look = (i) => {
        const v = D.run[i] && bins[i] ? HSEV[lane](bins[i], D, c) : null;
        return v == null ? 'class="h-nd"' : v === "off" ? 'class="h-off"' : `style="background:${hCol(v)}"`;
      };
      let segs = "";
      for (let i = 0, j; i < n; i = j) {
        const st = look(i);
        for (j = i + 1; j < n && look(j) === st;) j++;
        segs += `<i ${st.startsWith("style") ? `${st.slice(0, -1)};flex:${j - i} 1 0"` : `${st} style="flex:${j - i} 1 0"`}></i>`;
      }
      return `<div class="h-lane">${segs}<span class="l">${lane}</span><span class="v">${esc(hFigure(lane, total, D))}</span></div>`;
    }).join("");
    return `<div class="h-row" data-hrow="${c.room}"><div><div class="h-strip" data-hstrip="${c.room}"><div class="h-lanes">${lanes}</div>`
      + `<span class="h-label">${esc(roomName(c.room))}</span><span class="h-pin" hidden></span><span class="h-cur" hidden></span></div>`
      + `<div class="h-ruler" style="--n:${n}"></div></div><button class="h-verdict" data-hcam="${c.room}"></button></div>`;
  }).join("");
  const worst = hWorst(D);
  HEALTH.worst = worst;
  const wm = worst.length ? worst.map((x, k) => {
    const t0 = since + x.i * step, t1 = since + (x.j + 1) * step;
    if (!x.room) return `<div class="h-wm small" data-hworst="${k}"><span class="h-sw h-nd"></span><b>All cameras</b><span class="muted">${esc(hWhen(t0, t1))}</span><span class="muted">Vigie wasn't running</span></div>`;
    const cam = cams.find((c) => c.room === x.room) || {};
    const sev = Math.max(...["ping", "images", "footage"].map((l) => +HSEV[l](x.b, D, cam) || 0));  // its swatch: its worst lane
    return `<div class="h-wm small" data-hworst="${k}"><span class="h-sw" style="background:${hCol(sev)}"></span><b>${esc(roomName(x.room))}</b>`
      + `<span class="muted">${esc(hWhen(t0, t1))}</span><span class="muted">${esc(hWords(x.b).join(", "))}</span></div>`;
  }).join("") : `<div class="small muted">Nothing</div>`;
  return head + `<div class="h-main"><div class="h-left">` + rows + `<div class="h-axisrow"><div class="h-axis tlaxis">${niceAxis(since, until, pct)}</div></div>`
    + `<div class="h-worst"><div class="small muted" style="margin-bottom:4px">What went wrong</div>${wm}</div></div>`
    + `<div class="h-det small" id="h-det"></div></div>`;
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
  if (!healthCams().some((c) => c.room === HEALTH.cam)) {  // the first with something to say
    const v = healthCams().map((c) => [c.room, camVerdict(c)?.level]);
    HEALTH.cam = (v.find(([, l]) => l === "bad") || v.find(([, l]) => l === "warn") || v[0] || [])[0];
  }
  box.querySelector(".h-main").classList.toggle("all", HEALTH.all);  // one camera: beside the strips, or docked under them (panel.css)
  box.querySelectorAll("[data-hrow]").forEach((row) => {
    const v = camVerdict(healthCams().find((c) => c.room === row.dataset.hrow) || { room: "" }), b = row.querySelector(".h-verdict");
    row.classList.toggle("on", !HEALTH.all && row.dataset.hrow === HEALTH.cam);
    const html = v ? `<b><span class="dot ${v.level === "off" ? "" : v.level}"></span> ${esc(v.label)}</b><span class="muted small">${esc(v.why)}</span>` : "";
    if (b.dataset.html !== html) { b.innerHTML = b.dataset.html = html; }
  });
  // Always the same frame, whatever the moment: a one-line header (its buttons hidden, not removed), then the same lines
  // per camera, one per measure. Nothing hovered or pinned: the whole period, each camera with what it is doing now.
  const cams = healthCams(), pinned = HEALTH.pin != null && (HEALTH.hover == null || HEALTH.hover === HEALTH.pin);
  const times = (hist, edges, unit) => [0.5, 0.95, 1].map((q) => `<td>${esc(hPct(hist, q, edges, unit) || "")}</td>`).join("") + `<td>${hDist(hist || [], edges, unit)}</td>`;
  const wide = (text) => `<td colspan="5"><div>${text}</div></td>`;
  const share = (ok, ko) => ok + ko ? `<span${ko ? ' class="bad"' : ""}>${hRate(ok, ko)} %</span> of ${ok + ko}` : "—";
  const linesOf = (c, b) => {  // [measure, its cells] of a camera's bucket
    const out = [], lanes = hLanes(c), x = b || {};
    if (lanes.includes("ping")) {
      const down = x.x ? `<span class="bad">down ${x.x} min</span>` : "", [got, lost] = x.g || [0, 0];
      out.push(["ping", got ? `<td>${share(got, lost)}</td>${times(x.gt, D.ping_edges, "ms")}` : wide(down || (lost ? `<span class="bad">no answer</span> to ${lost}` : b && c.ping ? "up" : "—"))]);
    }
    if (lanes.includes("images")) {
      out.push(["image", `<td>${share(...(x.d || [0, 0]))}</td>${times(x.dt, D.edges, "s")}`]);
      if (c.hd) out.push(["HD", `<td>${share(...(x.h || [0, 0]))}</td>${times(x.ht, D.edges, "s")}`]);
    }
    if (lanes.includes("footage")) out.push(["footage", wide(x.f ? `${share(...x.f).replace(/ of .*/, "")}${x.f[1] ? ` · ${dur(x.f[1])} missing` : ""}` : "—")]);
    if (lanes.includes("signal")) {
      const g = hSignal(x.r);
      out.push(["signal", wide(g ? `${dbmText(g.mid)} dBm${g.lo < g.hi ? ` · from ${dbmText(g.lo)} to ${dbmText(g.hi)}` : ""}` : "—")]);
    }
    const probs = hProblems({ e: x.e, s: x.s, m: x.m, p: x.p, x: x.g?.[0] ? x.x : 0 });
    out.push(["", wide(probs ? `<span data-tip="${esc(probs)}">${esc(probs)}</span>` : "")]);
    return out;
  };
  let title, note = "", bucket = (c) => D.total[c.room], nowOf = healthNow;
  if (i == null) {
    const until = D.since + D.run.length * D.step;
    title = `<b>Whole period</b>`;
    note = hWhen(D.since, Math.min(until, Date.now() / 1000));
  } else {
    const t0 = D.since + i * D.step, mins = D.step / 60, ran = D.run[i];
    title = `<b>${esc(hWhen(t0, t0 + D.step))}</b>`;
    note = ran >= mins ? "" : ran ? `Vigie ran ${ran} of ${mins} min` : "no data";
    bucket = (c) => ran ? D.rooms[c.room]?.[i] : null;
    nowOf = () => "";
  }
  const btns = `<span class="h-btns"${pinned ? "" : " hidden"}>${i != null && D.step > 60 ? `<button data-hzoom="${i}">Zoom in</button>` : ""}<button data-hunpin>Unpin</button></span>`;
  const cam = cams.find((c) => c.room === HEALTH.cam);
  const head = `<div class="h-dhead">${HEALTH.all || !cam ? "" : `<b class="h-name">${esc(roomName(cam.room))}</b>`}${title}${note ? `<span class="muted">${esc(note)}</span>` : ""}<span class="h-right">${btns}</span></div>`;
  if (!HEALTH.all && cam) {
    const one = head + hCamera(cam, bucket(cam), D, i == null);
    if (one !== HEALTH.detHtml) { det.innerHTML = HEALTH.detHtml = one; keepTip(); }
    return;
  }
  const html = head
    + `<table><colgroup><col style="width:16%"><col style="width:11.5%"><col style="width:21.5%"><col style="width:12.5%"><col style="width:12.5%"><col style="width:12.5%"><col></colgroup>`
    + `<tr><th></th><th></th><th>ok</th><th>median</th><th>p95</th><th>longest</th><th></th></tr>`
    + cams.map((c) => {
      const rows = linesOf(c, bucket(c)), now = nowOf(c);
      return `<tbody>${rows.map(([name, cells], k) => `<tr>${k ? "" : `<td class="nm" rowspan="${rows.length}">${esc(roomName(c.room))}${now ? `<br>${now}` : ""}</td>`}<td>${name}</td>${cells}</tr>`).join("")}</tbody>`;
    }).join("") + `</table>`;
  if (html !== HEALTH.detHtml) { det.innerHTML = HEALTH.detHtml = html; keepTip(); }
}

// One camera's bucket for a human: its three times (how long usually, nearly always, at worst; the distribution over the
// same scale at every moment: the whole period's), then the rest in a line each.
const hNum = (v, unit) => unit === "ms" ? `${v < 10 ? v.toFixed(1) : Math.round(v)} ms` : v < 0.1 ? "0.1 s" : `${v < 1 ? v.toFixed(2) : v.toFixed(1)} s`;
function hCamera(c, b, D, whole) {
  const T = D.total[c.room] || {}, x = b || {}, lanes = hLanes(c);
  const block = (name, [ok, ko], hist, all, edges, unit, verb) => {
    const n = hSum(hist), a = (all || []).findIndex((v) => v), z = (all || []).length, max = Math.max(1, ...(hist || []));
    const bars = a < 0 ? "" : `<div class="h-big" data-tip="${esc(lines((hist || []).map((v, i) => v ? `up to ${edges[i] ?? "more"} ${unit}: ${v} (${hPercent(v / n)})` : "").filter(Boolean).join("\n")))}">`
      + Array.from({ length: z - a }, (_, i) => { const v = hist?.[a + i] || 0; return `<i style="height:${v ? Math.max(4, Math.round(78 * Math.sqrt(v / max))) : 0}%"><u>${v && (z - a <= 14 || v >= n / 50) ? v < 1000 ? v : `${(v / 1000).toFixed(v < 9950 ? 1 : 0)}k` : ""}</u></i>`; }).join("")
      + `</div><div class="h-ends muted"><span>${a ? edges[a - 1] : 0} ${unit}</span><span>${edges[z - 1] ?? `over ${edges[edges.length - 1]}`} ${unit}</span></div>`;
    return `<div class="h-block"><div class="h-bt">${name}</div>`
      + (n ? `<div class="h-usual">usually <b>${hNum(hMid(hist, edges), unit)}</b></div><div class="muted small">95 % within ${hPct(hist, 0.95, edges, unit).slice(1)}, longest ${hPct(hist, 1, edges, unit).slice(1)}</div>`
        : `<div class="h-usual muted">${ko ? "none" : "nothing"}</div><div class="muted small">${ko ? "no answer" : "not measured"}</div>`)
      + bars + `<div class="small ${ko ? "bad" : "muted"}">${ok + ko ? ko ? `${ko} of ${(ok + ko).toLocaleString()} ${verb} (${hPercent(ko / (ok + ko))})` : `all ${ok.toLocaleString()} worked` : ""}</div></div>`;
  };
  const blocks = [lanes.includes("ping") && block("Ping", x.g || [0, 0], x.gt, T.gt, D.ping_edges, "ms", "lost"),
    lanes.includes("images") && block("Still images", x.d || [0, 0], x.dt, T.dt, D.edges, "s", "failed"),
    lanes.includes("images") && c.hd && block("HD images", x.h || [0, 0], x.ht, T.ht, D.edges, "s", "failed")].filter(Boolean).join("");
  const facts = [], sig = hSignal(x.r), errs = hProblems({ e: x.e, s: x.s, m: x.m, p: x.p });
  if (lanes.includes("footage")) facts.push(["Footage", !x.f ? "not measured" : x.f[1] ? `<span class="bad">${hShort(x.f[1])} missing</span> (${hRate(...x.f)} % recorded)` : "complete"]);
  if (lanes.includes("signal")) facts.push(["Wi-Fi signal", sig ? `${sig.mid >= -60 ? "good" : sig.mid >= HEALTH_LIMITS.weak ? "fair" : "weak"} (${dbmText(sig.mid)} dBm${sig.lo < sig.hi ? `, from ${dbmText(sig.lo)} to ${dbmText(sig.hi)}` : ""})` : "not measured"]);
  if (x.x) facts.push(["Offline", `<span class="bad">${hShort(60 * x.x)}</span>`]);
  if (errs) facts.push(["Image problems", esc(errs)]);
  const now = whole ? healthNow(c) : "";
  if (now) facts.push(["Now", now]);
  return `<div class="h-blocks">${blocks}</div><div class="h-facts">${facts.map(([k, v]) => `<div><span class="muted">${k}</span><span>${v}</span></div>`).join("")}</div>`;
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
  if (s && HEALTH.pin == null && s.dataset.hstrip !== HEALTH.cam) { HEALTH.cam = s.dataset.hstrip; HEALTH.hover = null; }  // pinned: the camera stays
  if (i !== HEALTH.hover && (s || HEALTH.hover != null)) { HEALTH.hover = i; healthDetails(); }
});
document.addEventListener("click", (ev) => {
  const r = ev.target.closest?.("[data-hrange]");
  if (r) {
    if (r.dataset.hrange !== "back") {
      HEALTH.range = +r.dataset.hrange;
      try { localStorage.setItem("vigie_health_span", HEALTH_RANGES[HEALTH.range][1]); } catch (_) {}
    }
    HEALTH.zoom = null; HEALTH.pin = HEALTH.hover = null;
    loadHealth(true);
    return;
  }
  const s = ev.target.closest?.("#cam-health [data-hstrip]");
  if (s) { HEALTH.pin = hBinAt(s, ev.clientX); HEALTH.cam = s.dataset.hstrip; healthDetails(); return; }
  const cam = ev.target.closest?.("[data-hcam]");
  if (cam) {
    HEALTH.cam = cam.dataset.hcam; HEALTH.all = false; HEALTH.drawn = ""; renderCamStats();
    if (!cam.closest("#cam-health")) $("c-health").scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (ev.target.closest?.("[data-hall]")) { HEALTH.all = !HEALTH.all; HEALTH.drawn = ""; renderCamStats(); return; }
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
      + ` data-tipid="hl-${c.room}-${a}" data-tip="${esc(lines(hTip(b, D.run[i], D.step / 60, D, `Camera health · ${hWhen(a, a + D.step)}`)))}"></span>`;
  }
  return out;
}
