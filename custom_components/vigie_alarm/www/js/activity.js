// ---- The activity feed (Vigie tools › Monitoring): Vigie's public events (vigie_alarm_event, docs/automations.md) in
// plain words, newest first, and in its own filter the vision model's calls (llm_calls.js). It loads when the tab
// shows (vigie_alarm/events) and with its button.
// - ACT says each event type: [icon, group, colour, words(event)] (test_setup checks every type has one).
// - A detection and its check are one row; an incident's summaries too (the latest); the same thing again within ACT_JOIN s is counted on one row ("6 times").
// - Open a row for its picture, what the vision model saw, and its events as automations get them (evCard: type, fields,
//   context, a trigger to copy).
const ACT_JOIN = 1800, ACT_CHECK = 120;  // s
const ACTIVITY = { filter: "", rows: [], events: [], calls: { calls: [], prompts: {} }, type: "" };  // type: the one shown in "By type"
const actZones = (v) => (Array.isArray(v) ? v : typeof v === "object" && v ? Object.keys(v) : [v]).filter(Boolean).map((z) => esc(roomName(z))).join(", ");
const actMode = (m) => ({ armed_away: "away", armed_vacation: "vacation", armed_night: "the night", armed_home: "home" })[m] || String(m || "").replace(/_/g, " ");
const actBy = (e) => e.by ? ` <span class="muted">by ${esc(e.by)}</span>` : "";
const pctOf = (v) => v == null ? "" : `${Math.round(v * 100)} %`;
const SEEN = { person: "Person sensor", motion: "Motion sensor" };
const ACT = {
  arming: ["shield-sync-outline", "alarm", "", (e) => `<b>Arming for ${actMode(e.mode)}</b> in ${secs(e.delay || 0)}${actBy(e)}`],
  armed: ["shield-check-outline", "alarm", "info", (e) => `<b>Armed for ${actMode(e.mode)}</b>${actBy(e)}${e.bypassed?.length ? `, without ${esc(e.bypassed.join(", "))}` : ""}`],
  disarmed: ["shield-off-outline", "alarm", "ok", (e) => `<b>Disarmed</b>${actBy(e)}`],
  countdown: ["timer-sand", "alarm", "warn", (e) => `<b>${esc(e.opened || "Someone came in")}</b>: ${secs(e.delay || 0)} to disarm`],
  triggered: ["alarm-light", "alarm", "bad", (e) => `<b>Alarm!</b> ${esc(e.reason || "")}`],
  alarm_over: ["check-circle-outline", "alarm", "ok", (e) => `<b>Alarm over</b>${e.minutes != null ? ` after ${e.minutes} min` : ""}${e.zones?.length ? `, in ${actZones(e.zones)}` : ""}`],
  house_empty: ["home-export-outline", "alarm", "", (e) => `<b>Everyone left</b>${e.arms_in ? `: arming in ${secs(e.arms_in)}` : ""}${e.open?.length ? `, still open: ${esc(e.open.join(", "))}` : ""}`],
  resumed: ["restart", "alarm", "warn", () => "<b>Home Assistant restarted</b> during an alarm: it goes on"],
  lockdown: ["lock", "alarm", "", (e) => e.on ? "<b>House locked down</b>: its buttons and scenes don't answer" : "<b>Lockdown over</b>"],
  detection: ["motion-play-outline", "seen", "", (e) => `<b>${SEEN[e.kind] || "Sensor"} set off</b> in ${actZones(e.zone)}`],
  check_result: ["robot-outline", "seen", "", (e) => `<b>${{ nobody: "Nobody there", person: "Someone is there", human: "Someone is there", pet: "Only a pet" }[e.result] || `Check: ${esc(e.result)}`}</b> in ${actZones(e.zone)}`],
  person_confirmed: ["account-alert", "seen", "bad", (e) => `<b>Someone is in ${actZones(e.zone)}</b>`],
  llm_unavailable: ["robot-outline", "system", "warn", (e) => `<b>The AI didn't answer</b>${e.zone ? ` for ${actZones(e.zone)}` : ""}`],
  round_person: ["account-alert", "seen", "bad", (e) => `<b>Someone seen</b> in ${actZones(e.zones)}`],
  round_changes: ["eye-outline", "seen", "warn", (e) => `<b>Something changed</b> in ${actZones(e.zones)}`],
  summary: ["brain", "alarm", "warn", (e) => `<b>Break-in ${pctOf(e.likelihood)} likely</b>. ${esc(e.text || "")}`],
  sign: ["account-question", "alarm", "", (e) => `<b>Sign of someone</b>${e.zone ? ` in ${actZones(e.zone)}` : ""}: ${esc(String(e.what || "").replace(/_/g, " "))}`],
  sirens: ["bullhorn", "alarm", "bad", (e) => `<b>Sirens ${e.on ? "on" : "off"}</b>`],
  garden_level: ["tree", "alarm", "warn", (e) => e.level ? `<b>Garden watch</b>: level ${e.level}` : "<b>Garden watch over</b>"],
  tamper: ["cctv-off", "system", "bad", (e) => { const what = e.what === "camera" ? `${actZones(e.key)} camera` : e.what === "internet" ? "Internet" : e.what === "contact" ? `Contact ${esc(haName(e.key))}` : `Siren ${esc(e.key || "")}`; return e.lost === false ? `<b>${what} is back</b>` : `<b>${what} lost</b>`; }],
  visit_started: ["door-open", "alarm", "info", (e) => `<b>Visit started</b>${e.source ? ` <span class="muted">from ${esc(e.source)}</span>` : ""}`],
  visit_ended: ["door", "alarm", "info", (e) => `<b>Visit over</b>${e.minutes != null ? ` after ${e.minutes} min` : ""}`],
  hazard: ["fire", "alarm", "bad", (e) => `<b>${esc(e.hazard === "fire" ? "Smoke" : e.hazard === "leak" ? "Water leak" : e.hazard)}</b>: ${esc(e.label || "")}`],
  hazard_seen: ["check-circle-outline", "alarm", "ok", (e) => `<b>Hazard seen</b>${e.by ? ` by ${esc(e.by)}` : ""}: voice and sirens stopped`],
  hazard_shut_off: ["water", "alarm", "", (e) => e.done ? `<b>${esc(haName(e.entity))}</b> shut off` : `<b style="color:var(--bad)">${esc(haName(e.entity))} not shut off</b>`],
  hazard_over: ["check-circle-outline", "alarm", "ok", (e) => `<b>Hazard over</b>${e.minutes != null ? ` after ${e.minutes} min` : ""}`],
  rehearsal: ["play", "system", "info", (e) => e.on === false ? "<b>Rehearsal over</b>" : "<b>Alarm rehearsal</b>"],
  code_refused: ["lock", "alarm", "warn", () => "<b>Wrong code</b> entered"],
};
const ACT_FILTERS = [["", "All"], ["alarm", "Alarm"], ["seen", "Detections"], ["system", "Problems"], ["ai", "AI requests"], ["type", "By type"], ["types", "Event types"]];

function activityRows(events) {  // oldest first in, newest first out: {t, last, n, icon, group, cls, html, note, image, raw}
  const rows = [];
  for (const e of events) {
    const [icon, group, cls, say] = ACT[e.type] || ["help-circle-outline", "system", "", () => `<b>${esc(e.type)}</b>`];
    const prev = rows[rows.length - 1];
    if (e.type === "check_result") {  // the answer to a detection in that zone, a moment before
      const d = [...rows].reverse().find((r) => r.raw[0].type === "detection" && r.raw[0].zone === e.zone && !r.checked && e.t - r.last <= ACT_CHECK);
      if (d) {
        Object.assign(d, { checked: true, html: `${ACT.detection[3](d.raw[0])}: ${esc({ nobody: "nobody there", person: "someone is there", human: "someone is there", pet: "only a pet" }[e.result] || e.result)}`,
          note: e.description || "", image: e.image, raw: [...d.raw, e], cls: ["person", "human"].includes(e.result) ? "bad" : "" });
        joinSame(rows, d);
        continue;
      }
    }
    const row = { t: e.t, last: e.t, n: 1, icon, group, cls, html: say(e), note: e.description || "", image: e.image, raw: [e] };
    if (prev && prev.html === row.html && e.type !== "detection" && row.t - prev.last <= ACT_JOIN) { prev.n++; prev.last = row.t; prev.raw.push(e); continue; }
    const sum = e.type === "summary" && rows.find((r) => r.raw[0].type === "summary" && e.incident && r.raw[0].incident === e.incident);
    if (sum) { Object.assign(sum, { n: sum.n + 1, last: e.t, html: row.html, image: e.image || sum.image, raw: [...sum.raw, e] }); continue; }
    rows.push(row);
  }
  return rows.sort((a, b) => a.last - b.last).reverse();
}
function joinSame(rows, d) {  // a checked detection just like the one before it: counted there
  const i = rows.indexOf(d), p = [...rows.slice(0, i)].reverse().find((r) => r.checked && r.raw[0].zone === d.raw[0].zone);
  if (!p || p.html !== d.html || d.t - p.last > ACT_JOIN) return;
  Object.assign(p, { n: p.n + 1, last: d.last, note: d.note || p.note, image: d.image || p.image, raw: [...p.raw, ...d.raw] });
  rows.splice(i, 1);
}
// ---- the events for whoever automates on them: their type, their own fields, the context every event carries
const EV_CONTEXT = ["state", "arm_mode", "visit", "visit_source", "silent", "sounds_on", "lockdown", "rehearsal", "session_id", "incident"];
const ACT_ABOUT = [  // docs/automations.md, shortened: [subject, {type: when it is fired}]
  ["The alarm", { arming: "The exit delay starts", armed: "The alarm is armed", disarmed: "The alarm is disarmed", countdown: "Someone came in: the entry delay starts", triggered: "The alarm goes off",
    alarm_over: "The alarm has run its time and is armed again", house_empty: "The last resident left", resumed: "Home Assistant restarted during a countdown or an alarm", lockdown: "The house must stop, or may start again, answering its buttons" }],
  ["Detections", { detection: "A watched zone's sensor turns on", check_result: "The AI's answer about a detection", person_confirmed: "Someone really is in a zone", llm_unavailable: "The AI didn't answer" }],
  ["While the alarm goes off", { round_person: "A look at the cameras sees someone", round_changes: "Something moved between two looks", sign: "A sign that someone is still inside", sirens: "The sirens start or stop", summary: "A new summary of the incident" }],
  ["Fire and leaks", { hazard: "A smoke, leak… detector goes off", hazard_seen: "Someone has seen it", hazard_shut_off: "What it shuts off answered, or didn't", hazard_over: "Its recording is over" }],
  ["The rest", { garden_level: "The garden watch changes level", tamper: "A camera, siren, contact or the internet is lost, or back", visit_started: "A visit starts", visit_ended: "A visit ends", rehearsal: "A rehearsal starts or ends", code_refused: "A wrong code" }],
];
const evOwn = (e) => Object.entries(e).filter(([k]) => k !== "t" && k !== "type" && !EV_CONTEXT.includes(k));
const evVal = (v) => typeof v === "string" ? v : JSON.stringify(v);
function evTrigger(e) {  // the automation trigger for events like this one: its type, and its zone when it has one
  const zone = typeof e.zone === "string" ? `, zone: ${e.zone}` : "";
  return `triggers:\n  - trigger: event\n    event_type: vigie_alarm_event\n    event_data: {type: ${e.type}${zone}}`;
}
function evCard(e) {
  const own = evOwn(e), ctx = EV_CONTEXT.filter((k) => e[k] !== null && e[k] !== undefined && e[k] !== false);
  return `<div class="ev-one"><div class="ev-head"><span class="ev-code">${esc(e.type)}</span><span class="muted small">${when(e.t)}</span><button data-copy="${esc(evTrigger(e))}">Copy trigger</button></div>`
    + (own.length ? `<table class="ev-tab">${own.map(([k, v]) => `<tr><td><code>${esc(k)}</code></td><td>${v === null ? `<span class="muted">null</span>` : esc(evVal(v))}</td></tr>`).join("")}</table>` : `<div class="muted small">No field of its own</div>`)
    + `<div class="muted small">On every event: ${ctx.map((k) => `<code>${k}</code> ${esc(evVal(e[k]))}`).join(" · ")}</div>`
    + `<details class="small"><summary class="muted">Trigger and JSON</summary><pre>${esc(evTrigger(e))}</pre><pre>${esc(JSON.stringify(e, null, 2))}</pre></details></div>`;
}
const EV_SHOWN = 4;  // events detailed in an open row (a row can count dozens): the latest of each type first
function evCards(raw) {
  const latest = [...new Map(raw.map((e) => [e.type, e])).values()], more = [...raw].reverse().filter((e) => !latest.includes(e));
  const list = [...latest, ...more].slice(0, Math.max(EV_SHOWN, latest.length));
  return list.map(evCard).join("") + (raw.length > list.length ? `<div class="muted small">and ${raw.length - list.length} more like these</div>` : "");
}
document.addEventListener("click", async (ev) => {
  const b = ev.target.closest?.("[data-copy]");
  if (!b) return;
  ev.preventDefault();
  try { await navigator.clipboard.writeText(b.dataset.copy); }
  catch (_) {  // no clipboard permission (plain http): the old way
    const t = Object.assign(document.createElement("textarea"), { value: b.dataset.copy });
    document.body.append(t); t.select(); document.execCommand("copy"); t.remove();
  }
  toast("Trigger copied: paste it in an automation's YAML");
});

function renderActivity() {
  const f = ACTIVITY.filter, box = $("vevents"), n = {};
  $("act-filters").innerHTML = ACT_FILTERS.map(([k, name]) => `<button data-act="${k}" aria-pressed="${k === f}">${name}</button>`).join("");
  let rows = ACTIVITY.rows;
  if (f === "type") {  // the feed, of one event type; the types seen lately, the most frequent first
    for (const e of ACTIVITY.events) n[e.type] = (n[e.type] || 0) + 1;
    if (ACTIVITY.type && !n[ACTIVITY.type]) n[ACTIVITY.type] = 0;  // picked in "Event types", none lately
    if (ACTIVITY.type) rows = activityRows(ACTIVITY.events.filter((e) => e.type === ACTIVITY.type));
  } else if (f) rows = rows.filter((r) => r.group === f);
  $("act-types").innerHTML = f !== "type" ? "" : [["", "all", ACTIVITY.events.length], ...Object.entries(n).sort((a, b) => b[1] - a[1]).map(([t, k]) => [t, t, k])]
    .map(([t, name, k]) => `<button data-evtype="${t}" aria-pressed="${t === ACTIVITY.type}">${name} <span class="muted">${k}</span></button>`).join("");
  box.innerHTML = f === "ai" ? byDay([...ACTIVITY.calls.calls].reverse(), (c) => c.t, (c) => callRow(c, ACTIVITY.calls.prompts))
    : f === "types" ? catalogueHtml() : byDay(rows, (r) => r.last, activityRow);
}
function activityRow(r) {
  const codes = [...new Set(r.raw.map((e) => e.type))].map((t) => `<span class="ev-code">${esc(t)}</span>`).join(" ");
  return `<details class="call act" data-imgs="${esc(JSON.stringify(r.image ? [r.image] : []))}"><summary class="with-code"><span class="act-t">${hm(r.last)}</span><span class="act-ic ${r.cls}">${ic(r.icon)}</span>`
    + `<span>${r.html}${r.n > 1 ? ` <span class="pill sm">${r.n} ${r.raw[0].type === "summary" ? "updates" : "times"} since ${hm(r.t)}</span>` : ""}</span><span>${codes}</span></summary>`
    + `${r.note ? `<div class="act-note">${esc(r.note)}</div>` : ""}<div class="imgs"></div><div>${evCards(r.raw)}</div></details>`;
}
function byDay(items, t, row) {
  let day = 0;
  return items.map((x) => {
    const d = dayStart(t(x)), head = d === day ? "" : `<div class="act-day muted small">${d === dayStart(Date.now() / 1000) ? "Today" : esc(dayShort(t(x)))}</div>`;
    day = d;
    return head + row(x);
  }).join("") || `<span class="muted small">Nothing yet</span>`;
}
function catalogueHtml() {  // every type Vigie can fire: when, how many lately, the last one's fields, its trigger
  const by = {};
  for (const e of ACTIVITY.events) (by[e.type] = by[e.type] || []).push(e);
  return `<div class="muted small">Every event Vigie fires for your automations, with the last one as an example. <a class="zlink" href="https://www.thomas-robert.fr/ha/vigie/automations/" target="_blank" rel="noopener">All their fields, and recipes</a></div>`
    + ACT_ABOUT.map(([subject, types]) => `<div class="act-day muted small">${subject}</div>` + Object.entries(types).map(([t, about]) => {
      const evs = by[t] || [], last = evs[evs.length - 1];
      return `<details class="call cat${last ? "" : " never"}"><summary><span class="act-ic ${ACT[t][2]}">${ic(ACT[t][0])}</span><span><span class="ev-code">${t}</span></span><span>${esc(about)}</span>`
        + `<span class="muted small">${last ? `${evs.length} lately, last ${ago(last.t)}` : "none lately"}</span></summary>${last ? `<div><button class="small" data-evtype="${t}">Show the last ${evs.length > 1 ? evs.length : "one"}</button></div>${evCard(last)}` : `<div class="ev-one"><div class="ev-head"><span class="ev-code">${t}</span><button data-copy="${esc(evTrigger({ type: t }))}">Copy trigger</button></div><pre>${esc(evTrigger({ type: t }))}</pre></div>`}</details>`;
    }).join("")).join("");
}
// Called by showTab, which first runs at boot before this file's let/const exist: nothing but $ and ws before the await.
async function loadEvents() {
  const box = $("vevents");
  if (box.dataset.loading) return;
  box.dataset.loading = "1";
  try {
    const [res, calls] = await Promise.all([ws({ type: "vigie_alarm/events", limit: 200 }), ws({ type: "vigie_alarm/llm_calls", limit: 60 })]);
    Object.assign(ACTIVITY, { events: res.events || [], rows: activityRows(res.events || []), calls });
    renderActivity();
  } catch (e) { box.innerHTML = `<span class="err">${esc(errText(e))}</span>`; }
  finally { delete box.dataset.loading; }
}
$("act-load").onclick = loadEvents;
$("c-activity").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-act]"), t = ev.target.closest("[data-evtype]");
  if (b) ACTIVITY.filter = b.dataset.act;
  else if (t) { ACTIVITY.filter = "type"; ACTIVITY.type = t.dataset.evtype; }  // also from "Event types"
  else return;
  renderActivity();
});
