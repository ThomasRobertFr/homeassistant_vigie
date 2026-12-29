// ---- The page's state: vigie_alarm/state's answer (S, at each poll), what each card shows (view), the names of
// the zones and modes, and what the alarm watches right now.
let S = null, imgTick = Date.now();
// "Vigie tools" opens this page with ?view=tools: Setup, Settings, Monitoring and Tests.
const VIEW = new URLSearchParams(location.search).get("view") === "tools" ? "tools" : "main";
document.body.classList.add("view-" + VIEW);
const view = {};  // room -> {t: event time or 0 for live}
const viewOf = (room) => view[room] || (view[room] = { t: 0, img: 0 });

// internet.status: the text of the owner's sensor, null when it says nothing
const internetText = () => { const t = S.internet_status?.state; return !t || ["unavailable", "unknown", "missing"].includes(t) ? null : t; };
// The main internet link is down, a second one works (internet.main_link, internet.ping)
const onOtherLink = () => S.internet?.state === "off" && S.online?.state === "on";

const ALARM = {  // label, colour, icon
  disarmed: [$t("Disarmed"), "ok", "shield-off-outline"], arming: [$t("Arming"), "warn", "shield-sync-outline"], armed_away: [$t("Away"), "info", "walk"],
  armed_home: [$t("Home"), "info", "home"], armed_night: [$t("Night"), "info", "weather-night"], armed_vacation: [$t("Vacation"), "info", "beach"],
  armed_custom_bypass: [$t("Visit"), "warn", "account"], pending: [$t("Countdown"), "warn", "timer-sand"], triggered: [$t("ALARM"), "bad", "alarm-light"],
};
const LEVEL = { 0: [$t("quiet"), ""], 1: [$t("courtesy"), "warn"], 2: [$t("garden deterrence"), "warn"], 3: [$t("alarm"), "bad"] };
// A zone's name, icon and place come from the configuration (zones.<key>: name, icon; its order), sent as
// S.zone_info.
const zoneInfo = (r) => (S && S.zone_info || []).find((z) => z.key === r);
const roomIcon = (r, dflt = "home") => { const z = zoneInfo(r); return ic(z && z.icon) || ic(dflt); };  // an icon outside MDI: the default
const SESSION_ICONS = { armed_away: "walk", armed_vacation: "beach", armed_home: "home", armed_night: "weather-night", arming: "shield-sync-outline" };
const modeIcon = (mode) => ic(SESSION_ICONS[mode] || "shield-check-outline");
const SESSION_MODES = {
  armed_away: $t("Away"),
  armed_vacation: $t("Vacation"),
  armed_home: $t("Home"),
  armed_night: $t("Night"),
  arming: $t("Arming"),
};
// A session's name: its mode, "Visit (Away)" for a visit's own session; its icon likewise
// (no mode: the alarm set off while disarmed, vigie_alarm.trigger)
const sessionName = (s) => s?.kind === "hazard" ? s.name || $t("Hazard") : SESSION_MODES[s?.mode] || (s?.triggered ? $t("Disarmed") : $t("Armed"));
const incidentName = (e) => (!e.incident_home ? $t("Away") : e.arm_mode === "armed_night" ? $t("Night") : $t("Home"));
const hazardIcon = (keys) => ic(keys?.includes("fire") ? "fire" : keys?.includes("leak") ? "water" : "alert-outline");
const sessionIcon = (s) => s?.kind === "hazard" ? hazardIcon(s.hazards) : modeIcon(s?.mode);
const camRank = (r) => { const zs = S && S.zone_info || [], i = zs.findIndex((z) => z.key === r); return i < 0 ? zs.length : i; };
const roomName = (r) => { const z = zoneInfo(r); return z ? z.name : r; };

function label(entity) {
  const c = S.contacts.find((x) => x.entity === entity);
  return c ? c.label : entity.replace(/^binary_sensor\./, "");
}

function armedMode() {
  // "away" / "night" / "home" while the alarm is armed and waiting for something to happen; null otherwise
  // (disarmed, arming, countdown and alarm: see incidentState).
  // During a visit the alarm's state is armed_custom_bypass: the mode is the engine's.
  const st = S.alarm?.state === "armed_custom_bypass" ? S.engine.arm_mode : S.alarm?.state;
  if (st === "armed_away" || st === "armed_vacation") return "away";
  if (st === "armed_night") return "night";
  if (st === "armed_home") return "home";
  return null;
}
function incidentState() {
  // "pending" (countdown) / "triggered" (alarm going off): Vigie still watches (engine.person_detected,
  // check rounds, sign), the alarm has nothing new to trigger.
  const st = S.alarm?.state;
  return st === "pending" || st === "triggered" ? st : null;
}
// Opening this contact would do something now: the engine says so (Engine.contacts_watched).
const contactTrigger = (d) => (S.engine.contacts_watched || []).includes(d.entity);
function cameraTrigger(c) {
  // What the camera watches now (text), or null: garden watch (away or night), LLM check on a detection
  // (away); during the countdown and the alarm, its own person detection (trusted, the garden's too; a human
  // sign while the alarm goes off away) and the check rounds. Visitor mode: detections are recorded.
  if (c.privacy?.state === "on" || S.engine.lost.includes(c.room)) return null;
  const m = armedMode(), visitor = S.engine.visitor;
  if (m) {
    if (visitor) return c.person && (m === "away" || (c.garden && m === "night")) ? "detection recorded (visitor mode)" : null;
    if (c.garden) return m === "home" ? null : "garden watch";  // at home, it may be you
    return m === "away" && c.person ? "detection → LLM check" : null;
  }
  const inc = incidentState();
  if (!inc) return null;
  const parts = [], sign = inc === "triggered" && !S.engine.incident_home;
  if (c.person) {
    if (visitor) parts.push("detection recorded (visitor mode)" + (sign ? ", a human sign" : ""));
    else parts.push("detection → person notified" + (sign ? ", a human sign" : ""));  // the garden too: it's closed
  }
  if (inc === "triggered" && c.alarm && !S.engine.visitor && !(S.engine.arm_mode === "armed_night" && c.night === "off")) parts.push("LLM check every round");
  return parts.length ? parts.join(", ") : null;
}

function recentOf(kind, key) {
  // Incidents of the last 5 min in the arm session (server side: kept across restarts), newest first.
  return (S.recent && S.recent[kind] && S.recent[kind][key]) || [];
}
const isBypassed = (d) => (S.alarm?.bypassed_sensors || []).includes(d.entity);  // a list

const checkWord = (st) => $t(st.replace(/^human \d+%.*|^nobody.+/, "")) || st.replace(/^human/, $t("human")).replace(/^nobody/, $t("nobody")).replace($t("+ changes"), $t("+ changes"));  // cameras.py's word for a camera's last check
function checkText(c) {  // checkSummary, as plain text (tooltips)
  const entries = Object.entries(c.rooms || {});
  return entries.length ? entries.map(([r, st]) => `${roomName(r)} ${checkWord(st)}`).join(" · ") : $t("no camera");
}
function checkSummary(c) {
  const entries = Object.entries(c.rooms || {});
  if (!entries.length) return $t("no camera");
  return entries.map(([r, st]) => {
    const bad = st.startsWith("human") || st.includes("changes"), warn = st === "no image" || st === "LLM unavailable";
    return `${esc(roomName(r))} <span style="color:var(${bad ? "--bad" : warn ? "--warn" : "--muted"})">${esc(checkWord(st))}</span>`;
  }).join(" · ");
}

function captureCounts(c) {  // [images, failed] of a capture
  return Object.values(c.stats).reduce((a, s) => [a[0] + s.direct[0] + s.hd[0], a[1] + s.direct[1] + s.hd[1]], [0, 0]);
}
const imagesText = (n) => $n(n[0], "# image", "# images") + (n[1] ? `, ${$n(n[1], "# failed", "# failed ones")}` : "");  // captureCounts, in words
function captureLine() {  // the Engine card's Capture line
  const c = S.capture;
  if (!c) return "";
  const n = captureCounts(c);
  return `${c.incident ? `${c.test ? $t("test capture") : $t("incident capture")} ${$t`started ${ago(c.started)}`} → <span class="muted">${esc(c.folder)}</span> ${$t("(to Drive)")}` : $t`capture started ${ago(c.started)} (local only)`} · ${imagesText(n)}`;
}
function captureText() {
  const c = S.capture, n = captureCounts(c);
  return `${c.incident ? `${c.test ? $t("Test capture") : $t("Incident capture")} ${$t`started ${ago(c.started)}`}` : $t`Capture started ${ago(c.started)}`} · ${imagesText(n)}`;
}
