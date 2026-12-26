// ---- Opened from a notification (core/notify.py panel_link): the address around the page says on what.
// - ?session=<id>&t=<s>: the journal's session, on the part of it going on at that moment (an alarm, the garden watch, a
//   visit), live if it still is;
// - ?camera=<zone>&t=<s>: that camera at that moment;
// - ?tab=<tab> (Vigie tools).
// Read when the page starts, and at each move inside Home Assistant while it is open (the app opens an address so). Then
// taken off the address: a reload doesn't open it again.
const LINK_AFTER = 120;  // s: a notification sent this long after a part's end is still about it (disarmed, alarm over)
function linkSpan(s, t) {  // the part of session `s` a notification sent at `t` is about (its t0), or null: the session
  const parts = (s.incidents || []).map((i) => ({ ...i, t1: i.t1 ?? Infinity })).filter((i) => i.kind !== "hazard" && i.t0 - 5 <= t && t <= i.t1 + LINK_AFTER);
  const at = parts.filter((i) => t <= i.t1);  // going on then, else just over; the most severe
  return (at.length ? at : parts).sort((p, q) => spanRank(q) - spanRank(p))[0]?.t0 ?? null;
}
async function openLink() {
  const w = window.parent;
  let q;
  try { if (w === window) return; q = new URLSearchParams(w.location.search); } catch (_) { return; }
  const get = (k) => { const v = q.get(k); q.delete(k); return v; };
  const sid = VIEW === "main" && get("session"), room = VIEW === "main" && get("camera"), tab = VIEW === "tools" && get("tab");
  if (!sid && !room && !tab) return;
  const t = +get("t") || Date.now() / 1000, rest = q.toString();
  w.history.replaceState(w.history.state, "", w.location.pathname + (rest ? `?${rest}` : "") + w.location.hash);
  if (tab) return showTab(tab);
  if ($("zoom").open) $("zoom").close();
  await load();  // the page may have been open since before it happened
  if (!S) return;  // Vigie doesn't answer: the page says so
  if (room) {
    if (!cardOf(room)) return;
    if (recRooms().includes(room)) gotoMoment(t, { rooms: [room], center: false });
    document.querySelector(`.cam[data-room="${CSS.escape(room)}"]`)?.scrollIntoView({ block: "center" });
    return;
  }
  const s = (S.sessions || []).find((x) => x.id === sid);
  if (!s) return failed($t("What this notification was about is no longer in the journal"));
  const part = s.kind === "hazard" ? null : linkSpan(s, t);
  if (part == null) openJournal(sid); else openSpan(sid, part);
}
function followLinks() {
  openLink();
  const w = window.parent;
  try {
    if (w === window) return;
    for (const k of ["location-changed", "popstate"]) {
      w.addEventListener(k, openLink);
      addEventListener("pagehide", () => w.removeEventListener(k, openLink), { once: true });  // the window around outlives this page
    }
  } catch (_) {}
}
