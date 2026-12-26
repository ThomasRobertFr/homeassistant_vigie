// ---- Settings (Vigie tools): sounds, the loud camera alarm sound, house privacy, the silent alarm and visitor mode
// (Vigie's own flags). The configuration editor below them is config.js.
function renderFlags() {  // at each poll
  $("h-sounds").checked = !!S.sounds_on;
  $("h-camera-loud").checked = S.camera_loud !== false;
  $("h-privacy").checked = !!S.house_privacy;
  const quiet = S.quiet?.mode || "off";  // off, the silent alarm, or a visit (silent too)
  const quietUntil = quiet !== "off" && S.quiet.until
    ? $t`until ${new Date(S.quiet.until * 1000).toLocaleTimeString(LOC, { hour: "2-digit", minute: "2-digit" })}` : "";
  $("h-silent").checked = quiet === "silent";
  $("h-silent-until").textContent = quiet === "silent" ? quietUntil : "";
  $("h-visitor").checked = quiet === "visit";
  $("h-visitor-until").textContent = quiet === "visit" ? quietUntil : "";
}
document.querySelectorAll("[data-silent]").forEach((b) => b.onclick = () => {
  const minutes = +b.dataset.silent;
  run($t`Silent alarm for ${minutes / 60} h`, () => ws({ type: "vigie_alarm/set_quiet", mode: "silent", minutes }));
});
document.querySelectorAll("[data-visitor]").forEach((b) => b.onclick = () => {
  const minutes = +b.dataset.visitor;
  run($t`Visitor mode for ${minutes / 60} h`, () => ws({ type: "vigie_alarm/set_quiet", mode: "visit", minutes }));
});
$("h-sounds").onchange = async (ev) => {
  const box = ev.target, on = box.checked;
  if (on && !await sure($t("Turn sounds on? The sirens will really sound during an alarm."), $t("Turn on"))) { box.checked = false; return; }
  run(on ? $t("Sounds on") : $t("Sounds muted"), () => ws({ type: "vigie_alarm/set_flag", flag: "sounds", on }));
};
$("h-camera-loud").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("Camera alarm sound: loud") : $t("Camera alarm sound: quiet"),
      () => ws({ type: "vigie_alarm/set_flag", flag: "camera_loud", on }));
};
$("h-privacy").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("House privacy on") : $t("House privacy off"),
      () => haSvc("switch", on ? "turn_on" : "turn_off", { entity_id: "switch.vigie_privacy" }));
};
$("h-silent").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("Silent alarm on") : $t("Silent alarm off"), () => ws({ type: "vigie_alarm/set_quiet", mode: on ? "silent" : "off" }));
};
$("h-visitor").onchange = (ev) => {
  const on = ev.target.checked;
  run(on ? $t("Visitor mode on") : $t("Visitor mode off"), () => ws({ type: "vigie_alarm/set_quiet", mode: on ? "visit" : "off" }));
};
