// ---- An event, described: its colour on a timeline, its pill, its tooltip, its details, its pictures.
const STATUS_RANK = { trace: 0, false_positive: 1, pet: 2, possible_human: 3, likely_human: 4, human: 5 };  // drawn last = on top
const CAM_STATUS = {
  human: { label: $t("Human"), icon: ic("account-alert"), cls: "bad" },
  likely_human: { label: $t("Likely human"), icon: ic("account-question"), cls: "warn" },
  possible_human: { label: $t("Possible human"), icon: ic("help-circle-outline"), cls: "warn" },
  pet: { label: $t("Pet"), icon: ic("cat"), cls: "info" },
  false_positive: { label: $t("Nobody"), icon: ic("check-circle-outline"), cls: "ok" },
  trace: { label: $t("Trace"), icon: ic("camera-outline"), cls: "" },
};
const WHY_TEXT = {
  // started by a zone sensor (the sensor itself is named before: ev.sensor_name); what was done about it
  sensor_llm: $t("checked by the LLM"),
  sensor_recheck: $t("checked by the LLM after the cooldown"),
  sensor_trusted: $t("trusted, no LLM"),
  sensor_recorded: $t("recorded, no LLM"),
  sensor_cooldown: $t("LLM skipped: cooldown"),
  sensor_offline: $t("No internet: not checked"),
  sensor_late: $t("Checked once the internet was back"),
  sensor_garden_watch: $t("LLM skipped: garden watch"),
  sensor_alarm_active: $t("trusted: alarm active"),
  sensor_round: $t("checked by the LLM: alarm active"),
  sensor_visitor: $t("visitor mode: recorded, no LLM"),
  // started by Vigie, a door, the camera's own upload or a test
  alarm_check: $t("Periodic alarm check"),
  recording: $t("Camera's own recording"),
  contact: $t("Door or window (pictures: SD + HD, 2 s apart)"),
  garden_watch: $t("Garden watch check"),
  manual: $t("Manual check"),
};

// A timeline entry's colour (--st-*): a check running, a door, an area event (tampering, Vigie's actions), else its status.
function evSt(ev) {
  if (ev.pending) return "pending";
  if (ev.mode === "contact") return "contact";
  if (ev.mode === "area") return (ev.area === "tamper" && ev.event !== "camera_back") || (ev.area === "hazard" && ev.milestone !== "cleared") ? "tamper" : "area";
  return ev.status || "trace";
}

// An area event (core/area.py): something that happened where the camera looks, from the journal.
const stateWord = (st) => ALARM[st]?.[0].toLowerCase() || st;  // the alarm's state as an event keeps it
function areaMeta(ev) {
  const e = ev.event, ent = ev.entity ? (S.contacts.find((x) => x.entity === ev.entity)?.label || ev.entity.replace(/^light\./, "")) : "";
  if (ev.area === "tamper") {
    if (e === "camera_lost") return { label: $t("Camera unreachable"), icon: ic("cctv-off"), cls: "bad" };
    if (e === "camera_back") return { label: $t("Camera back online"), icon: ic("cctv"), cls: "" };
    if (e === "cameras_unreachable_at_arming") return { label: $t("Unreachable at arming"), icon: ic("cctv-off"), cls: "warn" };
    if (e === "siren_lost") return { label: $t`Siren ${ev.siren} unreachable`, icon: ic("bell-off-outline"), cls: "bad" };
    if (e === "siren_back") return { label: $t`Siren ${ev.siren} back online`, icon: ic("bell-ring-outline"), cls: "" };
    if (e === "sirens_unreachable_at_arming") return { label: $t("Siren unreachable at arming"), icon: ic("bell-off-outline"), cls: "warn" };
    if (e === "contacts_lost" || e === "contacts_unreachable_at_arming") return { label: $t`Contact unreachable: ${(ev.contacts || []).join(", ")}`, icon: ic("alert-outline"), cls: "bad" };
    if (e === "contacts_back") return { label: $t`Contact reachable again: ${(ev.contacts || []).join(", ")}`, icon: ic("door-open"), cls: "" };
    if (e === "contact_case_open") return { label: $t`Contact's case opened: ${(ev.contacts || []).join(", ")}`, icon: ic("alert-outline"), cls: "bad" };
    if (e === "contact_case_back") return { label: $t`Contact's case closed: ${(ev.contacts || []).join(", ")}`, icon: ic("door"), cls: "" };
    if (e === "light_on") return { label: $t`Light switched on: ${ent}`, icon: ic("lightbulb-on-outline"), cls: "bad" };
    return { label: $t`Tampering: ${e || ""}`, icon: ic("alert-outline"), cls: "bad" };
  }
  if (ev.area === "garden") {
    const m = ev.milestone;
    return { label: m === "started" ? $t("Garden watch started") : m === "level2" ? $t("Garden watch escalated") : m === "level3"
      ? $t("Garden watch: alarm") : m === "ended" ? $t("Garden watch ended") : $t`Garden: ${m || ""}`, icon: ic("tree"), cls: m === "level3" ? "bad" : "warn" };
  }
  if (ev.area === "hazard") {
    const m = ev.milestone, words = { detected: "", on_again: $t(": on again"), cleared: $t(": clear") };
    return { label: `${ev.name || ev.hazard}${words[m] ?? `: ${m || ""}`}`, icon: hazardIcon([ev.hazard]), cls: m === "cleared" ? "" : "bad" };
  }
  return { label: String(ev.msg || "Vigie").replace(/^\p{Extended_Pictographic}\uFE0F?\s*/u, ""), icon: ic("shield-home"), cls: "" };  // Vigie's own action
}

function camStatusMeta(ev) {
  if (ev.pending) return { label: $t("Checking…"), icon: ic("timer-sand"), cls: "info" };
  if (ev.mode === "area") return areaMeta(ev);
  const seen = ev.source === "frigate" ? ev.label : ev.frigate_label;  // Frigate's detection (frigate.events), alone or with its pictures: no verdict to show
  if (ev.source === "frigate" || (ev.frigate_id && ev.status === "trace")) return { label: seen ? `Frigate · ${seen}` : "Frigate", icon: ic("video-outline"), cls: "" };
  if (ev.status === "trace" && ev.mode === "recording") return { label: ev.detected ? `${$t("Recording")} · ${ev.detected === "person" ? $t("person") : $t("motion")}` : $t("Recording"), icon: ic("video-outline"), cls: "" };  // a camera's own (camera.recordings)
  if (ev.status === "trace" && ev.mode === "trace") return { label: $t("Snapshot"), icon: ic("camera-outline"), cls: "" };  // the periodic one
  if (ev.mode === "contact") return contactMeta(ev);  // a door or window opened or closed (doors.py)
  return CAM_STATUS[ev.status] || { label: ev.status || $t("Trace"), icon: ic("camera-outline"), cls: "" };
}

const CONTACT_ICONS = {  // closed, open; by the contact's kind (core/doors.py's contact_kind), as on the dashboard card
  window: [ic("window-closed-variant"), ic("window-open-variant")], sliding: [ic("door-sliding"), ic("door-sliding-open")],
  garage: [ic("garage-variant"), ic("garage-open-variant")], door: [ic("door-closed"), ic("door-open")],
};
// A door or window event: "Front door opened"; "… & closed" when it closed again within the event (DOOR_MERGE),
// "+1 other" when other contacts joined it (counted once each, whatever their changes).
function contactMeta(ev) {
  const cs = ev.contacts || [], c = cs[0] || {};
  const icons = CONTACT_ICONS[S.contacts.find((x) => x.entity === c.entity)?.kind] || CONTACT_ICONS.door;
  const others = new Set(cs.map((x) => x.entity).filter((e) => e !== c.entity)).size;
  const back = cs.some((x) => x.entity === c.entity && x.state !== c.state);  // the same contact changed back
  const label = (c.state === "off" ? back ? $t`${c.label || $t("Contact")} closed & opened` : $t`${c.label || $t("Contact")} closed` : back ? $t`${c.label || $t("Contact")} opened & closed` : $t`${c.label || $t("Contact")} opened`)
    + (others ? ` ${$n(others, "+# other", "+# others")}` : "");
  return { label, icon: icons[c.state === "off" ? 0 : 1], cls: "info" };
}

function camStatusPill(ev, small = false) {
  const m = camStatusMeta(ev), v = ev.verdict;
  const conf = !ev.pending && ev.status === "human" && v?.confidence != null ? ` ${(v.confidence * 100).toFixed(0)}%` : "";
  const burg = ev.burglary ? ` <span class="pill ${small ? "sm " : ""}bad">${ic("magnify")} ${$t("burglary signs")}</span>` : "";
  return `<span class="pill ${small ? "sm " : ""}${m.cls}">${m.icon} ${esc(m.label)}${conf}</span>${burg}`;
}

function camExtraInfo(ev) {
  const parts = [];
  if (ev.mode === "area") return [ev.area === "action" ? "" : ev.msg || "", ev.alarm ? $t`alarm ${stateWord(ev.alarm)}` : ""].filter(Boolean).join(" · ");
  if (ev.sensor_name) parts.push(ev.sensor_kind ? `${ev.sensor_name} (${ev.sensor_kind})` : ev.sensor_name);
  const frigate = ev.source === "frigate";
  if (ev.why && !frigate) parts.push(WHY_TEXT[ev.why] || ev.why);
  if (frigate || ev.frigate_id) parts.push(parts.length ? $t("detected by Frigate") : $t("Detected by Frigate"));
  if (ev.clip) parts.push(dur(ev.clip[1] - ev.clip[0]));  // its clip's length
  if (ev.mode === "contact") parts.push((ev.contacts || []).map((c) => `${hm(c.t)}:${String(Math.floor(c.t % 60)).padStart(2, "0")} ${c.state === "off" ? $t`${c.label} closed` : $t`${c.label} opened`}`).join(", "));
  if (ev.gap != null && ev.frames?.length > 1) parts.push($t`vs ${dur(ev.gap)} earlier`);
  if (ev.source && ev.source !== "direct" && !frigate) parts.push($t`from ${ev.source}`);
  if (ev.backup) parts.push($t("backup image"));
  const v = ev.verdict;
  if (v) {
    const models = ev.first
      ? `${ev.first.model} (${ev.first.human ? $t("human") : $t("nobody")} ${(ev.first.confidence * 100).toFixed(0)}%) → ${v.model}`
      : `${v.model}${v.confidence != null ? ` (${(v.confidence * 100).toFixed(0)}%)` : ""}`;
    parts.push(models);
  } else if (ev.error) {
    parts.push(ev.error);
  } else if (!ev.pending && (ev.mode === "llm" || ev.mode === "check" || ev.mode === "garden")) {
    parts.push(ev.frames?.length || ev.hd ? $t("LLM unavailable") : $t("no image"));
  }
  return parts.join(" · ");
}

// On the picture, bottom left: a pill with the event's kind, and one with a robot if the LLM checked it, its pictures when more than one, a film for a clip.
function evStatusPill(ev) {  // the card's event: its status (top left, by the time)
  const m = camStatusMeta(ev), v = ev.verdict;
  const conf = !ev.pending && ev.status === "human" && v?.confidence != null ? ` ${(v.confidence * 100).toFixed(0)}%` : "";
  return `<span class="evpill st-${esc(evSt(ev))}" title="${esc(m.label)}">${m.icon} <span class="lbl">${esc(m.label)}${conf}</span>${ev.burglary ? " · " + ic("magnify") : ""}</span>`;
}
function evMediaPill(ev) {  // the card's event: what it holds (bottom right): checked by the LLM, its images, its clip
  const { files } = evFiles(ev), llm = ev.calls?.length || ev.verdict;
  const media = [llm ? ic("robot-outline") : "", files.length > 1 ? `${files.length} ${ic("image-multiple-outline")}` : "", ev.video ? ic("filmstrip") : ""].filter(Boolean).join(" ");
  return media ? `<span class="evpill plain">${media}</span>` : "";
}
// A camera event's text over the viewer's picture: what the camera info says, the changes, the description (one line, a click opens it).
function evNote(ev) {
  const v = ev.verdict;
  return [camExtraInfo(ev), v?.changes ? $t`Changes: ${v.changes}` : "", v?.description || ""].filter(Boolean).map(esc).join(" · ");
}
// Its LLM calls, as a button in the viewer's title.
const evCallsBtn = (ev) => ev.calls?.length ? `<button class="zp" data-calls="${esc(ev.calls.join(","))}">${ic("robot-outline")} LLM <span class="nb">${ev.calls.length}</span></button>` : "";

function tlTip(ev) {
  const m = camStatusMeta(ev), v = ev.verdict;
  const conf = !ev.pending && v?.confidence != null && v.human ? ` ${(v.confidence * 100).toFixed(0)}%` : "";
  const desc = v?.description ? `<div class="muted">${esc(String(v.description).slice(0, 140))}</div>` : "";
  const chg = v?.changes ? `<div>${$t`Changes: ${esc(String(v.changes).slice(0, 120))}`}</div>` : "";
  const info = camExtraInfo(ev);
  return `<b><span style="color:var(--st-${esc(evSt(ev))})">▮</span> ${m.icon} ${esc(m.label)}${conf}${ev.burglary ? " · " + ic("magnify") + ` ${$t("burglary signs")}` : ""}</b>`
    + `<div>${esc(when(ev.t))}</div>`
    + (info ? `<div class="muted">${esc(info)}</div>` : "") + chg + desc;
}

function evFiles(ev) {  // the pictures of a camera event and the one shown first
  const files = [...(ev.frames || []), ...(ev.hd ? [ev.hd] : [])];
  return { files, def: ev.hd || ev.mode === "check" || ev.mode === "garden" ? files.length - 1 : 0 };
}
