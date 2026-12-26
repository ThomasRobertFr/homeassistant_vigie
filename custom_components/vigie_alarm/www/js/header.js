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
  const e = S.engine, a = S.alarm || {}, now = Date.now() / 1000;
  const [al, ac, ai] = ALARM[a.state] || [a.state, "", "shield-outline"];
  $("h-alarm").className = "pill ico-only " + ac; $("h-alarm").innerHTML = ic(ai);  // the icon alone, coloured; the words in the tooltip
  $("h-alarm").dataset.tip = `${al}${a.state === "armed_custom_bypass" ? ` (${sessionName({ mode: e.arm_mode })})` : ""}${a.since ? $t` since ${when(a.since)}` : ""}${a.changed_by ? ` · ${$t`by ${a.changed_by}`}` : ""}`;
  const p = S.person?.state;
  $("h-person").className = "pill ico-only " + (p === "home" ? "ok" : "");
  $("h-person").innerHTML = ic(p === "home" ? "home" : "home-export-outline");
  const where = (st) => st === "home" || st === "on" ? $t("home") : st === "not_home" || st === "off" ? $t("away") : st || "?";
  const vis = (S.person?.visitors || []).filter((v) => v.present).map((v) => v.label);
  $("h-person").dataset.tip = (S.person?.residents || []).map((r) => `${haName(r.entity)}: ${where(r.state)}`).join("\n")
    + ((S.person?.visitors || []).length ? `\n${$t`Visitors on the Wi-Fi: ${vis.join(", ") || $t("none")}`}${S.person?.visitor_wifi ? $t(" (visitor mode from the Wi-Fi)") : ""}` : "");
  const inet = S.internet?.state;
  $("h-internet").hidden = !S.internet;  // no internet ping configured: nothing to say
  $("h-internet").dataset.tip = `${{ on: $t("Internet up"), off: $t("Internet down") }[inet] || $t`Internet unknown (its ping is ${inet})`}${S.internet?.since ? $t` since ${when(S.internet.since)}` : ""}`;
  $("h-internet").className = "pill ico-only " + (inet === "on" ? "ok" : "bad");
  $("h-internet").innerHTML = ic(inet === "on" ? "web" : "web-off");
  renderFlags();
  renderHeaderExtra(e, a, now);
  renderMetrics(e, a);
  renderDrill();
  if (VIEW === "main") { renderCams(); renderJournal(); } else { renderMonitor(); renderCamStats(); renderSetup(); }  // hidden cards would still fetch the live images
}

function renderHeaderExtra(e, a, now) {
  // What matters during an incident or a fault, as short pills (the details are in their tooltips).
  const out = [], pill = (cls, html, tip) => out.push(`<span class="pill ${cls}"${tip ? ` data-tipid="pill-${out.length}" data-tip="${esc(tip)}"` : ""}>${html}</span>`);
  for (const h of S.hazards || []) pill("bad", `${hazardIcon([h.key])} ${esc(h.name)}`,
    h.labels.join(", ") + (h.warning ? `\n${$t("The house is being warned: “I've seen it”, on the keypad card, stops it")}` : ""));
  if (a.state === "pending" && a.delay) pill("warn", `${ic("timer-sand")} ${leftClock(a.since + a.delay)}`);
  if (e.incident) {
    pill(e.sirens_on ? "bad" : "info", `${ic(e.incident_night ? "weather-night" : "alarm-light")} ${ic(e.sirens_on ? "volume-high" : "volume-off")}`
      + (e.sustain_until && e.sustain_until > now ? ` ${leftClock(e.sustain_until)}` : ""),
      `${$t`${incidentName(e)} incident (${e.incident})`} · ${e.sirens_on ? $t("sirens on") : $t("sirens stopped")}${S.sounds_on ? "" : $t(" (muted)")}`
      + (e.sustain_until && e.sustain_until > now ? ` · ${$t`sustained, last human sign ${ago(e.last_sign)}`}` : "")
      + (S.last_check ? `\n${$t`Last camera check ${ago(S.last_check.t)}: ${checkText(S.last_check)}`}` : "")
      + (S.capture ? `\n${captureText()}` : ""));
    if (e.strong_until > now) pill("bad", `${ic("alert-outline")} ${$t("tamper")}`, $t`A camera, a siren or the internet was lost during the alarm: the sirens go on until ${hhmmss(e.strong_until)} at least`);
  }
  if (S.drill) pill("info", `🧪 ${leftClock(S.drill.until)}`, $t("Rehearsal: not a real alarm"));
  const until = S.quiet?.until ? $t` until ${hm(S.quiet.until)}` : "";
  if (S.quiet?.mode === "visit") pill("warn ico-only", ic("account"), $t`Visit${until}: doors and people are recorded, nothing sets the alarm off`);
  else if (S.quiet?.mode === "silent") pill("warn ico-only", ic("incognito"), $t`Silent alarm${until}: it goes off, records and notifies, without a sound`);
  if (!S.house_privacy) pill("info ico-only", ic("eye-outline"), $t("House privacy off (Settings): every camera keeps capturing while you're home"));
  const sm = S.summary;
  if (sm && e.capture && sm.incident === e.capture) {
    const lk = sm.likelihood || 0;
    pill(lk >= 0.7 ? "bad" : lk >= 0.4 ? "warn" : "info", `${ic("brain")} ${Math.round(lk * 100)}%`, sm.text);
  }
  const g = e.garden;
  if (g.active) pill("warn", `${ic("tree")} L${g.level}`, $t`Level ${g.level} · seen ${ago(g.last)}`);
  const bypass = a.bypassed_sensors || [];
  if (bypass.length) pill("warn", `${ic("door-open")} ${bypass.length}`, bypass.map(label).join(", "));
  if (e.lost.length) pill("bad", `${ic("cctv-off")} ${e.lost.length}`, e.lost.map(roomName).join(", "));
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
