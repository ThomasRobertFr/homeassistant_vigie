// ---- One click handler for everything drawn again at each poll (cards, timelines, journal, tests buttons).
const runSvc = (b) => run(b.dataset.label || b.textContent.trim(), () => svc(b.dataset.svc, b.dataset.data ? JSON.parse(b.dataset.data) : {}));  // a [data-svc] button's
document.addEventListener("click", async (ev) => {
  const t = ev.target;
  const pb = t.closest("[data-pplay], [data-pskip], [data-pspeed], [data-pmute], [data-lvmute], [data-pstop], [data-pfilm]");  // a card's playing controls (playback.js)
  if (pb) {
    const d = pb.dataset;
    if (d.pplay) playToggle(d.pplay);
    else if (d.pskip) playSkip(d.pskip, +d.dir);
    else if (d.pspeed) speedMenu(pb);
    else if (d.pmute) soundToggle(d.pmute);
    else if (d.lvmute) lvSoundToggle(d.lvmute);
    else if (d.pfilm) filmFull();
    else playStop();
    return;
  }
  if (t.matches(".cam .view :is(img, video)") && playing(t.closest(".cam").dataset.room)) { zoomFollow(t.closest(".cam").dataset.room); return; }  // playing: the viewer follows it
  const sensors = t.closest("[data-sensors]");  // a zone's sensors: its list
  if (sensors) { sensorsOpen(sensors.dataset.sensors); return; }
  const place = t.closest("[data-haentity]");  // a sensor's page in Home Assistant
  if (place) { sheetClose("sensors-dlg"); openEntity(place.dataset.haentity); return; }
  if (t.matches(".cam .view video.lvid.on")) {  // a live video (stream.js): the viewer on it
    const room = t.closest(".cam").dataset.room;
    openViewer([{ src: "", kind: "host" }], 0, { room, live: true }); liveViewerOpened(room);
    return;
  }
  if (t.matches(".cam .view img")) {
    const room = t.closest(".cam").dataset.room, v = view[room];
    const ev = v.t ? S.cameras.find((c) => c.room === room)?.history.find((h) => h.t === v.t) : null;
    if (ev) openEvent(room, ev);
    else if (v.cap) openMoment(room, v.cap.at).catch(() => {});  // the capture's or Frigate's image shown: the viewer on it, with the timeline and ← →
    else if (t.dataset.last) openMoment(room, +t.dataset.last).catch(() => {});  // a lost camera's last picture: ← goes back from there
    else { openViewer([{ src: t.getAttribute("src"), kind: "img" }], 0, { room, live: true }); liveViewerOpened(room); }
    return;
  }
  if (t.matches(".tl-imgs img, .calls .imgs img")) { openZoom(t); return; }
  const sh = t.closest(".sess");
  if (sh && sh.dataset.more) {  // expand / collapse; collapsing unselects a session that would be hidden
    const expanded = sh.dataset.expanded === "1";  // not a count of cards: incident spans are cards too
    allSessions = !expanded;
    if (expanded && selectedCardIdx(journalItems([...(S.sessions || [])].reverse())) >= JOURNAL_SHOWN) closeJournal();
    renderJournal(); return;
  }
  if (sh) { if (sh.dataset.span) openSpan(sh.dataset.sess, +sh.dataset.span, true); else openJournal(sh.dataset.sess, true); return; }
  const up = t.closest("[data-spanup]");  // a span's detail: back to its whole session
  if (up) { ev.preventDefault(); openJournal(up.dataset.spanup); return; }
  const b = t.closest("button");
  if (!b) return;
  if (b.dataset.dlgclose) {
    closeJournal();
  } else if (b.dataset.sessdel) {
    askDeleteSession(b.dataset.sessdel);
  } else if (b.dataset.sfilt) {
    sessionFilter = b.dataset.sfilt;
    renderJournal();
  } else if (b.dataset.calls) {
    showCalls(b.dataset.calls.split(","));
  } else if (b.dataset.evnav) {
    stepEvent(b.dataset.evnav, +b.dataset.dir);
  } else if (b.dataset.nav) {
    const room = b.dataset.nav;
    if (b.dataset.dir === "live") { toLive(room); renderCams(); syncOthers(room); } else stepCard(room, +b.dataset.dir);
  } else if (b.dataset.sl) {
    jumpToEvent(b.dataset.ss, b.dataset.sl);
  } else if (b.dataset.tl) {
    cardEvent(b.dataset.tl, +b.dataset.t);  // with the keyboard; the pointer: tracks.js
  } else if (b.dataset.priv) {
    const on = b.dataset.on === "true";
    if (on && !await sure($t`Make the ${roomName(b.dataset.priv)} camera private? It stops watching until the alarm's situation next changes.`, $t("Make private"))) return;
    run(on ? $t`${roomName(b.dataset.priv)} private` : $t`${roomName(b.dataset.priv)} active`, () => svc("privacy", { on, rooms: [b.dataset.priv] }));
  } else if (b.dataset.svc) {
    if (b.dataset.confirm && !await sure(b.dataset.confirm, b.dataset.yes)) return;
    runSvc(b);
  } else if (b.dataset.closed) {
    const name = label(b.dataset.closed);
    if (!await sure($t`Mark ${name} closed? Only if it really is: its "closed" message was lost. Vigie takes it as closed until it next opens.`, $t("Mark closed"))) return;
    sheetClose("sensors-dlg");  // what comes of it is said on the page
    run($t`${name} marked closed`, () => svc("mark_closed", { entity: b.dataset.closed }));
  }
});

function cardEvent(room, t) {  // an event picked on a timeline, shown on its card; the one shown already: back to live
  const v = viewOf(room), e = cardOf(room)?.history.find((h) => h.t === t);
  if (e && e.mode === "area" && !zoneOnly(room)) { capGoto(room, t); return; }  // no picture of its own: the capture's image at that moment
  v.t = v.t === t ? 0 : t; v.img = 0; v.imgSet = false;
  renderCams(); syncOthers(room);
}

// A card's ◀ (dir 1: older) or ▶ (-1): the previous or next picture, by a click, ← →, a swipe, and again and again while held
// (hold.js): the capture's images and the events, in the order of time. A camera the capture doesn't take has only its events'
// pictures. A promise, settled once the picture is shown; false: none further.
const eventsOf = (room) => [...(cardOf(room)?.history || [])].reverse();  // newest first
async function stepCard(room, dir) {
  const v = viewOf(room), { t, cap } = v;
  if (!capRooms().includes(room)) return stepEvent(room, dir);
  lastRoom = room;
  if (!t && !cap && dir < 0) return false;
  const frame = cap && showsStill(cardOf(room), capWin(room, cap.at)?.L, cap.at);
  const on = t ? "event" : !cap ? "live" : frame ? "frame" : "image";
  const at = t || (!cap ? lastPictureAt(room) || nowS() : frame ? cap.at : capShownAt(room, cap));
  const n = await stepBeside(room, room, at, -dir, () => eventsOf(room), on);
  if (!n || v.t !== t || v.cap !== cap) return false;  // none, or the card moved meanwhile
  if (n.ev) return cardToEvent(room, n.ev);
  v.t = 0; v.img = 0; v.imgSet = false; v.cap = n.cap;
  if (PLAY.on) { if (PLAY.rooms.includes(room)) PLAY.at = n.cap.at; } else periodHold(n.cap.at);  // out of the period: it moves there, with its events
  renderCams(); syncOthers(room);
  return cardShown(room);
}
// ⏮ (dir 1) or ⏭ (-1), Shift + ← →: the event before or after the moment the card shows; past the newest one, live. As stepCard.
async function stepEvent(room, dir) {
  const v = viewOf(room), at = v.t || v.cap?.at || 0, hist = eventsOf(room);
  const older = (list) => list.find((e) => !at || e.t < at), nb = dir > 0 ? older(hist) : at ? hist.findLast((e) => e.t > at) : null;
  if (!nb && dir > 0) return hist.length <= 25 ? load().then(() => !!older(eventsOf(room))) : false;  // the oldest one loaded: fetch the older events
  if (!nb && !at) return false;
  return cardToEvent(room, nb);
}
function cardToEvent(room, e) {  // the card on an event (none: live), the timelines along; settled once its picture is shown
  const v = viewOf(room);
  if (e) { v.t = e.t; v.cap = null; v.img = 0; v.imgSet = false; } else toLive(room);
  if (e && eventsOf(room).length <= 25) load();
  periodFollow(e ? e.t : nowS());
  renderCams(); syncOthers(room);
  return cardShown(room);
}
async function cardShown(room) {  // its picture signed, then loaded (or missing)
  for (let k = 0; k < 60; k++) {
    const view = document.querySelector(`.cam[data-room="${room}"] .view`), img = view?.querySelector(":scope > img");
    if (img) return img.decode().catch(() => {}).then(() => true);
    if (!view?.querySelector(":scope > .noimg.ghost")) return true;
    await sleep(50);
  }
  return true;
}

// ← → on the page (no dialog open, not in a field or on the period bar's handles): the card last clicked steps, as
// its ◀ ▶ do, or skips back / forward while it plays (playback.js). With Shift, and in a zone without a camera: from event to event.
let keyRoom = null;
document.addEventListener("pointerdown", (ev) => { const c = ev.target.closest?.(".cam[data-room]"); if (c) keyRoom = c.dataset.room; }, true);
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
  if (ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey || document.querySelector("dialog[open]")
    || ev.target.closest?.("input, select, textarea, [contenteditable], #ptrack")) return;
  const room = keyRoom || lastRoom, dir = ev.key === "ArrowLeft" ? 1 : -1;
  if (!room || playArrow(ev, room)) return;
  if (ev.shiftKey || zoneOnly(room)) {
    if (cardOf(room)?.history?.length) { ev.preventDefault(); stepEvent(room, dir); }
    return;
  }
  const b = document.querySelector(`.cam[data-room="${room}"] .step.${dir > 0 ? "prev" : "next"}`);
  if (b) { ev.preventDefault(); if (!b.disabled) stepCard(room, dir); }
});
