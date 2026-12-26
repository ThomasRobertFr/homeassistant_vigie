// ---- Vigie tools: the tabs (Overview, Settings, Monitoring, Tests; the URL's #hash keeps the choice, any other
// opens the Overview), and the Overview tab: the configuration as the house it describes (vigie_alarm/setup, core/setup.py), with live states, what each part
// does in the chosen mode, and the problems seen now. The page only puts words on core/setup.py's codes
// (EFFECT, ISSUE: test_setup checks every code has one); what each part does comes from the engine itself.
// Each card's ⚙ opens what it shows in Settings (cfgGoto: a section, a zone); Add a zone, the zones' new key.
// While a saved change waits for a restart, the cards show the saved configuration (`saved`).
const TABS = ["overview", "settings", "monitor", "tests"];
function showTab(tab) {
  if (!TABS.includes(tab)) tab = "overview";
  document.querySelectorAll("[data-pane]").forEach((el) => { el.hidden = el.dataset.pane !== tab; });
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === tab));
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", "#" + tab);
  if (tab === "overview") loadSetup();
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
  try { SETUP = await ws({ type: "vigie_alarm/setup" }); renderSetup(); }
  catch (e) { setupPut("setup-zones", `<span class="err">${esc(errText(e))}</span>`); }
  finally { setupLoading = false; }
}
// Live states: refreshed every 5 s while the tab shows (and a vigie_alarm_event triggers the main poll, not this).
setInterval(() => { if (VIEW === "tools" && !document.hidden && !document.querySelector('[data-pane="overview"]').hidden) loadSetup(); }, 5000);

const secs = (s) => s >= 120 && s % 60 === 0 ? `${s / 60} min` : `${s} s`;
const MODE_HELP = {
  away: () => "Armed away or vacation, nobody home: what each part sets off. Once the alarm goes off, any opening, "
    + "person or light switched on keeps the sirens going.",
  countdown: () => {
    const d = SETUP.house.delays;
    return `Away, a main door opened: ${secs(d.entry)} to disarm`
      + (d.warnings.length ? `, with spoken warnings ${d.warnings.map(secs).join(", ")} before the end` : "") + ". What else does meanwhile.";
  },
  home: () => `Armed by hand while you are in and awake: every door and window starts the countdown, nobody indoors nor in the garden `
    + `sets anything off. The alarm rings ${secs(SETUP.house.night.sirens_for)}, once, in every zone.`,
  night: () => {
    const n = SETUP.house.night, zn = (k) => SETUP.zones.find((z) => z.key === k)?.name || k;
    return "Someone sleeps here. If the alarm goes off: "
      + (n.ringing.length ? `sirens for ${secs(n.sirens_for)} in ${n.ringing.map(zn).join(", ")}, once` : "no siren rings")
      + (n.zone ? `, and a message in ${zn(n.zone)}.` : ", and no message (no night zone set).");
  },
};
// [words, colour] per effect code (core/setup.py EFFECTS)
const EFFECT = {
  countdown: ["Countdown", "warn"],
  alarm: ["Alarm at once", "bad"],
  none: ["Nothing new", "quiet"],
  check: ["Vision model checks", "info"],
  check_garden: ["Vision model checks → garden watch", "info"],
  believed: ["Believed, no model check", "warn"],
  record: ["Pictures + notification", ""],
  pictures: ["Pictures only", ""],
  trace: ["Timeline mark", "quiet"],
  rings: ["Rings", "bad"],
  silent: ["Silent", "quiet"],
  chime: ["Chimes", "warn"],
};
// A sensor's rule while the internet is down (core/setup.py's _offline), in the away mode
function offlineWords(o) {
  if (!o) return "";
  if (o.mode === "record") return "no internet: recorded only";
  const n = o.mode === "trust" ? 1 : o.detections, held = o.mode === "rule" && o.on_for ? ` of ${secs(o.on_for)} or more` : "";
  const what = n > 1 ? `${n} detections${held} in ${secs(o.within)}` : `1 detection${held}`;
  return `no internet: ${what} → ${o.garden ? "garden warning" : "countdown"}${o.joint ? ", or the joint rule" : ""}`;
}
const effectPill = (code, extra = "") => {
  const [w, c] = EFFECT[code] || [code, ""];
  return `<span class="pill sm fx ${c}">${esc(w)}${extra}</span>`;
};
const STATE_WORDS = { on: "on", off: "off", home: "home", not_home: "away", unavailable: "unavailable", missing: "not found", unknown: "unknown" };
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
  const st = STATE_WORDS[x.state] || x.state;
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
  missing: "{e} doesn't exist in Home Assistant",
  unavailable: "{e} is unavailable",
  unavailable_private: "{e} is unavailable (its camera is in privacy mode)",
  unavailable_since_start: "{e} is unavailable since Home Assistant started: if it only reports detections (some cameras do), it comes back at the first one (set event_only on the sensor to stop the warnings); otherwise check its integration",
  open: "{l} is open: it will be bypassed if you arm now",
  no_ping: "{z}: Vigie doesn't know the camera's address, so its loss can't be noticed (tampering): set its host",
  ping_failing: "Vigie can't send pings: a camera's loss can't be noticed (see Home Assistant's log)",
  no_check: "{z}: no sensor starts the camera's person check: the camera only records",
  zone_silent: "{z}: no siren here (the others still ring)",
  no_main_door: "No main door: every contact sets the alarm off at once, there is never a countdown",
  no_sirens: "No siren anywhere: the alarm can't be heard",
  night_silent: "No zone rings at night (every zone has night: check or off)",
  no_residents: "No residents: Vigie never arms or disarms by itself",
  no_internet_ping: "No internet ping: a cut line can't be noticed",
  sounds_off: "Sounds are off: the sirens won't play (Settings › Modes)",
  quiet_silent: "The silent alarm is on (Settings › Modes)",
  quiet_visit: "Visitor mode is on: nothing sets the alarm off",
  frigate_no_frigate: "{z}: camera.frigate is set, but Frigate's integration isn't loaded (or doesn't have this camera's Frigate): no footage",
  frigate_not_frigate: "{z}: camera.frigate is set without a camera name, and the image entity isn't Frigate's: set frigate.camera",
  hazard_untold: "{l}: nobody is notified {s} (hazards › notify)",
  hazard_unused: "{l}: no detector uses this hazard (a zone's detectors)",
  frigate_which_frigate: "{z}: camera.frigate names a camera, but there are several Frigates and the image entity isn't one of theirs",
};
const ISSUE_IC = { error: "alert-outline", warn: "alert-outline", info: "help-circle-outline" };
function renderHealth(issues) {
  const n = (lvl) => issues.filter((i) => i.level === lvl).length;
  const zoneName = (k) => SETUP.zones.find((z) => z.key === k)?.name || k;
  const text = (i) => (i.entity && i.zone ? `<a class="zlink" data-zone="${esc(i.zone)}">${esc(zoneName(i.zone))}</a> · ` : "") + esc(ISSUE[i.code] || i.code)
    .replace("{e}", i.entity ? entityName({ entity: i.entity, state: i.code === "missing" ? "missing" : "unavailable" }, haName(i.entity)) : "")
    .replace("{z}", `<a class="zlink" data-zone="${esc(i.zone || "")}">${esc(zoneName(i.zone))}</a>`)
    .replace("{l}", esc(i.label || ""))
    .replace("{s}", { home: "when someone is home", night: "at night", away: "when nobody is home" }[i.situation] || "");
  const head = n("error") ? [`${n("error")} problem${n("error") > 1 ? "s" : ""}`, "bad"]
    : n("warn") ? [`${n("warn")} warning${n("warn") > 1 ? "s" : ""}`, "warn"] : ["Ready", "ok"];
  setupPut("setup-health", `<div class="card health h-${head[1]}">
    <h3>${ic(head[1] === "ok" ? "check-circle-outline" : "alert-outline")} ${head[0]}
      <span class="muted small">${issues.length ? `${n("info")} note${n("info") === 1 ? "" : "s"}` : "every entity found, nothing to report"}</span></h3>
    ${issues.length ? `<ul class="issues">${issues.map((i) => `<li class="lv-${i.level}">${ic(ISSUE_IC[i.level])}<span>${text(i)}</span></li>`).join("")}</ul>` : ""}</div>`);
}
document.addEventListener("click", (ev) => {
  const a = ev.target.closest?.("a.zlink[data-zone]");
  if (a) document.querySelector(`.zcard[data-zone="${CSS.escape(a.dataset.zone)}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
});

function renderHouse(h) {
  const zn = (k) => esc(SETUP.zones.find((z) => z.key === k)?.name || k);
  const chip = (icon, title, body, tip = "", go = "") => `<div class="hchip">${ic(icon)}`
    + `<div class="grow"${tip ? ` data-tip="${esc(tip)}"` : ""}><span class="muted small">${title}</span><div>${body}</div></div>${go ? setupGo(go, `${title}: its settings`) : ""}</div>`;
  const res = h.residents.length ? h.residents.map((r) => `${stateDot({ state: r.home ? "home" : "" })} ${entityName(r)}`).join(" · ") : `<span class="muted">none</span>`;
  const ex = h.delays.exit;
  // WhatsApp's chats by name (from the last connection check), else their counts
  const waSetup = (w) => w.chats ? w.chats.map((c) => `<div class="small">${ic(c.kind === "alert" ? "bullhorn" : c.kind === "test" ? "account" : "door")} ${waChatName(c)}</div>`).join("")
    : ` · WhatsApp ${w.alert} group${w.alert === 1 ? "" : "s"}`;
  const chips = [
    chip("account", "Residents", res, `When the last one leaves for ${secs(h.leave_after)}: armed away. The first one back disarms.`, "arming"),
    chip("timer-sand", "Delays", `exit ${secs(ex.away ?? 0)} · entry ${secs(h.delays.entry)}${h.delays.entry_night !== h.delays.entry ? ` (night ${secs(h.delays.entry_night)})` : ""} · alarm ${secs(h.delays.trigger_time)}`,
      `Exit delay: away ${secs(ex.away ?? 0)}, vacation ${secs(ex.vacation ?? 0)}, night ${secs(ex.night ?? 0)}, home ${secs(ex.home ?? 0)}.`, "alarm"),
    chip("weather-night", "Night", h.night.at ? `${esc(h.night.at)} → ${esc(h.night.wake_at || "?")}` : `<span class="muted">by hand</span>`,
      `Night mode arms at this time if someone's home, and disarms in the morning. ${h.night.zone ? `Messages in ${SETUP.zones.find((z) => z.key === h.night.zone)?.name || h.night.zone}` : "No night messages (no night zone): only the phone notifications"}; the night alarm rings ${secs(h.night.sirens_for)}, in the zones with night: full, once.`, "night"),
    chip("door", "Entry", zn(h.entry_zone), "Its speakers greet whoever came in and its sirens chime during the countdown.", "entry"),
    h.garden ? chip("tree", "Garden", `${zn(h.garden.zone)}${h.garden.light ? ` · ${entityName(h.garden.light)}` : ""}`,
      `A person confirmed there while armed: a spoken warning, the alarm sound after ${secs(h.garden.level2_after)}, the full alarm after ${secs(h.garden.alarm_after)}.`, "garden") : chip("tree", "Garden", `<span class="muted">no garden watch</span>`, "", "garden"),
    chip("brain", "Vision model", h.vision ? `${esc(h.vision.provider)} · ${esc(h.vision.fast[0] || "?")} / ${esc(h.vision.strong[0] || "?")}` : `<span class="muted">none: sensors trust or record</span>`,
      h.vision ? `Fast (first opinion): ${h.vision.fast.join(", ")}. Strong (double checks, alarm checks, summaries): ${h.vision.strong.join(", ")}.` : "",
      h.vision?.provider === "openai" ? "openai" : "gemini"),
    chip("web-off", "Without internet", !h.offline ? `<span class="muted">detections are only recorded</span>`
      : h.offline.joint ? `${h.offline.joint.detections} detections in ${secs(h.offline.joint.within)}${h.offline.joint.zones > 1 ? `, ${h.offline.joint.zones} zones` : ""} → countdown` : "each sensor's own rule",
      "Armed away, the internet down: the vision model can't check, so person detections start the countdown when there are enough of them, all sensors together (the joint rule) or one sensor by its own rule. Needs an internet ping.", "offline"),
    chip("bell-ring-outline", "Notifications", `${h.notify} phone target${h.notify > 1 ? "s" : ""}${h.whatsapp ? waSetup(h.whatsapp) : ""}`,
      h.whatsapp ? `WhatsApp: ${h.whatsapp.alert} alert group(s), ${h.whatsapp.visitor} visitor chat(s)${h.whatsapp.test ? ", a test chat" : ""}.` : "", "notify"),
    chip("cloud-upload-outline", "Off-site copies", h.drive ? "Google Drive" : `<span class="muted">none</span>`, "During an incident or a visit, the capture goes to Drive.", "drive"),
    chip("lock", "Codes", h.codes.map((c) => esc(c.name) + (c.google ? " (Google)" : c.visitor ? " (visitor)" : "")).join(", ") || `<span class="muted">none</span>`,
      "A resident's code disarms; a visitor's starts a visit; Google's only works through Google Assistant.", "alarm.codes"),
    chip("smoke-detector-variant", "Smoke & leaks", h.hazards.filter((x) => x.detectors).map((x) => `${esc(x.name)} (${x.detectors})`
      + x.shut_off.map((e) => ` ${stateDot(e)} ${entityName(e)}`).join("")).join(" · ") || `<span class="muted">no detector</span>`,
      "They warn in every alarm state, disarmed included. In brackets, how many detectors; then what Vigie shuts off.", "hazards"),
    chip("beach", "Presence simulation", h.vacation.length ? h.vacation.map(esc).join(", ") : `<span class="muted">none</span>`,
      h.vacation.length ? "Scenarios run while on vacation." : "", "vacation"),
  ];
  setupPut("setup-house", `<div class="house">${chips.join("")}</div>`);
}

const NIGHT_WORDS = { full: "Night: sirens and checks", check: "Night: checks only", off: "Night: off (someone sleeps here)" };
const ROLE_WORDS = { entry: ["door", "Entry"], night: ["weather-night", "Night messages"], garden: ["tree", "Garden watch"] };
const SIREN_KIND = { zigbee: "Zigbee siren", siren: "siren", speaker: "speaker: alarm sound" };
const SENSOR_CHECK = { llm: "model check", trust: "trusted", record: "record", "": "" };
// What a detector's hazard does in this mode: when the voice and the sirens start
const hazardFx = (w) => w.voice == null && w.sirens == null ? `<span class="pill sm fx">Notification only</span>`
  : `<span class="pill sm fx ${w.sirens != null ? "bad" : "warn"}">${[w.voice != null ? `voice ${w.voice ? secs(w.voice) : "at once"}` : "",
    w.sirens != null ? `sirens ${w.sirens ? secs(w.sirens) : "at once"}` : ""].filter(Boolean).join(" · ")}</span>`;
function zoneCard(z, mode) {
  const rows = (title, icon, items) => items.length ? `<div class="zsec"><div class="zsec-h muted small">${ic(icon)} ${title}</div>${items.join("")}</div>` : "";
  const row = (x, name, tags, fx) => `<div class="zrow">${stateDot(x, tags.includes("contact") ? "contact" : "")}<span class="zname">${name}</span>${tags.filter((t) => t !== "contact").map((t) => `<span class="tag">${t}</span>`).join("")}<span class="grow"></span>${fx}</div>`;
  const cam = z.camera;
  const camFx = [cam?.check ? `<span class="tag">checks</span>` : "", cam?.summary ? `<span class="tag">summaries</span>` : "",
    cam?.capture ? `<span class="tag">capture</span>` : ""].join("");  // the configuration's flags
  const camRows = !cam ? [] : [
    row(cam, entityName(cam), [], camFx),
    cam.fallback ? row(cam.fallback, entityName(cam.fallback), ["backup image"], "") : "",
    cam.ping ? row(cam.ping, entityName(cam.ping), ["ping"], "")
      : cam.pinged ? row({ state: cam.pinged.state === "off" ? "missing" : cam.pinged.state }, esc(cam.pinged.host), ["ping"], "") : "",
    cam.signal ? row(null, entityName(cam.signal), ["signal"], esc(`${cam.signal.state} dBm`)) : "",
    cam.privacy ? row(cam.privacy, entityName(cam.privacy), ["privacy"], `<span class="pill sm fx">${cam.privacy.state === "on" ? "private now" : "open now"}</span>`) : "",
  ].filter(Boolean);
  const contactFx = (c) => effectPill(c.effects[mode], c.effects[mode] === "countdown" ? ` ${secs(mode === "night" || mode === "home" ? SETUP.house.delays.entry_night : SETUP.house.delays.entry)}` : "");
  const edit = setupGo(`zones.${z.key}`, "Edit this zone in Settings");
  return `<div class="card zcard" data-zone="${esc(z.key)}">
    <h3>${ic(z.icon) || ic("home")} ${esc(z.name)}<span class="grow"></span>
      ${z.roles.map((r) => `<span class="pill sm info">${ic(ROLE_WORDS[r][0])} ${ROLE_WORDS[r][1]}</span>`).join("")}${edit}</h3>
    <div class="muted small znight">${esc(NIGHT_WORDS[z.night] || z.night)}${z.area !== z.key ? ` · area ${esc(z.area)}` : ""}</div>
    ${rows("Camera", "cctv", camRows)}
    ${rows("Doors & windows", "door", z.contacts.map((c) => row(c, entityName(c, c.label), [...(c.main ? ["main door"] : []), "contact"], contactFx(c))))}
    ${rows("Presence sensors", "walk", z.sensors.map((s) => row(s, entityName(s), [s.kind, SENSOR_CHECK[s.check], mode === "away" && offlineWords(s.offline)].filter(Boolean), effectPill(s.effects[mode]))))}
    ${rows("Smoke & leaks", "smoke-detector-variant", z.detectors.map((d) => row(d, entityName(d, d.label), [esc(d.hazard)], hazardFx(d.warn[mode]))))}
    ${rows("Sirens", "alarm-light", z.sirens.map((s) => row(s, entityName(s), [SIREN_KIND[s.kind] || s.kind], effectPill(s.effects[mode]))))}
    ${rows("Speakers", "account-voice", z.speakers.map((s) => row(s, entityName(s), [`${Math.round(s.volume * 100)} %`], "")))}
    ${!cam && !z.contacts.length && !z.sensors.length && !z.detectors.length && !z.sirens.length && !z.speakers.length ? `<div class="muted small">Nothing in this zone.</div>` : ""}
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
  setupPut("setup-saved", SETUP.saved ? `<div class="card cfg-saved small">${ic("timer-sand")} Showing the saved configuration `
    + `(revision ${SETUP.saved}): Vigie runs it after the next restart. <button data-zone-restart="1">${ic("restart")} Restart Home Assistant</button></div>` : "");
  const add = `<button class="card zadd" data-goto="zones.+">${ic("plus")} Add a zone</button>`;
  setupPut("setup-zones", SETUP.zones.map((z) => zoneCard(z, mode)).join("") + add);
  keepTip();
}
document.querySelectorAll("#setup-mode [data-mode]").forEach((b) => b.onclick = () => { setupMode = b.dataset.mode; renderSetup(); });

// ---- Links to Settings
const setupGo = (path, tip) => `<button class="setup-go" data-goto="${esc(path)}" data-tip="${esc(tip)}">${ic("cog")}</button>`;
document.addEventListener("click", (ev) => {
  const t = ev.target.closest?.("#setup-zones [data-goto], #setup-house [data-goto], #setup-saved button");
  if (!t) return;
  ev.stopPropagation();
  if (t.dataset.goto) cfgGoto(t.dataset.goto);
  else if (t.dataset.zoneRestart && confirm("Restart Home Assistant now? The alarm is back in its state once it has restarted.")) {
    run("Restarting Home Assistant", () => haSvc("homeassistant", "restart"), { cuts: true });
  }
});
if (VIEW === "tools") showTab(location.hash.slice(1));
