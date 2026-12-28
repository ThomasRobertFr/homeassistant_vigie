// ---- The journal: one bubble per arm session and one for the system events; the selected one's events below.
let journalTab = "sessions";  // "sessions" | "system"
let selectedSession = null;   // session id currently expanded, or null
let selectedSpan = null;      // in it, the incident span shown alone (its t0), or null: the whole session
let allSessions = false;       // the journal shows the newest JOURNAL_SHOWN cards (sessions and spans), or all of them
const JOURNAL_SHOWN = 6;
let sessionFilter = "all";    // "all" | "alerts" | "pets" | "fp"
let showActions = false;      // show detail action logs in timeline
let detailSeq = 0;

function hazardSummaryHtml(s) {
  return `${(s.labels || []).map((l) => `<span class="pill sm bad">${hazardIcon(s.hazards)} ${esc(l)}</span>`).join("")}`
    + `<span class="pill sm ${s.seen ? "ok" : "warn"}">${s.seen ? $t("seen") : $t("not seen")}</span>`
    + (s.failed || []).map((e) => `<span class="pill sm bad">${ic("alert-outline")} ${$t`${esc(haName(e))} not shut off`}</span>`).join("");
}
function sessionSummaryHtml(s) {
  if (s.kind === "hazard") return hazardSummaryHtml(s);
  const c = s.counts || {}, pills = [];
  const add = (n, icon, words, cls = "") => { if (n > 0) pills.push(`<span class="pill sm ${cls}">${n} ${ic(icon)} ${words}</span>`); };
  add(c.human, "account-alert", $n(c.human, "human", "humans"), "bad");
  add(c.likely_human, "account-question", $n(c.likely_human, "likely human", "likely humans"), "warn");
  add(c.possible_human, "help-circle-outline", $n(c.possible_human, "possible human", "possible humans"), "warn");
  add(c.pet, "cat", $n(c.pet, "pet", "pets"), "info");
  add(c.false_positive, "check-circle-outline", $t("nobody"), "ok");
  add(c.trace, "camera-outline", $n(c.trace, "trace", "traces"));
  add(c.contact, "door-open", $n(c.contact, "door/window", "doors/windows"));
  add(c.garden, "tree", $t("garden"), "warn");
  add(c.tamper, "cctv-off", $n(c.tamper, "tamper", "tampers"), "bad");
  add(c.alarm, "bell-ring-outline", $n(c.alarm, "alert", "alerts"), "warn");
  return pills.length ? pills.join("") : `<span class="muted small">${$t("Quiet")}</span>`;
}

const sessionVisits = (s) => (s?.incidents || []).filter((i) => i.kind === "visit");
const sessionLevel = (s) => s.triggered ? 3 : s.peak_level || 0;
const visitorPill = (s) => {
  const n = sessionVisits(s).length;
  return n ? `<span class="pill sm visit">${ic("account")} ${n > 1 ? $n(n, "# visit", "# visits") : $t("visit")}</span>` : "";
};

function sessionHeadBadge(s) {
  if (s.ended == null) return `<span class="pill sm info">${$t("Active")}</span>`;
  const lvl = sessionLevel(s);
  if (lvl >= 3) return `<span class="pill sm bad">${$t("ALARM")}</span>`;
  if (lvl === 2) return `<span class="pill sm warn">${$t("Garden")}</span>`;
  if (lvl === 1) return `<span class="pill sm warn">${$t("Countdown")}</span>`;
  if (s.end_reason === "cancelled") return `<span class="pill sm">${$t("Cancelled")}</span>`;
  return "";
}

function eventMatchesFilter(ev, filter) {
  if (ev.kind === "action" && ev.detail && !showActions) return false;
  if (filter === "alerts") {
    const isCamAlert = ev.kind === "camera" && ["human", "likely_human", "possible_human"].includes(ev.status);
    const isSecAlert = ev.kind === "hazard" || ev.kind === "contact" || ev.kind === "tamper" || ev.kind === "garden" || ev.kind === "summary"
      || (ev.kind === "alarm" && ["pending", "triggered"].includes(ev.milestone));
    if (!isCamAlert && !isSecAlert) return false;
  } else if (filter === "pets") {
    if (!(ev.kind === "camera" && ev.status === "pet")) return false;
  } else if (filter === "fp") {
    if (!(ev.kind === "camera" && ev.status === "false_positive")) return false;
  }
  return true;
}

const byText = (ev) => ev.by ? ` · ${$t`by ${esc(ev.by)}`}` : "";
function alarmMilestoneText(ev) {
  const m = ev.milestone;
  if (m === "visit_started") return `${ic("account")} <b style="color:var(--span-visit)">${$t("Visit started")}</b>${ev.by ? ` · ${esc(ev.by)}` : ""} ${$t("(recorded, never a countdown)")}`;
  if (m === "visit_ended") return `${ic("account")} <b style="color:var(--span-visit)">${$t("Visit over")}</b>${ev.by ? ` · ${esc(ev.by)}` : ""}`;
  if (m === "arming") return `${ic("shield-sync-outline")} ${$t("Arming")} (${esc(SESSION_MODES[ev.mode] || ev.mode || "?")})${byText(ev)}`;
  if (m === "armed" || m === "rearmed") return `${ic("lock")} ${m === "rearmed" ? $t("Back to armed") : $t("Armed")} (${esc(SESSION_MODES[ev.mode] || ev.mode || "?")})${ev.bypassed?.length ? ` · ${$t`bypassed: ${esc(ev.bypassed.join(", "))}`}` : ""}`;
  if (m === "resumed") return `${ic("restart")} ${$t("Resumed on startup")} (${esc(stateWord(ev.state))}${ev.mode ? ` · ${esc(SESSION_MODES[ev.mode] || ev.mode)}` : ""})`;
  if (m === "pending") return `${ic("timer-sand")} <b>${$t("Countdown started")}</b>${ev.delay ? ` (${Math.round(ev.delay)} s)` : ""}${ev.sensors?.length ? `: ${esc(ev.sensors.join(", "))}` : ""}`;
  if (m === "triggered") return `${ic("alarm-light")} <b style="color:var(--bad)">${$t("Alarm triggered")}</b>${ev.reason ? `: ${esc(ev.reason)}` : ""}`;
  if (m === "disarmed") return `${ic("lock-open-variant")} ${ev.end_reason === "cancelled" ? $t("Arming cancelled (disarmed)") : ev.end_reason === "over" ? $t("Alarm over, back to disarmed") : $t("Disarmed")}${byText(ev)}`;
  if (m === "closed_on_startup") return `${ic("lock-open-variant")} ${$t("Session closed on startup (alarm already disarmed)")}`;
  return `${ic("shield-check-outline")} ${esc(m || ev.state || "alarm")}`;
}

function hazardEventHtml(ev) {
  const m = ev.milestone, icon = hazardIcon([ev.hazard]), what = `${esc(ev.name || ev.hazard)}${ev.label ? `: ${esc(ev.label)}` : ""}`;
  if (m === "detected") return `${icon} <b style="color:var(--bad)">${what}</b>`;
  if (m === "on_again") return `${icon} ${$t`${what}: on again`}`;
  if (m === "cleared") return `${icon} ${$t`${what}: clear`}`;
  if (m === "seen") return `${ic("check-circle-outline")} ${ev.by ? $t`${what}: seen by ${esc(ev.by)}, voice and sirens stopped` : $t`${what}: seen, voice and sirens stopped`}`;
  if (m === "shut_off") return `${ic("check-circle-outline")} ${$t`${esc(haName(ev.shut))} is ${esc($t(ev.to))}`} (${$n(ev.tries, "# try", "# tries")})`;
  if (m === "shut_off_failed") return `${ic("alert-outline")} <b style="color:var(--bad)">${$t`${esc(haName(ev.shut))} didn't go ${esc($t(ev.to))}`}</b> (${$n(ev.tries, "# try", "# tries")})`;
  return `${icon} ${what}: ${esc(m || "")}`;
}
function nonCamEventHtml(ev) {
  if (ev.kind === "hazard") return hazardEventHtml(ev);
  if (ev.kind === "alarm") return alarmMilestoneText(ev);
  if (ev.kind === "contact") {
    return `${ic("door-open")} ${$t`<b>${esc(ev.label || ev.entity)}</b> opened`}`
      + `${ev.bypassed ? ` <span class="pill sm warn">bypassed</span>` : ""}`
      + `${ev.alarm ? ` <span class="muted small">(${esc(stateWord(ev.alarm))})</span>` : ""}`;
  }
  if (ev.kind === "garden") {
    const m = ev.milestone;
    if (m === "started") return `${ic("tree")} <b>${$t("Garden watch started")}</b> ${$t("(level 1)")}`;
    if (m === "level2") return `${ic("tree")} <b>${$t("Garden watch escalated")}</b> ${$t("(level 2)")}`;
    if (m === "level3") return `${ic("tree")} <b style="color:var(--bad)">${$t("Garden watch triggered alarm")}</b>`;
    if (m === "ended") return `${ic("tree")} ${$t("Garden watch ended (nobody seen)")}`;
    return `${ic("tree")} ${$t`Garden: ${esc(m || "")}`}`;
  }
  if (ev.kind === "tamper") {
    const e = ev.event;
    if (e === "camera_lost") return `${ic("cctv-off")} <b style="color:var(--bad)">${$t`Camera ${esc(roomName(ev.room))} unreachable`}</b>`;
    if (e === "camera_back") return `${ic("cctv")} ${$t`Camera ${esc(roomName(ev.room))} back online`}`;
    if (e === "siren_lost") return `${ic("bell-off-outline")} <b style="color:var(--bad)">${$t`Siren ${esc(ev.siren)} unreachable`}</b>`;
    if (e === "siren_back") return `${ic("bell-ring-outline")} ${$t`Siren ${esc(ev.siren)} back online`}`;
    if (e === "sirens_unreachable_at_arming") return `${ic("bell-off-outline")} <b style="color:var(--warn)">${$t("Sirens unreachable at arming:")}</b> ${esc((ev.sirens || []).join(", "))}`;
    if (e === "contacts_lost" || e === "contacts_unreachable_at_arming") return `${ic("alert-outline")} <b style="color:var(--bad)">${e === "contacts_lost" ? $t("Contacts unreachable:") : $t("Contacts unreachable at arming:")}</b> ${esc((ev.contacts || []).join(", "))}`;
    if (e === "contacts_back") return `${ic("door-open")} ${$t("Contacts reachable again:")} ${esc((ev.contacts || []).join(", "))}`;
    if (e === "contact_case_open") return `${ic("alert-outline")} <b style="color:var(--bad)">${$t("Contact's case opened:")}</b> ${esc((ev.contacts || []).join(", "))}`;
    if (e === "contact_case_back") return `${ic("door")} ${$t("Contact's case closed:")} ${esc((ev.contacts || []).join(", "))}`;
    if (e === "internet_lost") return `${ic("web-off")} <b style="color:var(--bad)">${$t("Internet connection lost")}</b>`;
    if (e === "internet_back") return `${ic("web")} ${$t("Internet connection restored")}`;
    if (e === "light_on") return `${ic("lightbulb-on-outline")} ${$t`Light switched on during alarm: ${esc(ev.entity)}`}`;
    if (e === "cameras_unreachable_at_arming") return `${ic("cctv-off")} ${esc(ev.msg || $t("Cameras unreachable at arming"))}`;
    return `${ic("alert-outline")} ${$t`Tampering: ${esc(e || "")}`}`;
  }
  if (ev.kind === "summary") {
    const lk = ev.likelihood || 0, col = lk >= 0.7 ? "var(--bad)" : lk >= 0.4 ? "var(--warn)" : "var(--muted)";
    return `${ic("brain")} <b style="color:${col}">${$t`Summary · burglary ${Math.round(lk * 100)}%`}</b> ${esc(ev.text || "")}`
      + ` <span class="muted small">(${esc(ev.model || "")}, ${$n((ev.images || []).length, "# picture", "# pictures")})</span>`;
  }
  return esc(ev.msg || JSON.stringify(ev));
}

// ---- Session band (journal): the session's events on one time axis, a lane per camera plus the alarm lane
function sbColor(ev) {
  if (ev.kind === "camera") return `var(--st-${ev.pending ? "pending" : ev.status || "trace"})`;
  if (ev.kind === "alarm" && ["visit_started", "visit_ended"].includes(ev.milestone)) return "var(--span-visit)";
  if (ev.kind === "alarm") return ev.milestone === "triggered" ? "var(--bad)" : ev.milestone === "pending" ? "var(--warn)" : "var(--muted)";
  if (ev.kind === "contact") return "var(--accent)";
  if (ev.kind === "garden") return "#2a9d8f";
  if (ev.kind === "summary") return "var(--accent)";
  return "var(--bad)";  // tamper
}
function sbMinor(ev) {
  return ev.kind === "camera" ? ev.status === "trace" || ev.status === "false_positive"
    : ev.kind === "alarm" && !["pending", "triggered"].includes(ev.milestone);
}
function sessionBandHtml(s, events) {
  const evs = events.filter((e) => e.kind !== "action" && eventMatchesFilter(e, sessionFilter));
  if (!evs.length) return "";
  const t0 = Math.min(s.started, evs[0].t), t1 = Math.max(s.ended ?? Date.now() / 1000, evs[evs.length - 1].t, t0 + 1);
  const pct = (t) => ((t - t0) / (t1 - t0) * 100);
  const lanes = new Map();  // lane -> events
  for (const e of evs) {
    const lane = e.kind === "camera" ? e.room : "";
    (lanes.get(lane) || lanes.set(lane, []).get(lane)).push(e);
  }
  const order = [...lanes.keys()].sort((a, b) => (a === "" ? -1 : b === "" ? 1 : camRank(a) - camRank(b)));
  const rows = order.map((lane) => {
    const marks = lanes.get(lane).slice().sort((a, b) => (STATUS_RANK[a.status] ?? 3) - (STATUS_RANK[b.status] ?? 3)).map((e, i) => {
      const tip = e.kind === "camera" ? tlTip(e)
        : `<div>${nonCamEventHtml(e)}</div><div>${esc(when(e.t))}</div>`;
      return `<button class="m ${sbMinor(e) ? "minor " : ""}${e.pending ? "pending" : ""}" style="left:${pct(e.t).toFixed(2)}%;--c:${sbColor(e)}"`
        + ` data-sl="${e.t}" data-ss="${esc(s.id)}" data-tipid="sb-${lane}-${e.t}-${i}" data-tip-html="${esc(tip)}"></button>`;
    }).join("");
    return `<div class="sb-row"><span class="sb-lab">${lane ? esc(roomName(lane)) : $t("Alarm")}</span><div class="tl">${lane ? "" : spanStrip(t0, t1, pct)}${marks}</div></div>`;  // the spans once, on the alarm lane
  }).join("");
  return `<div class="sband">${rows}<div class="sb-row"><span class="sb-lab"></span><div class="tlaxis">${niceAxis(t0, t1, pct)}</div></div></div>`;
}

async function jumpToEvent(sid, t) {
  // Scroll to an event's entry in the session pop-up (showing everything if the filter hides it).
  const find = () => document.querySelector(`#tl-body .tl-item[data-t="${t}"]`);
  const show = (row) => {
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    row.classList.remove("new"); void row.offsetWidth; row.classList.add("new");
  };
  const wait = async () => { for (let i = 0; i < 25 && !find(); i++) await new Promise((r) => setTimeout(r, 100)); return find(); };
  if (selectedSession === sid && find()) return show(find());
  if (selectedSession !== sid) openJournal(sid);
  let row = await wait();
  if (!row) {  // hidden by the filter or the low-level actions switch
    sessionFilter = "all";
    renderJournal();
    row = await wait();
  }
  if (row) show(row);
}

let lastTimelineKey = "";
async function renderTimeline(events, container, filter, dated = false) {
  // dated: the System / Disarmed journal spans days, so each time gets its date
  const tm = (t) => dated && t ? `${dayShort(t)} ${hhmmss(t)}` : hhmmss(t);
  const filtered = events.filter((ev) => eventMatchesFilter(ev, filter));
  const key = JSON.stringify([container.id, filtered.length, filtered[filtered.length - 1]?.t,
    filtered.reduce((n, e) => n + (e.pending ? 1 : 0), 0), filter, showActions]);
  if (key === lastTimelineKey && container.dataset.rendered === "1") return;
  lastTimelineKey = key;
  const seq = ++detailSeq;
  if (!filtered.length) {
    container.innerHTML = `<div class="muted small">${$t("No matching events.")}</div>`;
    container.dataset.rendered = "1";
    return;
  }
  const rows = await Promise.all(filtered.map(async (ev) => {
    if (ev.kind !== "camera") {
      const last = ev.last_image ? await mediaUrl(ev.last_image) : "";  // a lost camera's last picture
      const pic = last ? `<div class="tl-imgs"><img src="${esc(last)}" alt="" data-cap="${esc($t`${roomName(ev.room)} · last picture ${hhmmss(ev.last_image_t)}`)}" onerror="this.style.display='none'"></div>` : "";
      return `<div class="tl-item${ev.detail ? " detail" : ""}" data-t="${ev.t}"><time>${tm(ev.t)}</time><div class="tl-main">${nonCamEventHtml(ev)}${pic}</div></div>`;
    }
    const files = [...(ev.frames || []), ...(ev.hd ? [ev.hd] : [])];
    const urls = files.length ? await Promise.all(files.map(mediaUrl)) : [];
    const cap = `${roomName(ev.room)} · ${hhmmss(ev.t)}`;
    const imgs = urls.map((u, i) => u ? `<img src="${esc(u)}" alt="" data-cap="${esc(cap)}" onerror="this.style.display='none'">` : "").join("");
    const calls = ev.calls?.length ? `<button class="small" data-calls="${esc(ev.calls.join(","))}">${ic("robot-outline")} LLM <span class="nb">${ev.calls.length}</span></button>` : "";
    const v = ev.verdict;
    const desc = v ? `${v.changes ? `<div class="small">${$t`Changes: ${esc(v.changes)}`}</div>` : ""}${v.description ? `<div class="small muted">${esc(v.description)}</div>` : ""}` : "";
    return `<div class="tl-item" data-t="${ev.t}"><time>${tm(ev.t)}</time><div class="tl-main">
      <div class="tl-head"><b>${esc(roomName(ev.room))}</b> ${camStatusPill(ev, true)} ${calls}</div>
      <div class="small muted">${esc(camExtraInfo(ev))}</div>
      ${desc}${imgs ? `<div class="tl-imgs">${imgs}</div>` : ""}
    </div></div>`;
  }));
  if (seq !== detailSeq) return;
  container.innerHTML = rows.join("");
  container.dataset.rendered = "1";
}

// "Thu 27 Nov · 18h → 20h · 2 h": the day, the start and end to the nearest hour, the length (minutes under an hour)
const sessionDay = (t) => { const d = new Date(t * 1000), f = (o) => d.toLocaleDateString(LOC, o);
  return `${f({ weekday: "short" })} ${d.getDate()} ${f({ month: "short" })}`; };
const roundH = (t) => { const d = new Date(t * 1000); return `${(d.getHours() + (d.getMinutes() >= 30 ? 1 : 0)) % 24}h`; };
const roundDur = (s) => s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : `${Math.round(s / 3600)} h`;
function sessionWhen(s) {
  const end = s.ended ?? Date.now() / 1000;
  return `${sessionDay(s.started)} · ${roundH(s.started)} → ${s.ended != null ? roundH(s.ended) : $t("now")} · ${roundDur(end - s.started)}`;
}
// An incident span's card (server side: span_summaries), after its session's: its own counts, and a click shows it alone
const spanOf = (s, t0) => (s?.incidents || []).find((i) => i.t0 === t0) || null;
function spanCardHtml(s, i) {
  const g = { t0: i.t0, t1: i.t1 ?? sessEnd(s), span: i }, L = segLook(s, g);
  const sel = journalTab === "sessions" && selectedSession === s.id && selectedSpan === i.t0;
  const span = `${hm(i.t0)} → ${i.t1 == null ? $t("now") : hm(i.t1)} · ${dur(g.t1 - i.t0)}`;
  return `<button class="sess span-card${sel ? " sel" : ""}" style="--c:${L.c}" data-sess="${esc(s.id)}" data-span="${i.t0}">
    <span class="ico">${L.icon}</span>
    <span class="sess-main">
      <span class="sess-top"><b>${esc(L.name)}</b>${i.t1 == null ? `<span class="pill sm info">${$t("Active")}</span>` : ""}${i.by ? `<span class="small muted">${esc(i.by)}</span>` : ""}</span>
      <span class="small muted">${esc(span)} · ${$t`in the ${esc(sessionName(s))} session`}</span>
      <span class="sess-counts">${sessionSummaryHtml(i)}</span>
    </span></button>`;
}
function sessionCardHtml(s) {
  const name = sessionName(s);
  return `<button class="sess ${sessionTone(s)}${journalTab === "sessions" && selectedSession === s.id && selectedSpan == null ? " sel" : ""}" data-sess="${esc(s.id)}">
    <span class="ico">${sessionIcon(s)}</span>
    <span class="sess-main">
      <span class="sess-top"><b>${esc(name)}</b>${sessionHeadBadge(s)}${visitorPill(s)}</span>
      <span class="small muted">${esc(sessionWhen(s))}</span>
      <span class="sess-counts">${sessionSummaryHtml(s)}</span>
    </span></button>`;
}
function sessionTone(s) {
  if (s.ended == null) return "s-active";
  const lvl = sessionLevel(s);
  if (lvl >= 3 || s.kind === "hazard") return "s-bad";
  if (lvl >= 1) return "s-warn";
  return sessionVisits(s).length ? "s-visit" : "";
}
function sessionSpan(s) {
  return s.ended != null
    ? `${when(s.started)} → ${when(s.ended)} · ${dur(s.ended - s.started)}`
    : `${$t`Started ${when(s.started)}`} · ${dur(Date.now() / 1000 - s.started)}`;
}

// Every card of the journal, newest start first: sessions and their incident spans together (a span starting with its
// session after it). JOURNAL_SHOWN caps the cards, not the sessions.
function journalItems(list) {
  return list.flatMap((s) => [{ t: s.started, k: 1, sid: s.id, html: sessionCardHtml(s) },
    ...(s.incidents || []).map((i) => ({ t: i.t0, k: 0, sid: s.id, span: i.t0, html: spanCardHtml(s, i) }))])
    .sort((p, q) => q.t - p.t || q.k - p.k);
}
// Index of the selected session or span card among the items (-1: none, or the system bubble).
function selectedCardIdx(items) {
  if (journalTab !== "sessions" || !selectedSession) return -1;
  return items.findIndex((x) => x.sid === selectedSession && (selectedSpan == null ? x.k === 1 : x.span === selectedSpan));
}

// The journal: one bubble per arm session (newest first) and one for the events outside sessions. A click opens
// its events below the list (#sess-detail) and, for a session, makes every camera timeline cover it. journalTab "system"
// or selectedSession say which one is selected (highlighted); a second click, or the ✕, unselects it.
function renderJournal() {
  const list = [...(S.sessions || [])].reverse();
  const listKey = JSON.stringify([list.map((s) => [s.id, s.ended, s.peak_level, s.event_count, s.counts, (s.incidents || []).map((i) => [i.t0, i.t1, i.counts]),
    s.ended == null ? Math.floor(Date.now() / 60000) : 0]), S.system_count, selectedSession, selectedSpan, journalTab, allSessions]);
  if ($("journal").dataset.listKey !== listKey) {
    $("journal").dataset.listKey = listKey;
    const items = journalItems(list), selIdx = selectedCardIdx(items);
    const shown = allSessions || selIdx >= JOURNAL_SHOWN ? items : items.slice(0, JOURNAL_SHOWN), expanded = shown.length > JOURNAL_SHOWN;
    const bubbles = shown.map((x) => x.html);
    if (items.length > JOURNAL_SHOWN) {
      const more = items.slice(JOURNAL_SHOWN).filter((x) => x.k === 1).length;  // the oldest card is always a session's
      bubbles.push(`<button class="sess more" data-more="1" data-expanded="${expanded ? 1 : 0}"><span class="ico">${ic(expanded ? "chevron-up" : "chevron-down")}</span><span class="sess-main">
        <span class="sess-top"><b>${expanded ? $t("Show fewer") : $n(more, "# older session", "# older sessions")}</b></span>
        <span class="small muted">${expanded ? $t`back to the last ${JOURNAL_SHOWN} cards` : $t`since ${esc(sessionDay(list[list.length - 1].started))}`}</span></span></button>`);
    }
    bubbles.push(`<button class="sess${journalTab === "system" ? " sel" : ""}" data-sess="system"><span class="ico">${ic("cog")}</span><span class="sess-main">
      <span class="sess-top"><b>${$t("System / Disarmed")}</b></span>
      <span class="small muted">${$n(S.system_count || 0, "# event outside the arm sessions", "# events outside the arm sessions")}</span></span></button>`);
    $("journal").innerHTML = bubbles.join("");
  }
  renderSessionDialog();
}

function renderSessionDialog() {
  const box = $("sess-detail"), sys = journalTab === "system";
  const sess = sys ? null : (S.sessions || []).find((x) => x.id === selectedSession);
  if (!sys && !sess) { box.hidden = true; return; }
  const id = sys ? "system" : sess.id;
  const span = sys ? null : spanOf(sess, selectedSpan);  // an incident span alone: its events only
  const all = S.session_detail?.id === id ? S.session_detail.events : null;
  const evs = all && span ? all.filter((e) => e.t >= span.t0 && e.t <= (span.t1 ?? Infinity)) : all;
  const nActions = evs ? evs.filter((e) => e.kind === "action" && e.detail).length : 0;
  const headKey = JSON.stringify(sys ? ["system", S.system_count] : [sess.id, sess.ended, sess.peak_level, sess.counts, span,
    sess.ended == null ? Math.floor(Date.now() / 60000) : 0]);
  if ($("sess-dlg-head").dataset.key !== headKey && span) {
    $("sess-dlg-head").dataset.key = headKey;
    const g = { t0: span.t0, t1: span.t1 ?? sessEnd(sess), span }, L = segLook(sess, g);
    $("sess-dlg-head").innerHTML = `<span class="ico" style="--c:${L.c}">${L.icon}</span>
      <div class="t"><b>${esc(L.name)}</b>${span.by ? ` <span class="small muted">· ${esc(span.by)}</span>` : ""}
        <span class="small muted">${esc(`${when(span.t0)} → ${span.t1 == null ? $t("now") : when(span.t1)} · ${dur(g.t1 - span.t0)}`)} ·
          <a href="#" class="zlink" data-spanup="${esc(sess.id)}">${sessionIcon(sess)} ${$t`${esc(sessionName(sess))} session`}</a></span>
        <span class="sess-counts" style="margin-top:4px">${sessionSummaryHtml(span)}</span></div>
      <button class="dlg-close" data-dlgclose="1">${ic("close")}</button>`;
  } else if ($("sess-dlg-head").dataset.key !== headKey) {
    $("sess-dlg-head").dataset.key = headKey;
    const mode = sys ? $t("System / Disarmed") : sessionName(sess);
    const meta = sys ? "" : [sess.by && $t`by ${sess.by}`, sess.disarmed_by && $t`disarmed by ${sess.disarmed_by}`,
      sess.bypassed?.length && $t`bypassed: ${sess.bypassed.join(", ")}`].filter(Boolean).join(" · ");
    $("sess-dlg-head").innerHTML = `<span class="ico">${sys ? ic("cog") : sessionIcon(sess)}</span>
      <div class="t"><b>${esc(mode)} ${sys ? "" : sessionHeadBadge(sess) + visitorPill(sess)}</b>
        <span class="small muted">${esc(sys ? $n(S.system_count || 0, "# event outside the arm sessions", "# events outside the arm sessions") : sessionSpan(sess))}${meta ? ` · ${esc(meta)}` : ""}</span>
        ${sys ? "" : `<span class="sess-counts" style="margin-top:4px">${sessionSummaryHtml(sess)}</span>`}</div>
      ${sys || sess.ended == null ? "" : `<button class="dlg-close" data-sessdel="${esc(sess.id)}">${ic("delete-outline")}</button>`}
      <button class="dlg-close" data-dlgclose="1">${ic("close")}</button>`;
  }
  const bodyKey = JSON.stringify([id, selectedSpan, sessionFilter, showActions, !!evs, nActions]);
  const body = $("sess-dlg-body");
  if (body.dataset.key !== bodyKey) {
    body.dataset.key = bodyKey;
    lastTimelineKey = "";
    body.innerHTML = sys
      ? `<div class="tl-bar"><label class="small muted"><input type="checkbox" id="tl-actions" ${showActions ? "checked" : ""}> ${$t("show low-level actions")}${evs ? ` (${nActions})` : ""}</label></div>
         <div class="card"><div id="tl-body"><span class="muted small">${evs ? "" : $t("Loading…")}</span></div></div>`
      : `<div id="sess-band"></div>
         <div class="tl-bar">
           <button class="${sessionFilter === "all" ? "on" : ""}" data-sfilt="all">${$t("All")}</button>
           <button class="${sessionFilter === "alerts" ? "on" : ""}" data-sfilt="alerts">${$t("Humans & alerts")}</button>
           <button class="${sessionFilter === "pets" ? "on" : ""}" data-sfilt="pets">${$t("Pets")}</button>
           <button class="${sessionFilter === "fp" ? "on" : ""}" data-sfilt="fp">${$t("Nobody")}</button>
           <span style="flex:1"></span>
           <label class="small muted"><input type="checkbox" id="tl-actions" ${showActions ? "checked" : ""}> ${$t("low-level actions")}${evs ? ` (${nActions})` : ""}</label>
         </div>
         <div class="card"><div id="tl-body"><span class="muted small">${evs ? "" : $t("Loading…")}</span></div></div>`;
  }
  box.hidden = false;
  if (!evs) return;
  if (sys) { renderTimeline([...evs].reverse(), $("tl-body"), "all", true); return; }
  const band = $("sess-band");
  if (band) {  // redrawn when the events, the filter or (for an open session) the minute change
    const key = JSON.stringify([sess.id, selectedSpan, evs.length, evs[evs.length - 1]?.t, sess.ended, sessionFilter, sess.ended == null ? Math.floor(Date.now() / 30000) : 0]);
    const of = span ? { ...sess, started: span.t0, ended: span.t1 ?? sess.ended } : sess;  // a span: the band covers it alone
    if (band.dataset.key !== key) { band.dataset.key = key; band.innerHTML = sessionBandHtml(of, evs); keepTip(); }
  }
  renderTimeline(evs, $("tl-body"), sessionFilter);
}

function detailInSight() {  // its heading just under the top bar (panel.css scroll-margin-top)
  hdrRoom();  // now: a band may have just been drawn there, not measured yet
  $("sess-detail").scrollIntoView({ behavior: "smooth", block: "start" });
}
function openJournal(id, toggle = false, scroll = true) {
  if (toggle && (id === "system" ? journalTab === "system" : journalTab === "sessions" && selectedSession === id && selectedSpan == null)) return closeJournal();  // a span of it selected: its session card opens the whole session
  if (id === "system") leavePeriod();
  selectedSpan = null;
  if (id === "system") { journalTab = "system"; selectedSession = null; }
  else {  // a session: the camera timelines cover it (period mode)
    journalTab = "sessions"; selectedSession = id;
    const s = (S?.sessions || []).find((x) => x.id === id);
    if (s) setPeriod(s.started, s.ended ?? nowS(), { sid: id, live: s.ended == null, render: false });
  }
  $("sess-dlg-head").dataset.key = ""; $("sess-dlg-body").dataset.key = "";
  renderJournal(); renderCams(); load();
  if (scroll) requestAnimationFrame(detailInSight);
}
function openSpan(sid, t0, toggle = false, scroll = true) {  // a span's card (or its band on the period bar): its events, the period it alone
  if (toggle && journalTab === "sessions" && selectedSession === sid && selectedSpan === t0) return closeJournal();
  const s = (S?.sessions || []).find((x) => x.id === sid), i = spanOf(s, t0);
  if (!i) return openJournal(sid, false, scroll);
  journalTab = "sessions"; selectedSession = sid; selectedSpan = t0;
  const live = i.t1 == null && s.ended == null, t1 = i.t1 ?? sessEnd(s), pad = Math.max(0, MIN_SPAN - (t1 - t0)) / 2;  // at least MIN_SPAN, around it
  setPeriod(t0 - pad, live ? nowS() : t1 + pad, { sid: null, live, render: false });
  if (i.kind === "alarm") footIncident(t0);  // the cameras recorded by Frigate: on its start, ▶ to watch it (footage.js)
  $("sess-dlg-head").dataset.key = ""; $("sess-dlg-body").dataset.key = "";
  renderJournal(); renderCams(); load();
  if (scroll) requestAnimationFrame(detailInSight);
}
function leavePeriod() {  // the open session or span goes: back to the live period, if the period came from it
  if (selectedSpan != null || (PERIOD.sid && PERIOD.sid === selectedSession)) lastHours({ render: false });
}
function closeJournal() {
  if (!selectedSession && journalTab !== "system") return;
  leavePeriod();
  selectedSession = null; selectedSpan = null; journalTab = "sessions";
  renderJournal(); renderCams(); load();
}

// Deleting a session: a modal with the two ways to delete it, or cancel (Esc and the backdrop cancel too).
function askDeleteSession(id) {
  const d = $("del-dlg"), sess = (S.sessions || []).find((x) => x.id === id);
  $("del-dlg-sub").textContent = sess ? sessionSpan(sess) : $t`Session ${id}`;
  d.returnValue = "";
  d.onclose = () => {
    const how = d.returnValue;
    if (how !== "session" && how !== "pictures") return;
    closeJournal();
    run(how === "pictures" ? $t("Delete session and pictures") : $t("Delete session"),
        () => svc("delete_session", { session_id: id, pictures: how === "pictures" }));
  };
  d.showModal();
}
$("del-dlg").onclick = (ev) => { if (ev.target === $("del-dlg")) $("del-dlg").close(); };  // backdrop
document.addEventListener("change", (ev) => {
  if (ev.target.id === "tl-actions") {
    showActions = ev.target.checked;
    renderJournal();
  }
});
