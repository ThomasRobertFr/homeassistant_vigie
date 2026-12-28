// ---- Settings (Vigie tools): test mode and its noise, house privacy and visitor mode
// (Vigie's own flags). The configuration editor below them is config.js.
function renderFlags() {  // at each poll
  $("h-test").checked = S.test_mode.on;
  if (document.activeElement !== $("h-noise")) $("h-noise").value = S.test_mode.noise;
  $("h-privacy").checked = !!S.house_privacy;
  const visit = S.quiet?.mode === "visit";
  const visitUntil = visit && S.quiet.until
    ? $t`until ${new Date(S.quiet.until * 1000).toLocaleTimeString(LOC, { hour: "2-digit", minute: "2-digit" })}` : "";
  $("h-visitor").checked = visit;
  $("h-visitor-until").textContent = visitUntil;
}
document.querySelectorAll("[data-visitor]").forEach((b) => b.onclick = () => {
  const minutes = +b.dataset.visitor;
  run($t`Visitor mode for ${minutes / 60} h`, () => ws({ type: "vigie_alarm/set_quiet", mode: "visit", minutes }));
});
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
$("h-visitor").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("Visitor mode on") : $t("Visitor mode off"), () => ws({ type: "vigie_alarm/set_quiet", mode: on ? "visit" : "off" }));
};
