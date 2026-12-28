// ---- Settings (Vigie tools): test mode and its noise, house privacy
// (Vigie's own flags). The configuration editor below them is config.js.
function renderFlags() {  // at each poll
  $("h-test").checked = S.test_mode.on;
  if (document.activeElement !== $("h-noise")) $("h-noise").value = S.test_mode.noise;
  $("h-privacy").checked = !!S.house_privacy;
}
$("h-test").onchange = async (ev) => {
  const box = ev.target, on = box.checked;
  if (!on && !await sure($t("Turn test mode off? During an alarm, the sirens will really sound, loud, and the alert groups will be told."), $t("Turn off"))) { box.checked = true; return; }
  run(on ? $t("Test mode on") : $t("Test mode off"), () => ws({ type: "vigie_alarm/set_test_mode", on, noise: $("h-noise").value }));
};
$("h-noise").onchange = (ev) => {
  const el = ev.target;
  run(`${$t("Test mode")}: ${el.selectedOptions[0].text.toLowerCase()}`, () => ws({ type: "vigie_alarm/set_test_mode", on: S.test_mode.on, noise: el.value }));
  el.blur();  // the next poll writes it again
};
$("h-privacy").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("House privacy on") : $t("House privacy off"),
      () => haSvc("switch", on ? "turn_on" : "turn_off", { entity_id: "switch.vigie_privacy" }));
};
