// ---- Vigie tools: the tabs (Overview, Settings, Monitoring, Tests; the URL's #hash keeps the choice, any other
// opens the Overview), and the Overview tab: the configuration as the house it describes (vigie_alarm/setup, core/setup.py), with live states, what each part
// does in the chosen mode, and the problems seen now. The page only puts words on core/setup.py's codes
// (EFFECT, ISSUE: test_setup checks every code has one); what each part does comes from the engine itself.
// Each card's ⚙ opens what it shows in Settings (cfgGoto: a section, a zone); Add a zone, the zones' new key.
// While a saved change isn't applied, the cards show the saved configuration (`saved`).
const TABS = ["overview", "settings", "monitor", "tests"];
function showTab(tab) {
  if (!TABS.includes(tab)) tab = "overview";
  document.querySelectorAll("[data-pane]").forEach((el) => { el.hidden = el.dataset.pane !== tab; });
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === tab));
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", "#" + tab);
  if (tab === "overview" || tab === "monitor") loadSetup();
  if (tab === "monitor") {  // llm_calls.js, activity.js (same script: hoisted)
    loadEvents();
    if (S) { renderMonitor(); renderCamStats(); }  // health.js: its frame at once, not at the next state refresh (S and HEALTH exist by now)
  }
}
document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.onclick = () => showTab(b.dataset.tab));
addEventListener("hashchange", () => showTab(location.hash.slice(1)));

const setupHtml = {};  // id -> what it shows: written only when it changes, or a click or a tooltip would be lost at each refresh
function setupPut(id, html) { if (setupHtml[id] !== html) $(id).innerHTML = setupHtml[id] = html; }
let SETUP = null, setupMode = null, setupLoading = false;
async function loadSetup() {
  if (setupLoading) return;
  setupLoading = true;
  try { SETUP = await ws({ type: "vigie_alarm/setup" }); renderSetup(); if (S) renderMonitor(); }
  catch (e) { if (!applying) setupPut("setup-zones", `<span class="err">${esc(errText(e))}</span>`); }
  finally { setupLoading = false; }
}
// Live states: refreshed every 5 s while the Overview or Monitoring shows (and a vigie_alarm_event triggers the main poll, not this).
setInterval(() => { if (VIEW === "tools" && !document.hidden && ["overview", "monitor"].some((p) => !document.querySelector(`[data-pane="${p}"]`).hidden)) loadSetup(); }, 5000);

const secs = (s) => s >= 120 && s % 60 === 0 ? `${s / 60} min` : `${s} s`;
const MODE_HELP = {
  away: () => $t("Armed away or vacation, nobody home: what each part sets off. Once the alarm goes off, any opening, person or light switched on keeps the sirens going."),
  countdown: () => {
    const d = SETUP.house.delays;
    return $t`Away, a main door opened: ${secs(d.entry)} to disarm${d.warnings.length ? $t`, with spoken warnings ${d.warnings.map(secs).join(", ")} before the end` : ""}. What else does meanwhile.`;
  },
  home: () => $t`Armed by hand while you are in and awake: every door and window starts the countdown, nobody indoors nor in the garden sets anything off. The alarm rings ${secs(SETUP.house.night.sirens_for)}, once, in every zone.`,
  night: () => {
    const n = SETUP.house.night, zn = (k) => SETUP.zones.find((z) => z.key === k)?.name || k;
    return `${$t("Someone sleeps here. If the alarm goes off:")} `
      + (n.ringing.length ? $t`sirens for ${secs(n.sirens_for)} in ${n.ringing.map(zn).join(", ")}, once` : $t("no siren rings"))
      + (n.zone ? $t`, and a message in ${zn(n.zone)}.` : $t(", and no message (no night zone set)."));
  },
};
// [words, colour] per effect code (core/setup.py EFFECTS)
const EFFECT = {
  countdown: [$t("Countdown"), "warn"],
  alarm: [$t("Alarm at once"), "bad"],
  none: [$t("Nothing new"), "quiet"],
  check: [$t("Vision model checks"), "info"],
  check_garden: [$t("Vision model checks → garden watch"), "info"],
  believed: [$t("Believed, no model check"), "warn"],
  record: [$t("Pictures + notification"), ""],
  pictures: [$t("Pictures only"), ""],
  trace: [$t("Timeline mark"), "quiet"],
  rings: [$t("Rings"), "bad"],
  silent: [$t("Silent"), "quiet"],
  chime: [$t("Chimes"), "warn"],
};
// A sensor's rule while the internet is down (core/setup.py's _offline), in the away mode
function offlineWords(o) {
  if (!o) return "";
  if (o.mode === "record") return $t("no internet: recorded only");
  const n = o.mode === "trust" ? 1 : o.detections, held = o.mode === "rule" && o.on_for ? $t` of ${secs(o.on_for)} or more` : "";
  const what = n > 1 ? $t`${n} detections${held} in ${secs(o.within)}` : $t`1 detection${held}`;
  return $t`no internet: ${what} → ${o.garden ? $t("garden warning") : $t("countdown")}${o.joint ? $t(", or the joint rule") : ""}`;
}
const effectPill = (code, extra = "") => {
  const [w, c] = EFFECT[code] || [code, ""];
  return `<span class="pill sm fx ${c}">${esc(w)}${extra}</span>`;
};
const STATE_WORDS = { on: $t("on"), off: $t("off"), home: $t("home"), not_home: $t("away"), unavailable: $t("unavailable"), missing: $t("not found"), unknown: $t("unknown") };
// A sensor's health (core/sensor_health.py) in its row: its battery, an open case; its last sign of life in the tooltip.
function healthTag(h) {
  if (!h) return "";
  const tip = h.last_seen ? $t`Last seen ${agoStable(h.last_seen)}` : h.moved ? $t`Last change of one of its values: ${agoStable(h.moved)}` : "";
  const text = [h.battery != null ? `${Math.round(h.battery)} %` : h.low ? $t("low battery") : "", h.case_open ? $t("case open") : ""].filter(Boolean).join(" · ");
  return text || h.last_seen ? `<span class="tag"${tip ? ` data-tip="${esc(tip)}"` : ""}>${text || $t("seen")}</span>` : "";
}
function stateDot(x, kind = "") {
  const st = x?.state;
  const cls = st === "missing" ? "bad" : st === "unavailable" ? "warn" : kind === "contact" && st === "on" ? "warn"
    : st === "on" || st === "home" ? "ok" : "";
  return `<span class="dot ${cls}"></span>`;
}
// An entity: its friendly name (click: HA's more-info), its id and state in the tooltip.
function entityName(x, label) {
  if (!x) return "";
  const name = label || x.name || haName(x.entity);
  const st = STATE_WORDS[x.state] || x.state || "";
  return `<a class="ent" data-entity="${esc(x.entity)}" data-tip-html="${esc(`<b>${esc(name)}</b><div class='muted'>${esc(x.entity)}</div><div>${esc(st)}${x.since ? " · " + agoStable(+x.since) : ""}</div>`)}">${esc(name)}</a>`;
}
document.addEventListener("click", (ev) => {
  const a = ev.target.closest?.("a.ent[data-entity]");
  if (!a) return;
  try {
    window.parent.document.querySelector("home-assistant").dispatchEvent(
      new CustomEvent("hass-more-info", { detail: { entityId: a.dataset.entity }, bubbles: true, composed: true }));
  } catch (_) {}
});

const ISSUE = {  // core/setup.py's issue codes -> words; {e}: the entity, {z}: the zone, {l}: the contact's name
  missing: $t("{e} doesn't exist in Home Assistant"),
  unavailable: $t("{e} is unavailable"),
  unavailable_private: $t("{e} is unavailable (its camera is in privacy mode)"),
  unavailable_since_start: $t("{e} is unavailable since Home Assistant started: if it only reports detections (some cameras do), it comes back at the first one (set event_only on the sensor to stop the warnings); otherwise check its integration"),
  open: $t("{l} is open: it will be bypassed if you arm now"),
  no_ping: $t("{z}: Vigie has no address to ping this camera, so its loss can't be noticed (tampering): set its host (or ping: false for a camera that sleeps)"),
  ping_failing: $t("Vigie can't send pings: a camera's loss can't be noticed (see Home Assistant's log)"),
  no_check: $t("{z}: no sensor starts the camera's person check: the camera only records"),
  zone_silent: $t("{z}: no siren here (the others still ring)"),
  no_main_door: $t("No main door: every contact sets the alarm off at once, there is never a countdown"),
  no_sirens: $t("No siren anywhere: the alarm can't be heard"),
  night_silent: $t("No zone rings at night (every zone has night: silent or off)"),
  no_residents: $t("No residents: Vigie never arms or disarms by itself"),
  duress_residents_only: $t("A silent call for help only tells the residents who are out: with everyone home, nobody"),
  no_internet_ping: $t("Nothing says whether the internet works (internet): a cut line can't be noticed"),
  quiet_visit: $t("A visit is going on: nothing sets the alarm off"),
  frigate_no_frigate: $t("{z}: camera.frigate is set, but Frigate's integration isn't loaded (or doesn't have this camera's Frigate): no footage"),
  frigate_not_frigate: $t("{z}: camera.frigate is set without a camera name, and the image entity isn't Frigate's: set frigate.camera"),
  hazard_untold: $t("{l}: nobody is notified {s} (hazards › notify)"),
  hazard_unused: $t("{l}: no detector uses this hazard (a zone's detectors)"),
  battery: $t("{e}: battery at {v} %"),
  battery_low: $t("{e}: low battery"),
  case_open: $t("{e}: its case is open (its tamper switch says so)"),
  unheard: $t("{e}: no sign of it for {v} days (its battery, its network?)"),
  still: $t("{e}: nothing it reports has changed for {v} days. Try it: it may be dead"),
  siren_untested: $t("{e}: its full alarm was never tested (Tests › Can I hear it?)"),
  frigate_no_url: $t("{z}: Vigie doesn't know Frigate's address (frigate.url): no still images from its footage, no detections, no missing footage"),
  frigate_other_url: $t("{z}: there are several Frigates, and frigate.url isn't this camera's (frigate.instance says whose it is)"),
  clips_kept: $t("{z}: nobody deletes the clips the camera puts in {l}. Choose in its recordings: files: move (Vigie takes the new ones, and deletes them) or files: copy (you clean them up)"),
  frigate_which_frigate: $t("{z}: camera.frigate names a camera, but there are several Frigates and the image entity isn't one of theirs"),
};
// What the configuration lacks: in the Overview only. The others are wrong now, in both tabs (monitor.js nowHtml).
const LACKS = new Set(["no_ping", "no_check", "zone_silent", "no_main_door", "no_sirens", "night_silent", "no_residents", "duress_residents_only",
  "no_internet_ping", "frigate_not_frigate", "frigate_which_frigate", "frigate_no_url", "frigate_other_url", "clips_kept", "hazard_untold", "hazard_unused", "siren_untested"]);
function issueText(i) {
  const zoneName = (k) => SETUP.zones.find((z) => z.key === k)?.name || k;
  return (i.entity && i.zone ? `<a class="zlink" data-zone="${esc(i.zone)}">${esc(zoneName(i.zone))}</a> · ` : "") + esc(ISSUE[i.code] || i.code)
    .replace("{e}", i.entity ? entityName({ entity: i.entity, state: i.code === "missing" ? "missing" : i.code.startsWith("unavailable") ? "unavailable" : "" }, i.label || haName(i.entity)) : "")
    .replace("{v}", esc(i.value ?? ""))
    .replace("{z}", `<a class="zlink" data-zone="${esc(i.zone || "")}">${esc(zoneName(i.zone))}</a>`)
    .replace("{l}", esc(i.label || ""))
    .replace("{s}", { home: $t("when someone is home"), night: $t("at night"), away: $t("when nobody is home") }[i.situation] || "");
}
function renderHealth(issues) {
  setupPut("setup-health", `<div class="card">${nowHtml()}</div>`);
  const lacks = issues.filter((i) => LACKS.has(i.code)).map((i) => [i.level === "info" ? "info" : "warn", issueText(i)]);
  setupPut("setup-lacks", lacks.length ? `<div class="card"><h3>${$t("What the configuration lacks")}</h3>${issueList(lacks)}</div>` : "");
}
document.addEventListener("click", (ev) => {
  const a = ev.target.closest?.("a.zlink[data-zone]");
  if (a) showTab("overview");
  if (a) document.querySelector(`.zcard[data-zone="${CSS.escape(a.dataset.zone)}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
});

function renderHouse(h) {
  const zn = (k) => esc(SETUP.zones.find((z) => z.key === k)?.name || k);
  const chip = (icon, title, body, tip = "", go = "") => `<div class="hchip">${ic(icon)}`
    + `<div class="grow"${tip ? ` data-tip="${esc(tip)}"` : ""}><span class="muted small">${title}</span><div>${body}</div></div>${go ? setupGo(go, $t`${title}: its settings`) : ""}</div>`;
  const res = h.residents.length ? h.residents.map((r) => `${stateDot({ state: r.home ? "home" : "" })} ${entityName(r)}`).join(" · ") : `<span class="muted">${$t("none")}</span>`;
  const ex = h.delays.exit;
  // WhatsApp's chats by name (from the last connection check), else their counts
  const waSetup = (w) => w.chats ? w.chats.map((c) => `<div class="small">${ic(c.kind === "alert" ? "bullhorn" : c.kind === "test" ? "account" : "door")} ${waChatName(c)}</div>`).join("")
    : ` · WhatsApp : ${$n(w.alert, "# alert group", "# alert groups")}`;
  const chips = [
    chip("account", $t("Residents"), res, $t`When the last one leaves for ${secs(h.leave_after)}: armed away. The first one back disarms.`, "access"),
    chip("timer-sand", $t("Delays"), $t`exit ${secs(ex.away ?? 0)} · entry ${secs(h.delays.entry)}${h.delays.entry_home_and_night !== h.delays.entry ? $t` (home and night ${secs(h.delays.entry_home_and_night)})` : ""} · alarm ${secs(h.delays.trigger_time)}`,
      $t`Exit delay: away ${secs(ex.away ?? 0)}, vacation ${secs(ex.vacation ?? 0)}, night ${secs(ex.night ?? 0)}, home ${secs(ex.home ?? 0)}.`, "alarm"),
    chip("weather-night", $t("Night"), h.night.at ? `${esc(h.night.at)} → ${esc(h.night.wake_at || "?")}` : `<span class="muted">${$t("by hand")}</span>`,
      $t`Night mode arms at this time if someone's home, and disarms in the morning. ${h.night.zone ? $t`Messages in ${SETUP.zones.find((z) => z.key === h.night.zone)?.name || h.night.zone}` : $t("No night messages (no night zone): only the phone notifications")}; the night alarm rings ${secs(h.night.sirens_for)}, in the zones with night: full, once.`, "night"),
    chip("door", $t("Entry"), zn(h.entry_zone), $t("Its speakers greet whoever came in and its sirens chime during the countdown."), "entry"),
    h.garden ? chip("tree", $t("Garden"), `${zn(h.garden.zone)}${h.garden.light ? ` · ${entityName(h.garden.light)}` : ""}`,
      $t`A person confirmed there while armed: a spoken warning, the alarm sound after ${secs(h.garden.level2_after)}, the full alarm after ${secs(h.garden.alarm_after)}.`, "garden") : chip("tree", $t("Garden"), `<span class="muted">${$t("no garden watch")}</span>`, "", "garden"),
    chip("brain", $t("Vision model"), h.vision ? `${esc(h.vision.provider)} · ${esc(h.vision.fast[0] || "?")} / ${esc(h.vision.strong[0] || "?")}` : `<span class="muted">${$t("none: sensors trust or record")}</span>`,
      h.vision ? $t`Fast (first opinion): ${h.vision.fast.join(", ")}. Strong (double checks, alarm checks, summaries): ${h.vision.strong.join(", ")}.` : "",
      h.vision?.provider === "openai" ? "openai" : "gemini"),
    chip("web-off", $t("Without internet"), !h.offline ? `<span class="muted">${$t("detections are only recorded")}</span>`
      : h.offline.joint ? `${$t`${h.offline.joint.detections} detections in ${secs(h.offline.joint.within)}`}${h.offline.joint.zones > 1 ? `, ${$n(h.offline.joint.zones, "# zone", "# zones")}` : ""} → ${$t("countdown")}` : $t("each sensor's own rule"),
      $t("Armed away, the internet down: the vision model can't check, so person detections start the countdown when there are enough of them, all sensors together (the joint rule) or one sensor by its own rule. Needs an internet ping."), "offline"),
    chip("bell-ring-outline", $t("Notifications"), `${$n(h.notify, "# phone target", "# phone targets")}${h.whatsapp ? waSetup(h.whatsapp) : ""}`,
      h.whatsapp ? `WhatsApp : ${$n(h.whatsapp.alert, "# alert group", "# alert groups")}, ${$n(h.whatsapp.visitor, "# visitor chat", "# visitor chats")}${h.whatsapp.test ? $t(", a test chat") : ""}.` : "", "notify"),
    chip("cloud-upload-outline", $t("Off-site copies"), h.drive ? "Google Drive" : `<span class="muted">${$t("none")}</span>`, $t("During an incident or a visit, the capture goes to Drive."), "drive"),
    chip("lock", $t("Codes"), h.codes.map((c) => esc(c.name) + (c.google ? " (Google)" : c.visitor ? $t(" (visitor)") : "")).join(", ") || `<span class="muted">${$t("none")}</span>`,
      $t("A resident's code disarms; a visitor's starts a visit; Google's only works through Google Assistant."), "access"),
    chip("smoke-detector-variant", $t("Smoke & leaks"), h.hazards.filter((x) => x.detectors).map((x) => `${esc(x.name)} (${x.detectors})`
      + x.shut_off.map((e) => ` ${stateDot(e)} ${entityName(e)}`).join("")).join(" · ") || `<span class="muted">${$t("no detector")}</span>`,
      $t("They warn in every alarm state, disarmed included. In brackets, how many detectors; then what Vigie shuts off."), "hazards"),
    chip("beach", $t("Presence simulation"), h.vacation.length ? h.vacation.map(esc).join(", ") : `<span class="muted">${$t("none")}</span>`,
      h.vacation.length ? $t("Scenarios run while on vacation.") : "", "vacation"),
  ];
  setupPut("setup-house", `<div class="house">${chips.join("")}</div>`);
}

const NIGHT_WORDS = { full: $t("Night: sirens and checks"), silent: $t("Night: checks, no siren"), off: $t("Night: off (someone sleeps here)") };
const ROLE_WORDS = { entry: ["door", $t("Entry")], night: ["weather-night", $t("Night messages")], garden: ["tree", $t("Garden watch")] };
const SIREN_KIND = { zigbee: $t("Zigbee siren"), siren: $t("siren"), speaker: $t("speaker: alarm sound") };
const SENSOR_CHECK = { ai: $t("AI check"), trust: $t("trusted"), record: $t("record"), "": "" };
// What a detector's hazard does in this mode: when the voice and the sirens start
const hazardFx = (w) => w.voice == null && w.sirens == null ? `<span class="pill sm fx">${$t("Notification only")}</span>`
  : `<span class="pill sm fx ${w.sirens != null ? "bad" : "warn"}">${[w.voice != null ? `${$t("voice")} ${w.voice ? $t`after ${secs(w.voice)}` : $t("at once")}` : "",
    w.sirens != null ? `${$t("sirens")} ${w.sirens ? $t`after ${secs(w.sirens)}` : $t("at once")}` : ""].filter(Boolean).join(" · ")}</span>`;
function zoneCard(z, mode) {
  const rows = (title, icon, items) => items.length ? `<div class="zsec"><div class="zsec-h muted small">${ic(icon)} ${title}</div>${items.join("")}</div>` : "";
  const row = (x, name, tags, fx) => `<div class="zrow">${stateDot(x, tags.includes("contact") ? "contact" : "")}<span class="zname">${name}</span>${tags.filter((t) => t !== "contact").map((t) => `<span class="tag">${t}</span>`).join("")}<span class="zfx">${fx}</span></div>`;
  const cam = z.camera;
  const camFx = [cam?.alarm ? `<span class="tag">${$t("AI during an alarm")}</span>` : "",
    cam?.capture ? `<span class="tag">${$t("capture")}</span>` : ""].join("");  // the configuration's flags
  const camRows = !cam ? [] : [
    row(cam, entityName(cam), [], camFx),
    cam.fallback ? row(cam.fallback, entityName(cam.fallback), [$t("backup image")], "") : "",
    cam.ping ? row(cam.ping, entityName(cam.ping), ["ping"], "")
      : cam.pinged ? row({ state: cam.pinged.state === "off" ? "missing" : cam.pinged.state }, esc(cam.pinged.host), ["ping"], "") : "",
    cam.signal ? row(null, entityName(cam.signal), [$t("signal")], esc(`${cam.signal.state} dBm`)) : "",
    cam.privacy ? row(cam.privacy, entityName(cam.privacy), [$t("privacy")], `<span class="pill sm fx">${cam.privacy.state === "on" ? $t("private now") : $t("open now")}</span>`) : "",
  ].filter(Boolean);
  const contactFx = (c) => effectPill(c.effects[mode], c.effects[mode] === "countdown" ? ` ${secs(mode === "night" || mode === "home" ? SETUP.house.delays.entry_home_and_night : SETUP.house.delays.entry)}` : "");
  const edit = setupGo(`zones.${z.key}`, $t("Edit this zone in Settings"));
  return `<div class="card zcard" data-zone="${esc(z.key)}">
    <h3>${ic(z.icon) || ic("home")} ${esc(z.name)}<span class="grow"></span>
      ${z.roles.map((r) => `<span class="pill sm info">${ic(ROLE_WORDS[r][0])} ${ROLE_WORDS[r][1]}</span>`).join("")}${edit}</h3>
    <div class="muted small znight">${esc(NIGHT_WORDS[z.night] || z.night)}${z.area !== z.key ? ` · ${$t`area ${esc(z.area)}`}` : ""}</div>
    ${rows($t("Camera"), "cctv", camRows)}
    ${rows($t("Doors & windows"), "door", z.contacts.map((c) => row(c, entityName(c, c.label), [...(c.main ? [$t("main door")] : []), "contact"], healthTag(c.health) + contactFx(c))))}
    ${rows($t("Presence sensors"), "walk", z.sensors.map((s) => row(s, entityName(s), [$t(s.kind), SENSOR_CHECK[s.check], mode === "away" && offlineWords(s.offline)].filter(Boolean), healthTag(s.health) + effectPill(s.effects[mode]))))}
    ${rows($t("Smoke & leaks"), "smoke-detector-variant", z.detectors.map((d) => row(d, entityName(d, d.label), [esc(d.hazard)], healthTag(d.health) + hazardFx(d.warn[mode]))))}
    ${rows($t("Sirens"), "alarm-light", z.sirens.map((s) => row(s, entityName(s), [SIREN_KIND[s.kind] || s.kind], healthTag(s.health) + effectPill(s.effects[mode]))))}
    ${rows($t("Speakers"), "account-voice", z.speakers.map((s) => row(s, entityName(s), [`${Math.round(s.volume * 100)} %`], "")))}
    ${!cam && !z.contacts.length && !z.sensors.length && !z.detectors.length && !z.sirens.length && !z.speakers.length ? `<div class="muted small">${$t("Nothing in this zone.")}</div>` : ""}
  </div>`;
}
function renderSetup() {
  if (!SETUP) return;
  const st = S?.alarm?.state;  // until a mode is picked: the alarm's own, away when disarmed
  const mode = setupMode || (st === "armed_night" ? "night" : st === "armed_home" ? "home" : st === "pending" ? "countdown" : "away");
  document.querySelectorAll("#setup-mode [data-mode]").forEach((b) => b.setAttribute("aria-checked", b.dataset.mode === mode));
  $("setup-mode-help").textContent = MODE_HELP[mode]();
  renderHealth(SETUP.issues);
  renderHouse(SETUP.house);
  setupPut("setup-saved", SETUP.saved ? `<div class="card cfg-saved small">${ic("timer-sand")} ${$t`Showing the saved configuration (revision ${SETUP.saved}): Vigie doesn't run it yet.`} <button data-apply="1">${ic("check")} ${$t("Apply now")}</button></div>` : "");
  const add = `<button class="card zadd" data-goto="zones.+">${ic("plus")} ${$t("Add a zone")}</button>`;
  setupPut("setup-zones", SETUP.zones.map((z) => zoneCard(z, mode)).join("") + add);
  keepTip();
}
document.querySelectorAll("#setup-mode [data-mode]").forEach((b) => b.onclick = () => { setupMode = b.dataset.mode; renderSetup(); });

// ---- Links to Settings
const setupGo = (path, tip) => `<button class="setup-go" data-goto="${esc(path)}" data-tip="${esc(tip)}">${ic("cog")}</button>`;
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest?.("#setup-zones [data-goto], #setup-house [data-goto], #setup-saved button");
  if (!t) return;
  ev.stopPropagation();
  if (t.dataset.goto) cfgGoto(t.dataset.goto);
  else if (t.dataset.apply) cfgApply();
});
if (VIEW === "tools") showTab(location.hash.slice(1));
