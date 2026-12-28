// ---- The top bar: the theme, the page's render at each poll, the alarm and its pills, the HD button.
// HA's theme (the iframe is same-origin): its colours and font, so the panel looks like the dashboards. Read at every
// render (cheap), so a theme or dark-mode change follows. Outside HA, or if it fails, the CSS defaults stay.
const THEME_VARS = {
  "--bg": ["--primary-background-color"], "--panel": ["--ha-card-background", "--card-background-color"],
  "--text": ["--primary-text-color"], "--muted": ["--secondary-text-color"], "--line": ["--divider-color"],
  "--accent": ["--primary-color"], "--ok": ["--success-color", "--green-color"], "--warn": ["--warning-color", "--orange-color"],
  "--bad": ["--error-color", "--red-color"], "--off": ["--disabled-color"], "--ping": ["--deep-orange-color"], "--font": ["--ha-font-family-body", "--paper-font-body1_-_font-family"],
};
let themeKey = "";
function applyTheme() {
  try {
    const cs = window.parent.getComputedStyle(window.parent.document.documentElement), root = document.documentElement.style;
    const vals = Object.entries(THEME_VARS).map(([k, src]) => [k, src.map((v) => cs.getPropertyValue(v).trim()).find(Boolean) || ""]);
    const key = JSON.stringify(vals);
    if (key === themeKey) return;
    themeKey = key;
    for (const [k, v] of vals) v ? root.setProperty(k, v) : root.removeProperty(k);
  } catch (_) {}
}

function render() {
  if (!S) return;
  applyTheme();
  const e = S.engine, a = S.alarm || {};
  const [al, ac, ai] = ALARM[a.state] || [a.state, "", "shield-outline"];
  $("h-alarm").hidden = renderBands(a, e);  // the band says it, and its button opens the same keypad
  $("h-alarm").className = `pill ${ac}`; $("h-alarm").innerHTML = `${ic(ai)} ${esc(al)}`;
  $("h-alarm").dataset.tip = `${al}${a.state === "armed_custom_bypass" ? ` (${sessionName({ mode: e.arm_mode })})` : ""}${a.since ? $t` since ${when(a.since)}` : ""}${a.changed_by ? ` · ${$t`by ${a.changed_by}`}` : ""}`;
  const p = S.person?.state;
  $("h-person").className = "pill ico-only " + (p === "home" ? "ok" : "");
  $("h-person").innerHTML = ic(p === "home" ? "home" : "home-export-outline");
  const where = (st) => st === "home" || st === "on" ? $t("home") : st === "not_home" || st === "off" ? $t("away") : st || "?";
  const vis = (S.person?.visitors || []).filter((v) => v.present).map((v) => v.label);
  $("h-person").dataset.tip = (S.person?.residents || []).map((r) => `${haName(r.entity)}: ${where(r.state)}`).join("\n")
    + ((S.person?.visitors || []).length ? `\n${$t`Visitors on the Wi-Fi: ${vis.join(", ") || $t("none")}`}${S.person?.visitor_wifi ? $t(" (visitor mode from the Wi-Fi)") : ""}` : "");
  const link = S.internet || S.online, inet = link?.state;
  $("h-internet").hidden = !link;  // no internet ping configured: nothing to say
  $("h-internet").dataset.tip = `${{ on: $t("Internet up"), off: onOtherLink() ? $t("Main internet link down, the other one works") : $t("Internet down") }[inet] || $t`Internet unknown (its ping is ${inet})`}${link?.since ? $t` since ${when(link.since)}` : ""}`;
  $("h-internet").className = "pill ico-only " + (inet === "on" ? "ok" : "bad");
  $("h-internet").innerHTML = ic(inet === "on" ? "web" : "web-off");
  renderFlags();
  renderHeaderExtra(e, a);
  renderMetrics(e, a);
  renderDrill();
  if (VIEW === "main") { renderCams(); renderJournal(); } else { renderMonitor(); renderCamStats(); renderSetup(); }  // hidden cards would still fetch the live images
}

function renderHeaderExtra(e, a) {
  // Modes and faults, as short pills (the details are in their tooltips). What an alarm, a test alarm or the garden watch says is in its band (alarm.js).
  const out = [], pill = (cls, html, tip) => out.push(`<span class="pill ${cls}"${tip ? ` data-tipid="pill-${out.length}" data-tip="${esc(tip)}"` : ""}>${html}</span>`);
  const alarm = a.state === "triggered";
  if (S.test_mode?.on) pill("warn", `${ic("test-tube")} ${$t("Test mode")}`, `${testNoise()}\n${$t("The alert groups aren't told. Turn it off in Vigie tools › Settings.")}`);
  const until = S.quiet?.until ? $t` until ${hm(S.quiet.until)}` : "";
  if (S.quiet?.mode === "visit") pill("warn ico-only", ic("account"), $t`Visit${until}: doors and people are recorded, nothing sets the alarm off`);
  if (!S.house_privacy) pill("info ico-only", ic("eye-outline"), $t("House privacy off (Settings): every camera keeps capturing while you're home"));
  const bypass = a.bypassed_sensors || [];
  if (bypass.length) pill("warn", `${ic("door-open")} ${bypass.length}`, bypass.map(label).join(", "));
  if (e.lost.length && !alarm && !S.drill) pill("bad", `${ic("cctv-off")} ${e.lost.length}`, e.lost.map(roomName).join(", "));
  const sdown = Object.entries(S.sirens || {}).filter(([, s]) => s.state === "unavailable").map(([k]) => k);
  if (sdown.length) pill((e.sirens_lost || []).length ? "bad" : "warn", `${ic("bell-off-outline")} ${sdown.length}`,
    sdown.join(", "));
  $("h-extra").innerHTML = out.join("");
}

let HD_ONLY = true;  // browse only the capture's HD frames (the header's HD button, remembered; on by default)
try { HD_ONLY = localStorage.getItem("vigie_hd_only") !== "0"; } catch (_) {}
function hdOnlyButton() {
  $("hd-only").classList.toggle("on", HD_ONLY);
  $("hd-only").setAttribute("aria-pressed", String(HD_ONLY));
}
function setHdOnly(on) {
  HD_ONLY = on;
  try { localStorage.setItem("vigie_hd_only", on ? "1" : "0"); } catch (_) {}
  hdOnlyButton();
  for (const k of Object.keys(capImgs)) delete capImgs[k];  // fetched again, filtered or not
  for (const [room, v] of Object.entries(view)) {
    if (!v.cap) continue;
    v.cap.i = null;  // the nearest image to that moment in the new list
    loadCapImages(room, v.cap.at).then(() => renderCams());
  }
  if (Z.room && Z.capt && !(Z.follow && PLAY.on)) {  // (the film in the viewer goes on with the new images)
    const room = Z.room, at = Z.capt.at;
    loadCapImages(room, at, "z:" + room).then((W) => { if (W.L.length) openCapture(room, { at, i: capNearest(W.L, at) }); });
  }
  if ($("zoom").open && Z.live && Z.room) {  // a live camera in the viewer: HD frames now, or back to its card's images
    if (on) liveViewerOpened(Z.room);
    else hdRoom = null;
  }
  hdOnlySwitched();
  renderCams();
}
$("hd-only").onclick = () => setHdOnly(!HD_ONLY);
hdOnlyButton();
