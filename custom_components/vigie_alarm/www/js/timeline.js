// ---- Per-camera event timeline
const tlHours = () => S?.config?.timeline_hours || 3;  // the live period's length: the configuration's panel.timeline_hours
try { localStorage.removeItem("vigie_tl_hours"); } catch (_) {}  // the former hours picker's choice
function niceAxis(t0, t1, pct, edges = true) {
  // Ticks at round local times, about 6 labels; the start and the end are labelled at the edges (with the day
  // when the range crosses midnight); midnight is labelled with its day.
  const span = t1 - t0, step = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 345600, 604800].find((x) => span / x <= 6) || 604800;
  const off = -new Date(t0 * 1000).getTimezoneOffset() * 60, fmt = (t) => step < 60 ? hhmmss(t) : hm(t);
  const crosses = dayStart(t0) !== dayStart(t1), lo = edges ? (crosses ? 22 : 15) : 3, hi = edges ? 85 : 97;
  let out = edges ? `<span class="edge-l" style="left:0;top:4px">${crosses ? shortDay(t0) + " " : ""}${fmt(t0)}</span><span class="last" style="left:100%;top:4px">${fmt(t1)}</span>` : "";
  for (let t = Math.ceil((t0 + off) / step) * step - off; t < t1; t += step) {
    const x = pct(t), mid = dayStart(t) === t;
    out += `<span class="tick" style="left:${x.toFixed(2)}%"></span>` + (x > lo && x < hi ? `<span${mid ? ' class="day"' : ""} style="left:${x.toFixed(2)}%;top:4px">${mid ? shortDay(t) : fmt(t)}</span>` : "");
  }
  return out;
}

const sessEnd = (s) => s.ended ?? nowS();
function spansIn(t0, t1) {  // every session's incident spans (server side: incident_spans) that overlap [t0, t1]
  return (S?.sessions || []).flatMap((s) => (s.incidents || []).map((i) => ({ ...i, t1: i.t1 ?? sessEnd(s) })))
    .filter((i) => i.t1 >= t0 && i.t0 <= t1);
}
// garden watch level 1 (warning) yellow, level 2 (siren) orange; alarm countdown amber, alarm red
const incColor = (i) => i.kind === "garden" ? (i.level >= 2 ? "var(--st-likely_human)" : "var(--st-possible_human)")
  : i.level >= 3 ? "var(--bad)" : "var(--warn)";
// ---- A session's segments: its time cut by its spans (server side: incident_spans). Where a span runs, it replaces the session's
// band (its colour, icon and name; a click on the period bar zooms on it); where spans overlap, the most severe shows
// (the alarm, then the garden watch, then a visit).
const SPAN_RANK = { alarm: 30, garden: 20, visit: 10 };
const spanRank = (i) => (SPAN_RANK[i.kind] || 0) + (i.level || 0);
function sessionSegments(x) {  // [{t0, t1, span: the incident span, or null: the session itself}], in time order
  const s0 = x.started, s1 = sessEnd(x);
  const spans = (x.incidents || []).map((i) => ({ ...i, t1: i.t1 ?? s1 })).filter((i) => i.t1 > i.t0);
  const cuts = [...new Set([s0, s1, ...spans.flatMap((i) => [i.t0, i.t1])])].filter((t) => t >= s0 && t <= s1).sort((a, b) => a - b);
  const out = [];
  for (let k = 0; k < cuts.length - 1; k++) {
    const a = cuts[k], b = cuts[k + 1], mid = (a + b) / 2;
    const span = spans.filter((i) => i.t0 <= mid && mid < i.t1).sort((p, q) => spanRank(q) - spanRank(p))[0] || null;
    const last = out[out.length - 1];
    if (last && last.span === span) last.t1 = b;
    else out.push({ t0: a, t1: b, span });
  }
  return out;
}
function segLook(x, g) {  // a segment's colour, icon and name
  const i = g.span;
  if (!i) return { c: x.ended == null ? "var(--accent)" : "var(--muted)", icon: sessionIcon(x), name: sessionName(x) };
  if (i.kind === "visit") return { c: "var(--span-visit)", icon: ic("account"), name: $t("Visit") };
  if (i.kind === "garden") return { c: incColor(i), icon: ic("tree"), name: i.level >= 2 ? $t("Garden watch: siren") : $t("Garden watch") };
  return { c: incColor(i), icon: ic(i.level >= 3 ? "bell-ring" : "timer-sand"), name: i.level >= 3 ? $t("Alarm") : $t("Countdown") };
}
function segTip(x, g) {
  const L = segLook(x, g), by = g.span?.by ? ` · ${esc(g.span.by)}` : "";
  const end = g.span ? (g.span.t1 == null && x.ended == null ? $t("now") : hm(g.t1)) : (x.ended == null ? $t("now") : hm(g.t1));
  return `<b>${L.icon} ${esc(L.name)}</b>${by}<div>${hm(g.t0)} → ${end} · ${dur(g.t1 - g.t0)}</div>`
    + (g.span ? `<div class="muted">${sessionIcon(x)} ${$t`${esc(sessionName(x))} session`}</div>` : `<div>${esc(sessionWhen(x))}</div>`);
}
const sessionsIn = (t0, t1) => (S?.sessions || []).filter((x) => sessEnd(x) >= t0 && x.started <= t1);
function zoneBands(t0, t1, pct) {  // a zone timeline's sessions as the period bar's: each segment a tinted band under a coloured top
  // line, its icon and name (the name where the band is wide enough: the card is a third of the bar)
  return sessionsIn(t0, t1).flatMap((x) => sessionSegments(x).map((g) => {
    const L = segLook(x, g), a = pct(g.t0), w = Math.max(0, pct(g.t1) - a);
    return `<span class="ss${g.span ? " sp" : ""}" style="left:${a.toFixed(2)}%;width:${w.toFixed(2)}%;--c:${L.c}"><span class="nm">${w > 2 ? L.icon : ""} ${w > 20 ? esc(L.name) : ""}</span></span>`;
  })).join("");
}
function spanStrip(t0, t1, pct) {  // the line under the session band's alarm lane: its spans, each in its colour (nothing while just armed)
  return sessionsIn(t0, t1).flatMap((x) => sessionSegments(x).filter((g) => g.span).map((g) => {
    const a = pct(g.t0);
    return `<span class="span" style="left:${a.toFixed(2)}%;width:${Math.max(0, pct(g.t1) - a).toFixed(2)}%;--c:${segLook(x, g).c}"></span>`;
  })).join("");
}

// ---- Sensor key points: each zone's presence sensors (the configuration's zones.<name>.sensors: a camera's own person or
// motion detection, a PIR…), read from the
// recorder for the timelines' window, every 30 s at most (and at once when the window moves). One key point per
// pulse, at the moment it turns on, never merged; the off is ignored (like the person detection, it is sometimes
// missed, which would draw a long event).
const MOTION = { t0: 0, t1: 0, at: 0, busy: false, by: {} };  // by: entity -> [the moments it turned on]
function ensureMotion() {
  const ents = [...(S?.cameras || []), ...(S?.zones || [])].flatMap((c) => (c.sensors || []).map((s) => s.entity));
  if (!ents.length || MOTION.busy) return;
  const [t0, t1] = tlRange(), live = t1 >= nowS() - 5;
  const covered = t0 >= MOTION.t0 && (live ? Date.now() - MOTION.at < 30e3 : t1 <= MOTION.t1);
  if (covered && MOTION.at) return;
  MOTION.busy = true;
  const iso = (t) => new Date(t * 1000).toISOString();
  ws({ type: "history/history_during_period", start_time: iso(t0), ...(live ? {} : { end_time: iso(t1) }),
       entity_ids: ents, minimal_response: true, no_attributes: true })
    .then((r) => {
      const by = {};
      for (const e of ents) {
        const rows = r[e] || [];
        by[e] = rows.filter((x, i) => x.s === "on" && (i > 0 || x.lu > t0 + 1)).map((x) => x.lu);  // the first row: the state at t0, not a change
      }
      Object.assign(MOTION, { t0, t1, at: Date.now(), by });
      renderCams();
    })
    .catch(() => { MOTION.at = Date.now(); })  // no history: try again in 30 s
    .finally(() => { MOTION.busy = false; });
}
const motionPoints = (entity, t0, t1) => (MOTION.by[entity] || []).filter((t) => t >= t0 && t <= t1);
function motionMarks(c, t0, t1, pct) {  // every sensor of the zone, as short ticks among the events (drawn under them); the tooltip says which
  const sens = c.sensors || [];
  if (!sens.length) return "";
  const pts = sens.flatMap((s) => motionPoints(s.entity, t0, t1).map((t) => ({ t, s }))).sort((a, b) => a.t - b.t);
  return pts.map(({ t, s }) =>
    `<span class="mk" style="left:${pct(t).toFixed(2)}%" data-mk="${c.room}" data-t="${Math.round(t)}"`
      + ` data-tipid="mk-${c.room}-${Math.round(t)}-${esc(s.entity)}" data-tip="${esc(`${s.kind === "person" ? $t("Person") : $t("Motion")} · ${s.name || s.entity}${s.check ? $t(" (starts a check)") : ""} · ${hm(t)}`)}"></span>`).join("");
}

const tlRank = (e) => e.mode === "contact" ? 0.5 : e.mode === "area" ? (evSt(e) === "tamper" ? 4.5 : 0.4)  // doors above the snapshots, tampering high
  : STATUS_RANK[e.status] ?? 0;
function timelineHtml(c, hist, selT, win = null, capAt = undefined) {
  // hist: newest first. Markers are positioned by time; the most severe is drawn on top where they overlap.
  // Bounds: the last `hours`, or the period (#pbar), or `win` ([t0, t1], drawn like a period).
  // While it plays: a strip around the clock (film_bar.js).
  const film = !win && filmRoom(c.room);
  const now = nowS(), hours = tlHours(), sess = film || !PERIOD.last || !!win;
  const [t0, t1] = film ? [filmCut(), filmCut() + 3 * filmWide()] : win || tlRange(), span = t1 - t0;
  const evs = hist.filter((e) => e.t >= t0 - 1 && e.t <= t1 + (sess ? 30 : 60)).sort((a, b) => tlRank(a) - tlRank(b));
  const pct = (t) => Math.max(0, Math.min(100, (t - t0) / span * 100));
  const bands = film ? "" : capCursor(c, t0, t1, pct, capAt);
  const tlData = c.capture || recorded(c) ? ` data-room="${c.room}" data-t0="${t0}" data-t1="${t1}"` : "";  // a click: the capture (or Frigate's frame) at that moment
  const marks = evs.map((e) => {
    const st = evSt(e);
    const minor = st === "trace" || st === "false_positive" || st === "area";
    return `<button class="m ${minor ? "minor " : ""}${e.pending ? "pending " : ""}${e.t === selT ? "sel" : ""}" style="left:${pct(e.t).toFixed(2)}%;--c:var(--st-${st})"`
      + ` data-tl="${c.room}" data-t="${e.t}" data-tipid="tl-${c.room}-${e.t}" data-tip-html="${esc(tlTip(e))}"></button>`;
  }).join("");
  const motion = zoneRecord(c, t0, t1, pct);
  const zb = zoneBands(t0, t1, pct);
  const skips = win ? "" : filmSkips(c.room), box = `<div class="tlb">${skips}`;
  if (film) {
    return `<div class="tlb film">${skips}<div class="tl"${tlData}>${filmHtml(zb + motion + marks + filmFuture(pct), t0, c.room)}</div><div class="tlaxis">${filmAxis(t0, t1, pct)}</div></div>`;
  }
  if (sess) {
    return `${box}<div class="tl"${tlData}>${zb}${bands}${motion}${marks}</div><div class="tlaxis">${niceAxis(t0, t1, pct)}</div></div>`;
  }
  // Axis: ticks every 30 min (hour labels) up to 4 h, hourly beyond; labels thinned so they never touch.
  const tickStep = hours <= 4 ? 1800 : 3600, labelEvery = hours <= 4 ? 3600 : hours <= 8 ? 3600 : hours <= 16 ? 7200 : 10800;
  const ticks = [];
  for (let t = Math.ceil(t0 / tickStep) * tickStep; t < now; t += tickStep) {
    const d = new Date(t * 1000), label = t % labelEvery === 0 || (labelEvery > 3600 && d.getMinutes() === 0 && d.getHours() % (labelEvery / 3600) === 0);
    const x = pct(t);
    ticks.push(`<span class="tick" style="left:${x.toFixed(2)}%"></span>` + (label && x > 4 && x < 86 ? `<span style="left:${x.toFixed(2)}%;top:4px">${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}</span>` : ""));
  }
  const axis = `<div class="tlaxis">${ticks.join("")}<span class="last" style="left:100%;top:4px;opacity:.7">${$t("now")}</span></div>`;
  return `${box}<div class="tl"${tlData}>${zb}${bands}${motion}${marks}</div>${axis}</div>`;
}

// What was recorded of a zone, the same on its card's timeline and on the viewer's bar (tid: a prefix for the tooltips' ids
// there): hatching where nothing records, missing footage (recGaps), its sensors' key points, its camera's health.
const zoneRecord = (c, t0, t1, pct, tid = "") => (recGaps(c, t0, t1, pct) + clipMarks(c, t0, t1, pct) + motionMarks(c, t0, t1, pct) + tlHealth(c, t0, t1, pct)).replace(/data-tipid="/g, `data-tipid="${tid}`);
function clipMarks(c, t0, t1, pct) {  // its own clips that are no event (recordings.events: false): a line along the bottom, where ▶ plays them.
  // A narrow one takes the click (its start: too thin to aim at); in a wide one, the moment clicked.
  if (c.frigate) return "";  // Frigate's footage plays
  return (c.footage || []).filter((e) => e.clip[0] < t1 && e.clip[1] > t0).map(({ clip: [a, b] }) => {
    const x = pct(Math.max(a, t0)), y = pct(Math.min(b, t1));
    return `<span class="ownclip${y - x < 1.5 ? " pick" : ""}" style="left:${x.toFixed(2)}%;width:${(y - x).toFixed(2)}%" data-mk="${c.room}" data-t="${a}"`
      + ` data-tipid="oc-${c.room}-${a}" data-tip="${esc(`${$t("Camera's own recording")} · ${hhmmss(a)} · ${dur(b - a)}`)}"></span>`;
  }).join("");
}
function capCursor(c, t0, t1, pct, capAt = undefined) {  // a line at the image shown
  // capAt: the capture moment shown (the viewer's); undefined: the card's, null: none
  const v = view[c.room] || {};
  let curT = capAt;
  if (capAt === undefined) {  // the card's: the image it shows (its window loaded), else nothing yet
    const W = !v.t && v.cap ? capWin(c.room, v.cap.at) : null;
    curT = !v.t && v.cap && showsStill(c, W ? W.L : null, v.cap.at) ? v.cap.at  // Frigate's frame: the moment clicked, not the nearest capture image
      : W && W.L.length ? W.L[capNearest(W.L, v.cap.at)].t : null;
  }
  return curT != null && curT >= t0 && curT <= t1 ? `<span class="capcur" style="left:${pct(curT).toFixed(2)}%"></span>` : "";
}
// Where a camera has nothing to show, and where Frigate's footage is missing (footage.js reads it):
// - a capture image or Frigate's footage: the plain track;
// - neither: hatched (a Frigate camera: only once its footage of that stretch has been read);
// - every gap in Frigate's footage, however short (after its first footage read, before its newest FOOT_SETTLE s):
//   an amber mark along the bottom, where the camera's health shows.
const FOOT_SETTLE = 60;
function spanSub(A, B, t0, t1) {  // the parts of A (merged, sorted) within [t0, t1] outside B (merged, sorted)
  return A.flatMap(([a, b]) => (b > t0 && a < t1 ? spanMissing(B, Math.max(a, t0), Math.min(b, t1)) : []));
}
function privSpans(room) {  // the stretches the camera health (health.js) says were private: Frigate pauses recording then (frigate.pause_in_privacy)
  const D = TLH.data, bins = D?.rooms[room];
  return bins ? bins.flatMap((b, i) => (b?.p ? [[D.since + i * D.step, D.since + (i + 1) * D.step]] : [])) : [];
}
function recGaps(c, t0, t1, pct) {
  if (!c.capture && !c.frigate) return "";  // nothing records it: nothing to say
  const now = nowS(), end = Math.min(t1, now);
  if (end <= t0) return "";
  const caps = spanMerge(c.capture ? (c.captures || []).map((k) => [k.t0, k.t1 ?? now]) : [], 0);
  const F = c.frigate ? FOOT.by[c.room] : null, foot = F?.spans || [];
  const unread = c.frigate ? spanMissing(F?.seen || [], t0, end) : [];
  const box = (a, b) => `--l:${pct(a).toFixed(2)};left:${pct(a).toFixed(2)}%;width:${(pct(b) - pct(a)).toFixed(2)}%`;
  const hatch = spanMissing(spanMerge([...caps, ...foot, ...unread], 0), t0, end)
    .filter(([a, b]) => pct(b) - pct(a) >= 0.3).map(([a, b]) => `<span class="capgap" style="${box(a, b)}"></span>`);
  let miss = [];
  if (foot.length) {
    const from = Math.max(t0, foot[0][0]), to = Math.min(end, now - FOOT_SETTLE);
    if (to > from) miss = spanMissing(spanMerge([...foot, ...unread, ...privSpans(c.room)], 0), from, to);  // not recorded while private: no fault
  }
  return hatch.join("") + miss.map(([a, b]) => `<span class="nofoot" style="${box(a, b)}"`
    + ` data-tipid="nf-${c.room}-${Math.round(a)}" data-tip="${esc(`${$t("Frigate footage missing")} · ${b - a < 120 ? `${hhmmss(a)} → ${hhmmss(b)}` : `${hm(a)} → ${hm(b)}`} (${dur(b - a)})`)}"></span>`).join("");
}
function tlAt(tl, x) {  // the moment under x on a timeline (its data-t0 / data-t1: the times at its edges)
  const r = tl.getBoundingClientRect(), film = tl.closest(".film"), t0 = film ? FB.pos - filmHalf() : +tl.dataset.t0, t1 = film ? FB.pos + filmHalf() : +tl.dataset.t1;
  return t0 + Math.max(0, Math.min(1, (x - r.left) / (r.width || 1))) * (t1 - t0);
}
// The time under the pointer over a camera's timeline or the period bar, just above it, with a film where the camera has
// footage at that second, Frigate's or a clip of its own (the period bar: the viewer's camera) (a finger: while it drags along the camera's).
const tlHov = document.createElement("div");
tlHov.className = "tlhov"; tlHov.hidden = true;
document.body.append(tlHov);
document.addEventListener("pointermove", (ev) => {
  if (tlDrag?.film) { tlHov.hidden = true; return; }  // a strip dragged says its own moment
  const drag = !!tlDrag?.moved && ev.isPrimary;  // footage.js: the drag goes on wherever the pointer is
  const tl = drag ? tlOf(tlDrag.room) : ev.pointerType !== "touch" && ev.target.closest?.(".cam .tl[data-room], #ptrack");
  const r = tl && tl.getBoundingClientRect(), x = !tl ? 0 : Math.max(r.left, Math.min(r.right, ev.clientX));
  let t = !tl ? 0 : tl.id === "ptrack" ? PV.a + (x - r.left) / (r.width || 1) * (PV.b - PV.a) : tlAt(tl, x);
  if (drag) t = Math.min(t, nowS());
  if (!tl || t > nowS()) { tlHov.hidden = true; return; }
  const host = tl.closest("dialog") || document.body;  // the viewer is in the top layer
  if (tlHov.parentNode !== host) host.append(tlHov);
  const room = tl.id === "ptrack" ? zoomBarRoom() : tl.dataset.room;
  tlHov.innerHTML = hhmmss(t) + (room && hasFootage(room, t) ? ` ${ic("filmstrip")}` : "");
  tlHov.style.left = `${x}px`; tlHov.style.top = `${r.top}px`;
  tlHov.hidden = false;
}, { passive: true });
document.addEventListener("pointerleave", () => { tlHov.hidden = true; });
