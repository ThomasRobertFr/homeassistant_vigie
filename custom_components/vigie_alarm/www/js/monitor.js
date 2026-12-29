// ---- Monitoring (Vigie tools), top to bottom: what an owner asks first, the numbers behind it one click away.
// - What is wrong now (nowHtml), the same list as in the Overview: what the state says (monProblems), then what core/setup.py
//   found of the house's entities (setup.js ISSUE). Then the cameras to watch (health.js camVerdict). Under it the key facts, one tile each; a tile opens its details (metrics.js: the engine's stages,
//   the cloud, WhatsApp, the storage).
// - Camera health (health.js), the activity feed (activity.js).
const MON = { open: null, factsHtml: "", verdictHtml: "" };
const RECENT_ERROR = 3600;  // s: an error of the vision model or Drive this recent is a problem, older ones only count

function monProblems(e, told = () => false) {  // [level, text], the worst first; `told`: called with each entity said to be down
  const out = [], now = Date.now() / 1000, add = (level, text) => out.push([level, text]);
  const down = (x) => ["unavailable", "missing"].includes(x?.state);
  for (const h of S.hazards || []) add("bad", `${esc(h.name)}: ${esc(h.labels.join(", "))}`);
  for (const c of S.cameras) {
    const name = esc(roomName(c.room)), im = c.images || {};
    if (c.ping?.state === "off" || e.lost.includes(c.room)) told(c.room), add("bad", $t`The ${name} camera is offline${c.ping?.since ? $t` since ${hm(c.ping.since)}` : ""}`);
    else if (Object.keys(im.backoff_until || {}).length) add("warn", $t`The ${name} camera answers, but its images fail`);
    else if (im.backup) add("warn", $t`The ${name} camera is on its backup image: its usual one fails or is frozen`);
    if (c.footage_failing) add("warn", $t`Frigate hasn't answered for the ${name} camera since ${hm(c.footage_failing)}`);
  }
  if (onOtherLink()) add("bad", $t("The main internet link is down, Vigie uses the other one"));
  else if ((S.internet || S.online) && (S.internet || S.online).state !== "on") add("bad", $t("The internet is down"));
  // armed or not (the engine's `sirens_lost` and `contacts_lost` are only those lost since the arming)
  for (const [k, s] of Object.entries(S.sirens || {})) if (down(s) || (e.sirens_lost || []).includes(k)) told(s?.entity), add("bad", $t`The ${esc(sirenName(k))} doesn't answer`);
  const mute = S.contacts.filter(down).map((c) => (told(c.entity), c.label));
  if (mute.length) add("bad", `${$n(mute.length, "A door or window doesn't answer: opening it wouldn't set the alarm off", "# doors or windows don't answer: opening them wouldn't set the alarm off")} (${esc(mute.join(", "))})`);
  const L = S.llm_stats || {}, U = S.uploads || {}, W = S.whatsapp, disk = S.storage?.disk;
  if (L.last_error && now - L.last_error.t < RECENT_ERROR) add("warn", $t`An AI check failed ${ago(L.last_error.t)}`);
  if (S.drive && U.last_error && U.last_error.t > (U.last_ok || 0)) add("warn", $t`The last upload to Drive failed ${ago(U.last_error.t)}`);
  if (W?.ok === false) add("bad", $t`WhatsApp is down: ${esc(W.status_text || $t("no connection"))}`);
  if (disk && disk[2] / disk[0] < 0.1) add("warn", $t`Only ${gb(disk[2])} free on the disk`);
  return out.sort((a, b) => (a[0] === "bad" ? 0 : 1) - (b[0] === "bad" ? 0 : 1));
}
// The list both tabs show, under one title. `stopped`, `unsure` (boot.js): what the state said last isn't true any more.
function nowHtml() {
  const down = new Set(), e = S?.engine, known = S && !stopped && !unsure;
  const probs = known ? monProblems(e, (x) => down.add(x)) : stopped ? [["bad", esc(stopped)]] : [];
  const said = (i) => i.code.startsWith("unavailable") && (down.has(i.entity) || (down.has(i.zone) && i.entity?.startsWith("camera.")));
  for (const i of SETUP?.issues || []) if (!LACKS.has(i.code) && !said(i)) probs.push([{ error: "bad", warn: "warn" }[i.level] || "info", issueText(i)]);
  const rank = { bad: 0, warn: 1, info: 2 }, n = probs.filter(([l]) => l !== "info").length;
  probs.sort((a, b) => rank[a[0]] - rank[b[0]]);
  const [cls, icon, title] = known && e.level === 3 ? ["bad", "alarm-light", $t("The alarm is going off")]
    : probs[0]?.[0] === "bad" ? ["bad", "alert-outline", $n(n, "One problem", "# problems")]
    : n ? ["warn", "alert-outline", $n(n, "One thing needs a look", "# things need a look")]
    : known ? ["ok", "check-circle-outline", $t("Everything is working")] : ["warn", "help-circle-outline", $t("Alarm state unknown")];
  return `<div class="mon-title ${cls}">${ic(icon)}<b>${title}</b></div>` + issueList(probs);
}
const issueList = (rows) => rows.length ? `<ul class="issues">${rows.map(([l, t]) => `<li class="lv-${l}">${ic(l === "info" ? "help-circle-outline" : "alert-outline")}<span>${t}</span></li>`).join("")}</ul>` : "";
function sirenName(key) {  // "Kitchen siren", "Kitchen siren 2": its zone's
  const z = (S.zone_info || []).find((x) => x.chimes.includes(key)), i = z ? z.chimes.indexOf(key) : 0;
  return z ? $t`${z.name} siren${i ? ` ${i + 1}` : ""}` : $t`${key} siren${""}`;
}
const gb = (b) => b >= 1e9 ? `${b >= 1e10 ? Math.round(b / 1e9) : (b / 1e9).toFixed(1)} ${$t("GB")}` : `${Math.round(b / 1e6)} ${$t("MB")}`;

function renderMonitor() {  // at every vigie_alarm/state, while the tab shows
  if (VIEW !== "tools" || $("c-now").closest("[data-pane]").hidden || stopped || unsure) return;  // setStopped, setUnsure wrote the verdict (boot.js)
  const e = S.engine;
  const watch = healthCams().map((c) => [c, camVerdict(c)]).filter(([, v]) => v && (v.level === "warn" || v.level === "bad") && !v.now);
  const html = nowHtml() + (watch.length ? `<div class="mon-watch"><span class="small muted">${$t`Cameras to watch (${healthSpanName()})`}</span><ul class="mon-list-now">`
    + watch.map(([c, v]) => `<li><a class="zlink" data-hcam="${esc(c.room)}">${esc(roomName(c.room))}</a>: ${esc(v.label.toLowerCase())}, ${esc(v.why)}</li>`).join("") + `</ul></div>` : "");
  if (html !== MON.verdictHtml) $("s-verdict").innerHTML = MON.verdictHtml = html;
  renderFacts(e);
  document.querySelectorAll("[data-mon-panel]").forEach((el) => { el.hidden = el.dataset.monPanel !== MON.open; });
}

function renderFacts(e) {
  const today = new Date().toLocaleDateString("en-CA"), L = S.llm_stats || {}, U = S.uploads || {}, W = S.whatsapp;
  const cams = S.cameras.filter((c) => c.ping), up = cams.filter((c) => c.ping.state === "on").length;
  const models = L.day === today ? Object.values(L.models || {}) : [], sum = (k) => models.reduce((a, m) => a + (m[k] || 0), 0);
  const disk = S.storage?.disk, tile = (open, icon, name, value, cls = "") => {
    const inner = `<span class="muted small">${ic(icon)} ${name}</span><b class="${cls}">${value}</b>`;
    return open ? `<button class="fact" data-mon-open="${open}" aria-expanded="${MON.open === open}">${inner}</button>` : `<div class="fact">${inner}</div>`;
  };
  const [level] = LEVEL[e.level] || ["?"];
  const html = [
    cams.length ? tile("", "cctv", $t("Cameras"), $t`${up} of ${cams.length} online`, up < cams.length ? "bad" : "") : "",
    S.internet_status ? tile("", "web", "Internet", internetText() ? esc(internetText()) : $t("No details"), !internetText() || onOtherLink() ? "warn" : (S.internet || S.online || { state: "on" }).state === "on" ? "" : "bad") : "",
    tile("engine", "shield-check-outline", $t("Alarm engine"), level[0].toUpperCase() + level.slice(1), e.level === 3 ? "bad" : e.level ? "warn" : ""),
    S.config?.llm === false ? "" : tile("cloud", "robot-outline", $t("AI checks today"), sum("calls") ? `${sum("calls")}, ${sum("errors") ? $n(sum("errors"), "# failed", "# failed ones") : $t("none failed")}` : $t("None"), sum("errors") ? "warn" : ""),
    S.drive ? tile("cloud", "cloud-upload-outline", "Drive", U.last_ok ? $t`Sent ${ago(U.last_ok)}` : $t("Nothing sent yet")) : "",
    W ? tile("whatsapp", "account-voice", "WhatsApp", W.ok === true ? $t("Connected") : W.ok === false ? $t("Down") : $t("Not checked yet"), W.ok === false ? "bad" : "") : "",
    disk ? tile("storage", "image-multiple-outline", $t("Disk"), $t`${gb(disk[1])} used, ${gb(disk[2])} free`, disk[2] / disk[0] < 0.1 ? "warn" : "") : "",
  ].join("");
  if (html !== MON.factsHtml) $("s-facts").innerHTML = MON.factsHtml = html;
}
document.addEventListener("click", (ev) => {
  const b = ev.target.closest?.("[data-mon-open]");
  if (!b) return;
  MON.open = MON.open === b.dataset.monOpen ? null : b.dataset.monOpen;
  renderMonitor();
});
