// ---- The details behind Monitoring's key facts (monitor.js): the engine, cloud today, WhatsApp, the storage.
// ---- engine (Vigie tools): its level, then one line per stage, always there. A running stage shows what the
// engine's snapshot says, as it says it (no engine rule is worked out here); an idle one says what the line will
// show and the settings it goes by (config.engine: values only), so a quiet card still tells what to expect.
const engSpan = (s) => typeof s !== "number" ? "?" : s % 3600 === 0 ? `${s / 3600} h` : s >= 120 && s % 60 === 0 ? `${s / 60} min` : `${s} s`;  // "?": an HA not restarted since config.engine
function engineRow(icon, name, html) {
  return `<div class="eng-row">${ic(icon)}<b>${name}</b><span>${html}</span></div>`;
}
const engIdle = (what, then) => `<span class="muted">${what} · ${then}</span>`;
function renderMetrics(e, a) {
  const C = S.config?.engine || {}, G = C.garden || {}, now = Date.now() / 1000;
  const ladder = Object.entries(LEVEL).map(([n, [name, cls]]) =>
    `<span class="pill ${+n === e.level ? cls || "info" : "eng-off"}">${esc(name)}</span>`).join(`<span class="muted">›</span>`);
  const rows = [];
  rows.push(engineRow("timer-sand", $t("Countdown"), e.countdown && a.delay
    ? $t`${esc(e.countdown)} countdown · ${leftClock(a.since + a.delay)} left to disarm`
    : engIdle($t("idle"), $t`will show the time left to disarm · entry delay ${engSpan(C.entry)}`)));
  if (S.config?.garden) {
    const g = e.garden || {};
    rows.push(engineRow("tree", $t("Garden watch"), g.active
      ? $t`watched since ${ago(g.first)} · last seen ${ago(g.last)} · sound from ${hhmmss(g.level2_at)}, full alarm from ${hhmmss(g.alarm_at)} if still seen`
      : engIdle($t("idle"), $t`will show the watch and its next steps · sound after ${engSpan(G.level2_after)}, full alarm after ${engSpan(G.alarm_after)}, ends after ${engSpan(G.end_after)} with nobody seen`)));

  }
  rows.push(engineRow("alarm-light", $t("Alarm"), e.incident
    ? `${$t`${incidentName(e).toLowerCase()} incident since ${ago(a.since)}`} · ${e.sirens_on ? $t("sirens on") : $t("sirens stopped")}`
      + (e.sustain_until && e.sustain_until > now ? ` · ${$t`they stop in ${leftClock(e.sustain_until)} (last human sign ${ago(e.last_sign)})`}` : "")
      + (e.strong_until && e.strong_until > now ? ` · <span style="color:var(--bad)">${$t("tamper")}</span>` : "")
    : engIdle($t("idle"), $t`will show the incident and when the sirens stop · sirens for ${engSpan(C.sustain)} after the last human sign, ${engSpan(C.night_sirens_for)} at night`)));

  const locks = Object.keys(e.pc_locks || {});
  rows.push(engineRow("robot-outline", $t("LLM checks"), locks.length
    ? `${locks.map(roomName).map(esc).join(", ")} <span class="muted">· ${$t`one check per zone per ${engSpan(C.lock)}`}</span>`
    : engIdle($t("none running"), $t`will show the zones the vision model is checking · one per zone per ${engSpan(C.lock)}`)));
  rows.push(engineRow("cctv", $t("Camera check"), S.last_check
    ? `${ago(S.last_check.t)}: ${checkSummary(S.last_check)}`
    : engIdle($t("none since start-up"), $t("will show each camera's last answer")
      + (S.config?.garden ? ` · ${$t`the garden every ${engSpan(G.check_every)} while watched`}` : ""))));
  // the capture runs all the time (local images); during an incident it also goes to Drive
  const K = C.capture || {};
  const toDrive = S.drive ? ` · ${$t("to Drive during an incident")}${K.backfill ? $t`, with the ${engSpan(K.backfill)} before` : ""}` : "";
  rows.push(engineRow("filmstrip", $t("Capture"), S.capture ? captureLine() + (S.capture.incident ? "" : `<span class="muted">${toDrive}</span>`)
    : engIdle($t("not started"), K.cameras ? `${$n(K.cameras, "# camera", "# cameras")}, ${$t`an image every ${engSpan(K.every)}`}${toDrive}`
      : $t("no camera has capture on"))));
  $("s-engine").innerHTML = `<div class="eng-ladder">${ladder}</div>` + rows.join("");
  renderCloud();
  renderStorage();
  renderWhatsApp();
}

function renderCloud() {
  const today = new Date().toLocaleDateString("en-CA");  // YYYY-MM-DD, like the server's day
  const L = S.llm_stats || {}, U = S.uploads || {};
  const models = L.day === today ? Object.entries(L.models || {}) : [];
  const k = (n) => n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : `${n}`;
  const rows = models.map(([m, x]) => `<div class="small">${esc(m)}: ${$n(x.calls, "# call", "# calls")}`
    + `${x.errors ? ` <span style="color:var(--warn)">(${$n(x.errors, "# failed", "# failed ones")})</span>` : ""}`
    + ` <span class="muted">· ${$t`${k(x.in)} in / ${k(x.out)} out tokens`}</span></div>`).join("");
  const le = L.last_error, ue = U.last_error;
  const up = U.day === today ? U : { ok: 0, failed: 0, bytes: 0 };
  $("s-cloud").innerHTML = `<div class="small"><b>LLM</b></div>${rows || `<div class="small muted">${$t("no call today")}</div>`}
    ${le ? `<div class="small muted">${$t`last error ${ago(le.t)}`}: ${esc(le.model)} ${esc(le.kind)}</div>` : ""}
    <div class="small" style="margin-top:6px"><b>Drive</b> ${$n(up.ok, "# file", "# files")} (${(up.bytes / 1e6).toFixed(1)} ${$t("MB")})`
    + `${up.failed ? ` <span style="color:var(--bad)">· ${$n(up.failed, "# failed", "# failed ones")}</span>` : ""}</div>
    <div class="small muted">${$t`last upload ${ago(U.last_ok)}`}${S.drive ? "" : " · <span style=\"color:var(--bad)\">" + $t("Drive not configured") + "</span>"}</div>
    ${ue ? `<div class="small muted">${$t`last error ${ago(ue.t)}`}: ${esc(ue.file)} ${esc(ue.error)}</div>` : ""}`;
}

// Disk use per retention category (vigie_alarm/state `storage`: core.retention.storage_usage, measured hourly and after
// a purge that deleted something). The rules' durations come with it, so the labels follow the configuration.
function renderStorage() {
  const T = S.storage, el = $("s-storage");
  if (!T) { el.innerHTML = `<div class="small muted">${$t("Measuring… (a minute after start-up, then every hour)")}</div>`; return; }
  const R = T.rules || {};
  const span = (s) => s % 86400 === 0 ? `${s / 86400} ${$t("d")}` : s % 3600 === 0 ? `${s / 3600} h` : `${Math.round(s / 60)} min`;
  const size = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(1)} ${$t("GB")}` : `${Math.round(b / 1e6)} ${$t("MB")}`;
  const LABELS = {
    capture_full: [$t("Capture, every image"), $t`up to ${span(R.full || 0)}`],
    capture_thinned: [$t("Capture, thinned"), $t`one per camera per ${span(R.thin_every || 0)}, up to ${span(R.thin_until || 0)}`],
    capture_old: [$t("Capture, events and incidents"), $t`kept pictures only, up to ${span(R.keep || 0)}`],
    recordings: [$t("Camera recordings"), $t`up to ${span(R.recordings || 0)}`],
    metrics: [$t("Camera health"), $t`a file per day, up to ${span(R.metrics || 0)}`],
    other: [$t("Other pictures"), $t("checks, doors, snapshots")],
    temporary: [$t("Backfill archives"), $t("while uploading")],
  };
  const [total, used, free] = T.disk || [], by = (k) => (T.by[k] || [0, 0])[1];
  const parts = [[$t("Images"), by("capture_full") + by("capture_thinned") + by("capture_old"), "--accent"], [$t("Camera recordings"), by("recordings"), "--ok"],
    [$t("Other"), by("metrics") + by("other") + by("temporary"), "--warn"]].filter(([, b]) => b);
  el.innerHTML = `<div class="st-line">${$t`<b>${size(T.bytes)}</b> used by Vigie`}${total ? ` · ${$t`${size(used)} used in all, ${size(free)} free of ${size(total)}`}` : ""}</div>`
    + `<div class="st-bar">${parts.map(([, b, c]) => `<i style="flex:${b};background:var(${c})"></i>`).join("")}</div>`
    + `<div class="st-key">${parts.map(([name, b, c]) => `<span><i style="background:var(${c})"></i>${name} <b>${size(b)}</b></span>`).join("")}</div>`
    + `<div class="small"><table class="st-table">`
    + Object.entries(LABELS).map(([k, [name, rule]]) => `<tr><td>${esc(name)}</td><td class="muted">${esc(rule)}</td><td class="muted">${$n((T.by[k] || [0])[0], "# file", "# files")}</td><td><b>${size(by(k))}</b></td></tr>`).join("")
    + `</table><div class="muted">${$t`measured ${ago(T.at)}`} (${T.took} s)${T.journal != null ? ` · ${$t`journal ${size(T.journal)}`}` : ""}</div></div>`;
}

// A configured chat's name, as WhatsApp gave it, else what it is ("Alert group …2198")
function waChatName(c) {
  const KIND = { alert: $t("Alert group"), visitor: $t("Visitor chat"), test: $t("Your test chat") };
  return c.name ? esc(c.name) : `<span class="muted">${esc(KIND[c.kind] || c.kind)} ${esc(c.id.replace(/@.*/, ""))}</span>`;
}
// The configured chats as WAHA named them at the last check: a wrong id or a chat Vigie's number left shows here.
function waChats(W) {
  if (!W.chats) return `<span class="muted small">${$t("Press Check to list the chats.")}</span>`;
  const KIND = { alert: $t("Alert group"), visitor: $t("Visitor chat"), test: $t("Your test chat") };
  return W.chats.map((c) => `<div class="small">${esc(KIND[c.kind] || c.kind)}: ${c.error
    ? `<span style="color:var(--bad)">${$t`${esc(c.id)} not found`} (${esc(c.error)})</span>`
    : `<b>${waChatName(c)}</b>${c.members != null ? ` <span class="muted">· ${$n(c.members, "# member", "# members")}</span>` : ""}`}</div>`).join("");
}

function renderWhatsApp() {
  const W = S.whatsapp;
  $("c-wa").hidden = $("t-wa").hidden = $("t-wa-adv").hidden = !W;
  if (!W) return;
  $("t-wa-test").hidden = !W.test;
  $("t-wa-visitor").hidden = !W.visitor;
  const today = new Date().toLocaleDateString("en-CA"), day = W.day === today;
  const st = W.ok === true ? `<span class="pill ok">${ic("check")} ${$t("connected")}</span>`
    : W.ok === false ? `<span class="pill bad">${ic("alert-outline")} ${esc(W.status_text || $t("down"))}</span>`
    : `<span class="pill">${$t("not checked yet")}</span>`;
  $("t-wa-st").innerHTML = st;  // the Tests tab's WhatsApp row, and its chats as WhatsApp knows them
  $("t-wa-chats").innerHTML = waChats(W);
  $("s-wa").innerHTML = `<div>${st}</div>
    <div class="small muted">${$t`checked ${ago(W.checked)} · WAHA session ${esc(W.status || "?")} · checked daily at 12:00`}</div>
    <div class="small" style="margin-top:6px">${$t`Sent today: ${day ? W.sent : 0}`}${day && W.failed ? ` <span style="color:var(--bad)">· ${$n(W.failed, "# failed", "# failed ones")}</span>` : ""}</div>
    <div class="small muted">${$t`last sent ${ago(W.last_ok)} · last received ${ago(W.last_in)}`}</div>
    ${W.last_error ? `<div class="small muted">${$t`last error ${ago(W.last_error.t)}`}: ${esc(W.last_error.error)}</div>` : ""}
    <div class="small muted">${$t("chats:")} ${[W.alert && $n(W.alert, "# alert group", "# alert groups"), W.visitor && $n(W.visitor, "# visitor chat", "# visitor chats"), W.test && $t("test")].filter(Boolean).join(", ")}</div>`;
  // the replay picker: the sessions where the alarm went off, newest first (kept if unchanged)
  const sess = (S.sessions || []).filter((x) => x.triggered).reverse();
  const key = sess.map((x) => x.id).join();
  if ($("t-wa-sess").dataset.key !== key) {
    const keep = $("t-wa-sess").value;
    $("t-wa-sess").innerHTML = sess.length ? sess.map((x) => `<option value="${esc(x.id)}">${esc(new Date(x.started * 1000).toLocaleString(LOC, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))} · ${esc(sessionName(x))}</option>`).join("")
      : `<option value="">${$t("no alarm yet (live run)")}</option>`;
    if (keep && sess.some((x) => x.id === keep)) $("t-wa-sess").value = keep;
    $("t-wa-sess").dataset.key = key;
  }
}
