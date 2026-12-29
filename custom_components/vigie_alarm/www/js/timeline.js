// ---- What the timelines draw: a zone's, on its card (timelineHtml) and on the bar in a camera's viewer, and every zone's together, on the
// page's bar (period_bar.js drawBar). One markup for the three: the sessions as bands, what was recorded, the events as marks.
// What a click, a drag, a wheel or two fingers do on them, the same on the three: tracks.js.
const tlHours = () => S?.config?.timeline_hours || 3;  // the live period's length: the configuration's panel.timeline_hours
try { localStorage.removeItem("vigie_tl_hours"); } catch (_) {}  // the former hours picker's choice
function niceAxis(t0, t1, pct, edges = true, end = "") {  // end: written at the right edge instead of its time ("now")
  // Ticks at round local times, about 6 labels; the start and the end are labelled at the edges (with the day
  // when the range crosses midnight); midnight is labelled with its day.
  const span = t1 - t0, step = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 345600, 604800].find((x) => span / x <= 6) || 604800;
  const off = -new Date(t0 * 1000).getTimezoneOffset() * 60, fmt = (t) => step < 60 ? hhmmss(t) : hm(t);
  const crosses = dayStart(t0) !== dayStart(t1), lo = edges ? (crosses ? 22 : 15) : 3, hi = edges ? 85 : 97;
  let out = edges ? `<span class="edge-l" style="left:0;top:4px">${crosses ? shortDay(t0) + " " : ""}${fmt(t0)}</span><span class="last" style="left:100%;top:4px">${end || fmt(t1)}</span>` : "";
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
const tlPct = (t0, t1) => (t) => Math.max(0, Math.min(100, (t - t0) / (t1 - t0) * 100));  // a moment's place on a timeline, in %
function sessionBands(t0, t1, pct, { id = null, icon = 5, name = 20 } = {}) {  // each segment a tinted band under a coloured top line, its icon
  // and name where it is wide enough (`icon`, `name`: from what width, in %). id (a prefix for the tooltips' ids; null: only drawn):
  // a click on its name opens the session or the span, or anywhere on a band too narrow for one (tracks.js).
  return sessionsIn(t0, t1).flatMap((x) => sessionSegments(x).filter((g) => g.t1 >= t0 && g.t0 <= t1).map((g) => {
    const L = segLook(x, g), a = pct(g.t0), w = Math.max(0, pct(g.t1) - a), thin = w <= icon;
    const open = id == null ? "" : ` data-psess="${esc(x.id)}"${g.span ? ` data-pspan="${g.span.t0}"` : ""} data-tipid="sb-${id}-${esc(x.id)}-${Math.round(g.t0)}" data-tip-html="${esc(segTip(x, g))}"`;
    return `<span class="sb${g.span ? " sp" : ""}${thin && open ? " pick" : ""}" style="--a:${a.toFixed(2)};left:${a.toFixed(2)}%;width:${w.toFixed(2)}%;--c:${L.c}"${thin ? open : ""}>`
      + (thin ? "" : `<span class="nm"${open}>${L.icon}${w > name ? ` ${esc(L.name)}` : ""}</span>`) + `</span>`;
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
// recorder for the timelines' window and what the bar shows, every 30 s at most (and at once when the window moves). One key point per
// pulse, at the moment it turns on, counted in the activity curve (below); the off is ignored (like the person detection, it is sometimes
// missed, which would draw a long event).
const MOTION = { t0: 0, t1: 0, at: 0, busy: false, by: {} };  // by: entity -> [the moments it turned on]
function ensureMotion() {
  const ents = [...(S?.cameras || []), ...(S?.zones || [])].flatMap((c) => (c.sensors || []).map((s) => s.entity));
  if (!ents.length || MOTION.busy || TG.busy || pFitting) return;  // the period being moved: once it is there
  const R = tlRange(), t0 = PV.b ? Math.min(R[0], PV.a) : R[0], t1 = Math.min(nowS(), Math.max(R[1], PV.b)), live = t1 >= nowS() - 5;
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

const tlRank = (e) => e.mode === "contact" ? 0.5 : e.mode === "area" ? (evSt(e) === "tamper" ? 4.5 : 0.4)  // doors above the snapshots, tampering high
  : STATUS_RANK[e.status] ?? 0;
const evMinor = (st) => st === "trace" || st === "false_positive" || st === "area";
function eventMarks(list, t0, t1, pct, { sel, id, tip = ({ e }) => tlTip(e), out = null, tab = true }) {  // list: [{room, e}]; the most severe drawn on top where they overlap
  // sel(room, e): the one shown; out(t): outside the period (dimmed); tab: reached with the keyboard
  const end = t1 >= nowS() ? t1 + 60 : t1;  // nowS() is late by up to 30 s, a poll by 3 s: the newest ones at the right edge
  return list.filter(({ e }) => e.t >= t0 - 1 && e.t <= end).sort((p, q) => tlRank(p.e) - tlRank(q.e)).map(({ room, e }) => {
    const st = evSt(e);
    return `<button class="m${evMinor(st) ? " minor" : ""}${e.pending ? " pending" : ""}${sel(room, e) ? " sel" : ""}${out?.(e.t) ? " out" : ""}" style="left:${pct(e.t).toFixed(2)}%;--c:var(--st-${st})"`
      + ` data-tl="${room}" data-t="${e.t}" data-tipid="${id}-${room}-${e.t}" data-tip-html="${esc(tip({ room, e }))}"${tab ? "" : ' tabindex="-1"'}></button>`;
  }).join("");
}
function midnights(t0, t1, pct) {
  let out = "";
  for (let m = dayStart(t0) + 86400; m < t1; m = dayStart(m + 90000)) out += `<span class="mid" style="left:${pct(m).toFixed(2)}%"></span>`;
  return out;
}
function aheadHtml(pct) {  // what hasn't happened yet hatched, from now
  const x = pct(nowS()).toFixed(2);
  return +x < 100 ? `<span class="future" style="left:${x}%"></span><span class="nowl" style="left:${x}%"></span>` : "";
}
const cursorLine = (t, t0, t1, pct) => t != null && t >= t0 && t <= t1 ? `<span class="capcur" style="left:${pct(t).toFixed(2)}%"></span>` : "";
function zoneTrack(c, t0, t1, width, { sel = 0, cursor = null, id, over = "", bands = {}, out, tab }) {  // a zone's timeline, on its card and in its viewer, `width` px wide
  // sel: the event shown; cursor: the moment shown; id: a prefix for the tooltips' ids; over: drawn under the events (the bar's window)
  const pct = tlPct(t0, t1);
  return sessionBands(t0, t1, pct, { id, ...bands }) + midnights(t0, t1, pct) + cursorLine(cursor, t0, t1, pct) + zoneRecord(c, t0, t1, pct, width, id) + aheadHtml(pct) + over
    + eventMarks((c.history || []).map((e) => ({ room: c.room, e })), t0, t1, pct, { sel: (_, e) => e.t === sel, id, out, tab });
}
function houseTrack(t0, t1, width, { cursor = null, over = "", bands = {}, out }) {  // every zone's together, on the page's bar `width` px wide
  const pct = tlPct(t0, t1), list = allZones().flatMap((c) => (c.history || []).map((e) => ({ room: c.room, e })));
  const near = 5 / width * (t1 - t0);  // events closer than that can't be told apart: the tooltip of the one on top names the others
  const tip = ({ room, e }) => {
    const others = list.filter((x) => x.e !== e && Math.abs(x.e.t - e.t) <= near).sort((p, q) => tlRank(q.e) - tlRank(p.e));
    return `<div>${roomIcon(room, "camera-outline")} ${esc(roomName(room))}</div>${tlTip(e)}`
      + (others.length ? `<div class="muted">${$t("At about the same time:")}</div>` + others.slice(0, 4).map((x) => `<div>${esc(roomName(x.room))} · ${esc(camStatusMeta(x.e).label)} · ${hm(x.e.t)}</div>`).join("")
        + (others.length > 4 ? `<div class="muted">${$t`and ${others.length - 4} more`}</div>` : "") : "");
  };
  return sessionBands(t0, t1, pct, { id: "b", ...bands }) + midnights(t0, t1, pct) + cursorLine(cursor, t0, t1, pct) + houseActivity(t0, t1, width) + aheadHtml(pct) + over
    + eventMarks(list, t0, t1, pct, { sel: (room, e) => view[room]?.t === e.t, id: "b", tip, out, tab: false });
}
// The presence sensors' activity, on a zone's timeline and on the page's bar (every zone's): too many pulses to draw each (hundreds in 3 h), so
// how many there were in each of its bars of time, as a curve through their counts. Its height is a bar's own count; its opacity, the count
// smoothed over the bar's neighbours (a busy stretch darkens as a whole). The zones share one scale: the same height means as much on each.
const ACT_STEPS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600], ACT_PX = 4;  // s a bar covers; its least width
const ACT_FULL = 4;  // the full height is the busiest bar shown, and never fewer pulses than this: a lone one stays low when nothing else moved
const ACT_LIGHT = 10, ACT_DARK = 85, ACT_NEAR = [3, 2, 1];  // the opacity (%) of the lightest (a lone pulse stays visible) and of the darkest; how much a bar, the next ones and the ones after count in its opacity
const allZones = () => [...S.cameras, ...(S.zones || [])];
function activityBins(zones, t0, t1, width) {  // [{t, n, by: {room: {person, motion}}, pts: [{t, s: the sensor}]}], in time order, the seconds each covers, and the range
  const step = ACT_STEPS.find((x) => x / (t1 - t0) * width >= ACT_PX) || ACT_STEPS.at(-1), bins = new Map();  // at round times: they stay the same while the period slides
  for (const c of zones) for (const s of c.sensors || []) for (const t of motionPoints(s.entity, t0, t1)) {
    const k = Math.floor(t / step) * step, b = bins.get(k) || bins.set(k, { t: k, n: 0, by: {}, pts: [] }).get(k), z = (b.by[c.room] ||= { person: 0, motion: 0 });
    b.n++; z[s.kind === "person" ? "person" : "motion"]++; b.pts.push({ t, s });
  }
  return { step, t0, t1, bins: [...bins.values()].sort((p, q) => p.t - q.t) };
}
const binsMax = ({ bins }) => Math.max(ACT_FULL, ...bins.map((b) => b.n));
function actPoints({ step, bins }, max) {  // the curve's points, at the middle of each bar: [{t, h: its height, o: its opacity}], in %; an empty bar beside a bar is one, at 0
  const n = new Map(bins.map((b) => [b.t, b.n])), at = (t) => n.get(t) || 0;
  return [...new Set(bins.flatMap((b) => [b.t - step, b.t, b.t + step]))].sort((p, q) => p - q).map((t) => {
    const near = ACT_NEAR.reduce((sum, w, i) => sum + w * (i ? at(t - i * step) + at(t + i * step) : at(t)), 0);
    return { t: t + step / 2, h: at(t) ? 20 + 80 * Math.sqrt(at(t) / max) : 0,
      o: ACT_LIGHT + (ACT_DARK - ACT_LIGHT) * Math.min(1, near / (2 * ACT_NEAR[0] * max)) };  // the darkest: a peak whose neighbours are half as busy
  });
}
function activityHtml(A, max, id, tip, pick = () => "") {  // id: its gradient's; tip(b): a bar's tooltip, after its hours; pick(b): what a click on it opens
  if (!A.bins.length) return "";
  const { step, bins, t0, t1 } = A, fmt = step < 60 ? hhmmss : hm, pct = tlPct(t0, t1);
  const P = actPoints(A, max).map((p) => ({ x: (p.t - t0) / (t1 - t0) * 100, y: 100 - p.h, o: p.o })), f = (v) => +v.toFixed(3);  // past the edges too: cut there
  const line = P.slice(1).map((p, i) => { const q = P[i], m = f((q.x + p.x) / 2); return q.y === 100 && p.y === 100 ? `H${f(p.x)}` : `C${m} ${f(q.y)} ${m} ${f(p.y)} ${f(p.x)} ${f(p.y)}`; }).join("");  // flat at each point: never over a count
  return `<span class="acts"><svg viewBox="0 0 100 100" preserveAspectRatio="none"><linearGradient id="act-${id}" gradientUnits="userSpaceOnUse" x1="0" x2="100" y1="0" y2="0">`
    + P.map((p) => `<stop offset="${f(p.x / 100)}" stop-opacity="${f(p.o / 100)}"/>`).join("") + `</linearGradient><path fill="url(#act-${id})" d="M${f(P[0].x)} 100${line}Z"/></svg>`
    + bins.map((b) => `<i style="left:${pct(b.t).toFixed(2)}%;width:${(pct(b.t + step) - pct(b.t)).toFixed(2)}%"${pick(b)}`
      + ` data-tipid="act-${b.t}" data-tip="${esc([`${$t("Activity")} · ${fmt(b.t)} → ${fmt(b.t + step)}`, ...tip(b)].join("\n"))}"></i>`).join("") + `</span>`;
}
function houseActivity(t0, t1, width) {  // which zones moved
  const A = activityBins(allZones(), t0, t1, width);
  return activityHtml(A, binsMax(A), "b", (b) => Object.entries(b.by).sort(([, p], [, q]) => q.person + q.motion - p.person - p.motion).slice(0, 6)
    .map(([room, z]) => `${roomName(room)}: ${[z.person && `${$t("person")} × ${z.person}`, z.motion && `${$t("motion")} × ${z.motion}`].filter(Boolean).join(", ")}`));
}
const ZMAX = { key: "", max: ACT_FULL };  // the busiest bar of any zone, for the last range asked: every card asks for the same
function zonesMax(t0, t1, width) {
  const key = [t0, t1, width, MOTION.at].join("|");
  if (ZMAX.key !== key) Object.assign(ZMAX, { key, max: Math.max(...allZones().map((c) => binsMax(activityBins([c], t0, t1, width)))) });
  return ZMAX.max;
}
function zoneActivity(c, t0, t1, width, id) {  // which of its sensors; a click goes to the bar's first pulse
  if (!c.sensors?.length) return "";
  return activityHtml(activityBins([c], t0, t1, width), zonesMax(t0, t1, width), `z-${id}`, (b) => {
    const n = new Map();
    for (const { s } of b.pts) n.set(s, (n.get(s) || 0) + 1);
    return [...n].map(([s, k]) => `${s.kind === "person" ? $t("Person") : $t("Motion")} · ${s.name || s.entity}${s.check ? $t(" (starts a check)") : ""} × ${k}`);
  }, (b) => ` data-mk="${c.room}" data-t="${Math.round(Math.min(...b.pts.map((p) => p.t)))}"`);
}

function timelineHtml(c, hist, selT) {  // a card's (hist: newest first; selT: the event shown): the period, or while it plays a strip around the clock (film_bar.js)
  const film = filmRoom(c.room), [t0, t1] = film ? [filmCut(), filmCut() + 3 * filmWide()] : tlRange();
  const track = zoneTrack(c, t0, t1, film ? 3 * cardW() : cardW(), { sel: selT, cursor: film ? null : cardCursor(c), id: c.room });
  const skips = canSkip(c.room) ? filmSkips(c.room) : eventSkips(c.room, hist, selT || view[c.room]?.cap?.at || 0);
  return `<div class="tlb${film ? " film" : ""}">${skips}<div class="tl" data-of="${c.room}"${c.capture || recorded(c) ? ` data-room="${c.room}"` : ""}>${film ? filmHtml(track, t0, c.room) : track}</div>`  // data-room: its past can be shown
    + `<div class="tlaxis">${film ? filmAxis(t0, t1, tlPct(t0, t1)) : niceAxis(t0, t1, tlPct(t0, t1), true, PERIOD.live ? $t("now") : "")}</div></div>`;
}

// ⏮ ⏭, over the ends of a timeline (its card's; the viewer's: panel.html): the event before or after the moment shown (0: live;
// past the newest event, live again); left out when there is none. While the camera plays, its skips take their place (film_bar.js).
function eventSkips(room, hist, at) {
  const btn = (d, icon, text, on) => !on ? "" : `<button class="tlbtn ${d > 0 ? "l" : "r"} ev" data-evnav="${room}" data-dir="${d}" data-tipid="ev${d}-${esc(room)}" data-tip="${text}" aria-label="${text}">${ic(icon)}</button>`;
  return btn(1, "skip-previous", $t("Previous event"), hist.some((e) => !at || e.t < at)) + btn(-1, "skip-next", $t("Next event"), !!at);
}

// What was recorded of a zone, the same on its card's timeline and on the viewer's bar (tid: a prefix for the tooltips' ids
// there): hatching where nothing records, missing footage (recGaps), its sensors' activity, its camera's health.
const zoneRecord = (c, t0, t1, pct, width, tid = "") => (recGaps(c, t0, t1, pct) + clipMarks(c, t0, t1, pct) + zoneActivity(c, t0, t1, width, tid) + tlHealth(c, t0, t1, pct)).replace(/data-tipid="/g, `data-tipid="${tid}-`);
function clipMarks(c, t0, t1, pct) {  // its own clips that are no event (recordings.events: false): a line along the bottom, where ▶ plays them.
  // A narrow one takes the click (its start: too thin to aim at); in a wide one, the moment clicked.
  if (c.frigate) return "";  // Frigate's footage plays
  return (c.footage || []).filter((e) => e.clip[0] < t1 && e.clip[1] > t0).map(({ clip: [a, b] }) => {
    const x = pct(Math.max(a, t0)), y = pct(Math.min(b, t1));
    return `<span class="ownclip${y - x < 1.5 ? " pick" : ""}" style="left:${x.toFixed(2)}%;width:${(y - x).toFixed(2)}%" data-mk="${c.room}" data-t="${a}"`
      + ` data-tipid="oc-${c.room}-${a}" data-tip="${esc(`${$t("Camera's own recording")} · ${hhmmss(a)} · ${dur(b - a)}`)}"></span>`;
  }).join("");
}
function cardCursor(c) {  // the moment a card's line is at: the image it shows (its window loaded), else none yet
  const v = view[c.room] || {}, W = !v.t && v.cap ? capWin(c.room, v.cap.at) : null;
  if (!v.t && v.cap && showsStill(c, W ? W.L : null, v.cap.at)) return v.cap.at;  // Frigate's frame: the moment clicked, not the nearest capture image
  return W && W.L.length ? W.L[capNearest(W.L, v.cap.at)].t : null;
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
