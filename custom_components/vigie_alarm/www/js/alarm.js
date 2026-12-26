// ---- The alarm at hand, on both pages: what needs someone now, in bands under the top bar, and the keypad.
// - The bands (renderBands, at each poll): a fire or a leak while a detector is on ("I've seen it" while the house is being
//   warned); the exit delay, the countdown, the alarm. Nothing while all is calm: the alarm's pill then says its state.
// - The keypad: a click on that pill, or a band's button. It is the dashboards' own (cards/vigie-alarm-cards.js,
//   vigie-alarm-keypad-plain: its rules, its refusals), loaded the first time beside the page, on the frontend's `hass`.
//   It closes when the alarm changes state, but for a countdown or the alarm.
const ALARM_ENTITY = "alarm_control_panel.vigie";
const ARM_SERVICES = { armed_home: "alarm_arm_home", armed_night: "alarm_arm_night", armed_away: "alarm_arm_away", armed_vacation: "alarm_arm_vacation" };
let bandsHtml = "";
function bandsPut(html) {  // written when it changes only: a click on a button isn't lost to a redraw
  if (html !== bandsHtml) $("bands").innerHTML = bandsHtml = html;
  tickLeft();
}
function renderBands(a, e) {  // true: the alarm has a band
  const btn = (act, icon, text) => `<button data-band="${act}">${ic(icon)} ${esc(text)}</button>`;
  const band = (cls, icon, title, sub, btns) => `<div class="band ${cls}" role="${cls === "bad" ? "alert" : "group"}">${icon}<div class="t"><b>${esc(title)}</b>${sub ? `<span>${sub}</span>` : ""}</div>${btns}</div>`;
  const out = (S.hazards || []).map((h) => band("bad", hazardIcon([h.key]), h.name,
    [esc(h.labels.join(", ")), h.warning ? $t("the house is being warned") : ""].filter(Boolean).join(" · "),
    h.warning ? btn("seen", "eye-check", $t("I've seen it")) : ""));
  const st = a.state, left = a.delay ? leftLater(a.since + a.delay) : "", n = out.length;
  if (st === "arming") {
    out.push(band("warn", modeIcon(e.arm_mode), `${ALARM.arming[0]} · ${sessionName({ mode: e.arm_mode })}`, left && $t`${left} to leave`,
      (ARM_SERVICES[e.arm_mode] ? btn("skip", "fast-forward", $t("Skip delay")) : "") + btn("cancel", "close", $t("Cancel"))));
  } else if (st === "pending") {
    const open = S.contacts.filter((c) => c.state === "on" && !isBypassed(c)).map((c) => c.label);
    out.push(band("warn", ic(ALARM.pending[2]), ALARM.pending[0], [left && $t`${left} to disarm`, esc(open.join(", "))].filter(Boolean).join(" · "),
      btn("open", "lock-open-variant", $t("Disarm"))));
  } else if (st === "triggered") {
    const why = cfgHass().states?.[ALARM_ENTITY]?.attributes?.trigger_reason;
    out.push(band("bad", ic(ALARM.triggered[2]), ALARM.triggered[0], esc(why || ""), btn("open", "lock-open-variant", $t("Disarm"))));
  }
  bandsPut(out.join(""));
  return out.length > n;
}
$("bands").onclick = async (ev) => {
  const b = ev.target.closest("button"), act = b?.dataset.band;
  if (!act) return;
  if (act === "open" || act === "cancel") return openAlarm(act === "cancel");
  b.disabled = true;
  if (act === "seen") await run($t("I've seen it"), () => haSvc("button", "press", { entity_id: "button.vigie_hazard_seen" }));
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
  const was = padState, st = padState = h.states[ALARM_ENTITY]?.state;
  if (!was || was === st || ["unavailable", "unknown"].includes(was)) return;
  if (st === "disarmed" || st === "arming" || st?.startsWith("armed")) { d.close(); load(); }
}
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
