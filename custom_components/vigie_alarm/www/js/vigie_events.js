// ---- Vigie's public events (vigie_alarm_event, event.vigie: docs/automations.md), the last ones, newest first.
// The Monitoring card loads by itself when the tab shows (one vigie_alarm/events call), and again with its button.
// Each row: the time, the type, its own fields in short, the context that matters; open it for the whole payload.
const EV_CLS = {
  triggered: "bad", countdown: "warn", lockdown: "bad", person_confirmed: "bad", round_person: "bad", round_changes: "warn",
  summary: "warn", tamper: "warn", code_refused: "warn", llm_unavailable: "warn", sirens: "bad", garden_level: "warn",
  sign: "bad", detection: "info", check_result: "info", alarm_over: "ok", resumed: "warn", house_empty: "info",
  armed: "info", arming: "info", disarmed: "ok", visit_started: "info", visit_ended: "info", rehearsal: "info",
};
const EV_CONTEXT = new Set(["t", "type", "state", "arm_mode", "visit", "visit_source", "silent", "sounds_on", "lockdown",
  "rehearsal", "session_id", "incident"]);
function evValue(v) {
  if (v === null || v === undefined || v === "") return null;
  if (Array.isArray(v)) return v.length ? v.join(", ") : null;
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${k}: ${x}`).join(" · ");
  if (typeof v === "number" && v > 1e9) return hhmmss(v);  // an epoch time (deadline, until)
  if (typeof v === "number" && v <= 1 && v > 0 && !Number.isInteger(v)) return `${Math.round(v * 100)} %`;
  return String(v);
}
function eventsHtml(res) {
  const evs = [...(res.events || [])].reverse();
  if (!evs.length) return "<span class='muted small'>no event yet</span>";
  return evs.map((e) => {
    const fields = Object.entries(e).filter(([k]) => !EV_CONTEXT.has(k) && k !== "image")
      .map(([k, v]) => [k, evValue(v)]).filter(([, v]) => v !== null)
      .map(([k, v]) => `<span class="muted">${esc(k)}</span> ${esc(v)}`).join(" · ");
    const ctx = [e.state && esc(e.state), e.lockdown && "<b style='color:var(--bad)'>lockdown</b>", e.visit && "visit",
      e.silent && "silent", e.sounds_on === false && "sounds off", e.rehearsal && "🧪 rehearsal"].filter(Boolean).join(" · ");
    return `<details class="call"><summary>${when(e.t)} · <span class="pill ${EV_CLS[e.type] || ""}">${esc(e.type)}</span>`
      + `${fields ? " " + fields : ""} <span class="muted small">— ${ctx}</span></summary>`
      + `<pre>${esc(JSON.stringify(e, null, 2))}</pre></details>`;
  }).join("");
}
// Called by showTab, which first runs at boot before this file's let/const exist: nothing but $ and ws before the await.
async function loadEvents() {
  const box = $("vevents");
  if (box.dataset.loading) return;
  box.dataset.loading = "1";
  try { box.innerHTML = eventsHtml(await ws({ type: "vigie_alarm/events", limit: 100 })); }
  catch (e) { box.innerHTML = `<span class="err">${esc(e.message || e)}</span>`; }
  finally { delete box.dataset.loading; }
}
$("vevents-load").onclick = loadEvents;
