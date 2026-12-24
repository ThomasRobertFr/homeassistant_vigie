// ---- Start: the first vigie_alarm/state, then every 3 s (and at each vigie_alarm_event), the live images pushed while the
// page is visible, the 1 s ticker of ages and countdowns.

// One request at a time: a call made while one is in flight (poll, event, click) asks for one more
// round, built from the state at that moment. The answer in flight is still shown unless what it asked
// for changed meanwhile (another session, another window): so answers never arrive out of order, and a
// stream of events during an alarm never leaves the page without an answer to show.
let loading = null, loadAgain = false;
function load() {
  if (loading) { loadAgain = true; return loading; }
  loading = (async () => {
    try {
      do { loadAgain = false; await loadOnce(); } while (loadAgain);
    } finally { loading = null; }
  })();
  return loading;
}
function stateParams() {
  const sessionId = journalTab === "system" ? "system" : selectedSession;
  const browse = Object.keys(view).filter((r) => view[r].t);
  if ($("zoom").open && Z.room && Z.evT && !browse.includes(Z.room)) browse.push(Z.room);  // the viewer browses that camera's past
  // Period mode: every event of what the period bar may show (its ticks too), rounded to 10 min so the
  // request stays the same while the bar is still. Else the last hours.
  const pr = periodFetchRange();
  return { history: 25,
    ...(browse.length ? { browse } : {}),
    ...(pr ? { since: pr.since, ...(pr.until ? { until: pr.until } : {}) } : {}),
    ...(sessionId ? { session_id: sessionId } : {}) };
}
const paramsKey = (p) => JSON.stringify(p);
async function loadOnce() {
  try {
    // 25 events per camera while on live images (polled every 3 s); all of them for a camera whose past
    // is being browsed (only that one); in period mode, every event since the start of the period bar
    imgTick = Date.now();  // each poll (3 s) asks the live cameras for a new image
    const params = stateParams();
    const res = await ws({ type: "vigie_alarm/state", ...params });
    if (loadAgain && paramsKey(stateParams()) !== paramsKey(params)) return;  // asked for something else meanwhile
    S = res;
    setStopped("");
    showFeatures(S.config || {});
    $("error").textContent = "";
    fillSelects();
    render();
  } catch (e) {
    // unknown_command: Home Assistant doesn't have Vigie's commands (it is starting, or Vigie isn't set up)
    const off = { not_running: errText(e), unknown_command: "Vigie isn't loaded: the alarm is off. Home Assistant may still be starting" }[errCode(e)];
    if (off) setStopped(off);
    $("error").textContent = off ? stopped : "Error: " + errText(e);
  }
}
function setStopped(why) {  // Vigie isn't running: the alarm is off, whatever the page showed last (dimmed)
  stopped = why;
  document.body.classList.toggle("stopped", !!why);
  if (!why) return;
  $("h-alarm").className = "pill bad"; $("h-alarm").innerHTML = `${ic("shield-off-outline")} Alarm off`;
  $("h-alarm").dataset.tip = why;
  $("h-extra").innerHTML = "";
  $("s-verdict").innerHTML = MON.verdictHtml = `<div class="mon-title bad">${ic("shield-off-outline")}<b>Vigie isn't running: the alarm is off</b></div>`;  // Monitoring's
}

let eventLoadTimer = null;
(async () => {
  await load();
  try {
    const conn = await hassConn();
    // The connection is the frontend's and outlives this iframe: unsubscribe when the page goes away,
    // or every visit to the panel leaves one more subscription (and the old page alive) behind.
    const unsub = await conn.subscribeEvents(() => {
      clearTimeout(eventLoadTimer);
      eventLoadTimer = setTimeout(load, 250);
    }, "vigie_alarm_event");
    addEventListener("pagehide", () => { try { unsub(); } catch (_) {} }, { once: true });
  } catch (_) {}
  liveSubscribe(!document.hidden);
  addEventListener("pagehide", () => liveSubscribe(false), { once: true });
  document.addEventListener("visibilitychange", () => liveSubscribe(!document.hidden));
  setInterval(() => { if (!document.hidden) { load(); liveRetry(); } }, 3000);
  setInterval(() => { if (!document.hidden) tickAgo();
    document.querySelectorAll("[data-left]").forEach((el) => { const x = +el.dataset.left - Date.now() / 1000; el.textContent = el.dataset.fmt === "clock" ? clock(x) : dur(x); }); }, 1000);
})();
