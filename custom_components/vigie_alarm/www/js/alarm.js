// ---- The alarm at hand, on both pages: what needs someone now, in bands under the top bar, and the keypad.
// - The bands (renderBands, at each poll): a fire or a leak while a detector is on ("I've seen it" while the house is being
//   warned); the exit delay, the countdown, the alarm, a test alarm, someone in the garden. Nothing while all is calm. What
//   goes on is said here only, the top bar keeps the house's standing state: the alarm's pill goes while a band says its state.
// - The keypad: a click on that pill, or a band's button. It is the dashboards' own (cards/vigie-alarm-cards.js,
//   vigie-alarm-keypad-plain: its rules, its refusals), loaded the first time beside the page, on the frontend's `hass`.
//   It closes when the alarm changes state, but for a countdown or the alarm.
// - Under the keys while armed: "Start a visit" (someone expected), "End the visit" during one.
const ALARM_ENTITY = "alarm_control_panel.vigie";
const ARM_SERVICES = { armed_home: "alarm_arm_home", armed_night: "alarm_arm_night", armed_away: "alarm_arm_away", armed_vacation: "alarm_arm_vacation" };
let bandsHtml = "", bandTexts = [];
function bandsPut(bands) {  // [a band's html, its text]: the buttons stay the same while only the texts change, or a click would be lost to a redraw
  const html = bands.map(([h], i) => h.replace("<p>", `<div class="t" id="band-${i}" data-tipid="band-${i}"></div>`)).join("");
  if (html !== bandsHtml) { $("bands").innerHTML = bandsHtml = html; bandTexts = []; }
  bands.forEach(([, text], i) => { if (text !== bandTexts[i]) $(`band-${i}`).innerHTML = bandTexts[i] = text; });
  tickLeft();
}
const bandFact = (icon, text, short) => `<span class="f">${icon ? `${ic(icon)} ` : ""}${short === undefined ? text : `<span class="l">${text}</span><span class="s">${short}</span>`}</span>`;  // `short`: on a phone
const sirensMuted = () => S.test_mode?.on && S.test_mode.noise !== "quiet";
const testNoise = () => ({ none: $t("Nothing sounds."), voice: $t("The voice only: the sirens are muted."), quiet: $t("Everything sounds, the cameras' alarm sound being the quiet one.") })[S.test_mode.noise];
function sirensFact(e) {  // what is heard, not only what the engine asks for: test mode holds it back
  if (!e.sirens_on) return bandFact("volume-off", $t("Sirens stopped"));
  if (sirensMuted()) return bandFact("volume-off", $t("Sirens muted"));
  if (!(e.sustain_until > Date.now() / 1000)) return bandFact("volume-high", $t("Sirens on"));  // at night: no time left known
  const left = leftLater(e.sustain_until);
  return bandFact("volume-high", $t`Sirens on, ${left} left`, left);
}
function incidentFacts(e) {  // what was lost, the last summary's likelihood
  const out = [], sm = S.summary;
  if (e.lost?.length) {
    const names = esc(e.lost.map(roomName).join(", "));
    out.push(bandFact("cctv-off", $t`Lost: ${names}`, names));
  }
  else if (e.strong_until > Date.now() / 1000) out.push(bandFact("alert-outline", $t("Tampering detected")));  // a siren, the internet, a camera back since
  if (sm && e.capture && sm.incident === e.capture) {
    const lk = `${Math.round((sm.likelihood || 0) * 100)}%`;
    out.push(bandFact("brain", $t`Burglary ${lk}`, lk));
  }
  return out;
}
function incidentTip(e) {  // the band's tooltip: the details
  const now = Date.now() / 1000, sm = S.summary;
  return [sm && e.capture && sm.incident === e.capture && sm.text, `${incidentName(e)} · ${e.incident}`,
    e.sustain_until > now && $t`Last human sign ${ago(e.last_sign)}`,
    e.strong_until > now && $t`A camera, a siren or the internet was lost during the alarm: the sirens go on until ${hhmmss(e.strong_until)} at least`,
    S.last_check && $t`Last camera check ${ago(S.last_check.t)}: ${checkText(S.last_check)}`,
    S.capture && captureText()].filter(Boolean).join("\n");
}
function renderBands(a, e) {  // true: the alarm's state is in a band
  const now = Date.now() / 1000;
  const btn = (act, icon, text) => `<button data-band="${act}">${ic(icon)} ${esc(text)}</button>`;
  const band = (cls, icon, title, facts, btns) => [`<div class="band ${cls}" role="${cls === "bad" ? "alert" : "group"}">${icon}<p>${btns}</div>`,
    `<b>${title}</b>${facts.length ? `<span class="fs">${facts.join("")}</span>` : ""}`];
  const out = (S.hazards || []).map((h) => band("bad", hazardIcon([h.key]), esc(h.name),
    [bandFact("", esc(h.labels.join(", "))), ...(h.warning ? [bandFact("volume-high", $t("The house is being warned"))] : [])],
    h.warning ? btn("seen", "eye-check", $t("I've seen it")) : ""));
  const st = a.state, left = a.delay ? leftLater(a.since + a.delay) : "", disarm = btn("open", "lock-open-variant", $t("Disarm"));
  const g = e.garden || {};
  if (S.drill) {  // the real alarm stays disarmed: its pill keeps saying so
    out.push(band("info", ic("alarm-light"), `${$t("TEST ALARM")} · ${leftLater(S.drill.until)}`,
      [bandFact("", $t("Not a real alarm")), sirensFact(e), ...incidentFacts(e)], btn("drill", "stop", $t("Stop"))));
  } else if (st === "arming") {
    const open = S.contacts.filter((c) => c.state === "on").map((c) => c.label);  // bypassed once armed
    out.push(band("warn", modeIcon(e.arm_mode), [`${ALARM.arming[0]} · ${esc(sessionName({ mode: e.arm_mode }))}`, left && $t`${left} to leave`].filter(Boolean).join(" · "),
      open.length ? [bandFact("door-open", $t`Open: ${esc(open.join(", "))}`)] : [],
      (ARM_SERVICES[e.arm_mode] ? btn("skip", "fast-forward", $t("Skip delay")) : "") + btn("cancel", "close", $t("Cancel"))));
  } else if (st === "pending") {
    out.push(band("warn", ic(ALARM.pending[2]), left ? $t`${left} to disarm` : ALARM.pending[0],
      (e.opened || []).map((o) => S.contacts.some((c) => c.label === o) ? bandFact("door-open", $t`${esc(o)} opened`) : bandFact("alert-outline", esc(o))), disarm));
  } else if (st === "triggered") {
    const why = cfgHass().states?.[ALARM_ENTITY]?.attributes?.trigger_reason, lasted = a.since ? ` · ${lastedLater(a.since)}` : "";
    out.push(band("bad", ic(ALARM.triggered[2]), ALARM.triggered[0] + lasted,
      [...(why ? [bandFact("", esc(why))] : []), sirensFact(e), ...incidentFacts(e)], disarm));
  } else if (g.active) {
    out.push(band("warn", ic("tree"), $t("Someone in the garden"),
      [bandFact("", $t`Seen ${agoStable(g.last)}`), ...(g.alarm_at > now ? [bandFact("alarm-light", $t`Alarm in ${leftLater(g.alarm_at)} if they stay`, $t`Alarm in ${leftLater(g.alarm_at)}`)] : [])], disarm));
  }
  bandsPut(out);
  tickAgo();
  if (S.drill || st === "triggered") $(`band-${out.length - 1}`).dataset.tip = incidentTip(e);  // apart: it changes at each poll
  return ["arming", "pending", "triggered"].includes(st);
}
$("bands").onclick = async (ev) => {
  const b = ev.target.closest("button"), act = b?.dataset.band;
  if (!act) return;
  if (act === "open" || act === "cancel") return openAlarm(act === "cancel");
  b.disabled = true;
  if (act === "drill") await run($t("Test alarm stopped"), () => svc("test_alarm", { action: "stop" }));
  else if (act === "seen") await run($t("I've seen it"), () => haSvc("button", "press", { entity_id: "button.vigie_hazard_seen" }));
  else await run($t("Skip delay"), () => haSvc("alarm_control_panel", ARM_SERVICES[S.engine.arm_mode], { entity_id: ALARM_ENTITY }));  // the same mode again
  b.disabled = false;
};
$("h-alarm").onclick = () => openAlarm();

let padLoad = null, pad = null, padState = null, padTimer = 0;
function padElements() {  // Home Assistant's two elements the keypad uses, which this page doesn't have
  if (customElements.get("ha-icon")) return;
  customElements.define("ha-card", class extends HTMLElement { connectedCallback() { this.style.cssText += ";display:block;border-radius:20px"; } });
  customElements.define("ha-icon", class extends HTMLElement {
    connectedCallback() {
      this.style.cssText = "display:inline-flex;width:var(--mdc-icon-size,24px);height:var(--mdc-icon-size,24px)";
      this.innerHTML = ic((this.getAttribute("icon") || "").replace("mdi:", "")).replace("<svg", '<svg style="width:100%;height:100%;fill:currentColor"');
    }
  });
}
async function openAlarm(cancelling = false) {  // cancelling: the exit delay, on the keys at once
  const d = $("alarm-dlg");
  if (!d.open) d.showModal();
  try {
    padElements();
    await (padLoad ||= import("./vigie_panel_cards.js"));
  } catch (e) {
    padLoad = null; d.close();
    return failed($t`The keypad didn't load: ${errText(e)}`);
  }
  if (!d.open) return;  // closed meanwhile
  if (!pad) {
    pad = document.createElement("vigie-alarm-keypad-plain");
    pad.setConfig({ modes: ["armed_night", "armed_away", "armed_home", "armed_vacation"] });
    pad.tabIndex = -1;
  }
  $("alarm-dlg-body").append(pad);
  pad._cancelling = cancelling; pad._error = ""; pad._sig = "";
  padState = null;
  padTick();
  clearInterval(padTimer); padTimer = setInterval(padTick, 500);
  pad.focus();  // the keyboard types the code
}
function padTick() {
  const d = $("alarm-dlg"), h = cfgHass();
  if (!d.open || !h.states) return;
  pad.hass = h;
  visitPut(h.states[ALARM_ENTITY]?.state);
  const was = padState, st = padState = h.states[ALARM_ENTITY]?.state;
  if (!was || was === st || ["unavailable", "unknown"].includes(was)) return;
  if (st === "disarmed" || st === "arming" || st?.startsWith("armed")) { d.close(); load(); }
}
let visitHtml = "";
function visitPut(st) {
  const on = S?.quiet?.mode === "visit", until = on && S.quiet.until ? $t` until ${hm(S.quiet.until)}` : "";
  const html = !st?.startsWith("armed") ? "" : on
    ? `<button data-visit="off">${ic("account")} ${$t("End the visit")}</button><span class="small muted">${$t`Visit${until}, later while there is activity: doors and people are recorded, nothing sets the alarm off`}</span>`
    : `<button data-visit="visit">${ic("account")} ${$t("Start a visit")}</button><span class="small muted">${$t("Someone expected: for 1 h, longer while there is activity. Doors and people are recorded, nothing sets the alarm off")}</span>`;
  if (html !== visitHtml) $("alarm-visit").innerHTML = visitHtml = html;
}
$("alarm-visit").onclick = (ev) => {
  const mode = ev.target.closest("button")?.dataset.visit;
  if (!mode) return;
  $("alarm-dlg").close();
  run(mode === "off" ? $t("Visit over") : $t("Visit started"), () => ws({ type: "vigie_alarm/set_quiet", mode, ...(mode === "visit" ? { minutes: 60 } : {}) }));
};
$("alarm-dlg").addEventListener("close", () => { clearInterval(padTimer); pad?.remove(); });  // the code typed is forgotten
$("alarm-dlg-close").onclick = () => $("alarm-dlg").close();
$("alarm-dlg").addEventListener("click", (ev) => { if (ev.target === $("alarm-dlg")) $("alarm-dlg").close(); });  // backdrop
$("alarm-dlg").addEventListener("keydown", (ev) => {
  if (ev.ctrlKey || ev.metaKey || ev.altKey || !pad?.shadowRoot?.getElementById("dots")) return;
  const k = /^\d$/.test(ev.key) ? ev.key : { Backspace: "back", Enter: "ok" }[ev.key];
  if (!k || (k === "ok" && ev.composedPath()[0].tagName === "BUTTON")) return;  // Enter on a button presses it
  ev.preventDefault();
  pad._key(k);
});
