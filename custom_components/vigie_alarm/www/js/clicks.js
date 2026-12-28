// ---- One click handler for everything drawn again at each poll (cards, timelines, journal, tests buttons).
const runSvc = (b) => run(b.dataset.label || b.textContent.trim(), () => svc(b.dataset.svc, b.dataset.data ? JSON.parse(b.dataset.data) : {}));  // a [data-svc] button's
document.addEventListener("click", async (ev) => {
  const t = ev.target;
  const pb = t.closest("[data-pplay], [data-pskip], [data-pspeed], [data-pmute], [data-pstop], [data-pfilm]");  // a card's playing controls (playback.js)
  if (pb) {
    const d = pb.dataset;
    if (d.pplay) playToggle(d.pplay);
    else if (d.pskip) playSkip(d.pskip, +d.dir);
    else if (d.pspeed) speedMenu(pb);
    else if (d.pmute) soundToggle(d.pmute);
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
  const mk = t.closest(".cam :is(.mk, .ownclip.pick)[data-mk]");
  if (mk) {  // a motion key point: the capture's image at its start
    const room = mk.dataset.mk;
    const c = S.cameras.find((x) => x.room === room);
    if (c?.capture || recorded(c)) capGoto(room, +mk.dataset.t);
    return;
  }
  const tlc = !t.closest(".m") && t.closest(".cam .tl[data-room]");
  if (tlc) {  // the timeline (not a marker): the capture's image nearest that moment
    capGoto(tlc.dataset.room, filmRoom(tlc.dataset.room) ? filmIn(tlAt(tlc, ev.clientX)) : tlAt(tlc, ev.clientX));
    return;
  }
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
  } else if (b.dataset.nav) {
    const room = b.dataset.nav;
    if (b.dataset.dir === "live") { toLive(room); renderCams(); syncOthers(room); } else stepCard(room, +b.dataset.dir);
  } else if (b.dataset.sl) {
    jumpToEvent(b.dataset.ss, b.dataset.sl);
  } else if (b.dataset.tl) {
    const room = b.dataset.tl, v = viewOf(room), t = +b.dataset.t;
    const e = cardOf(room)?.history.find((h) => h.t === t);
    if (e && e.mode === "area" && !zoneOnly(room)) {  // no picture of its own: the capture's image at that moment
      capGoto(room, t);
    } else {
      v.t = v.t === t ? 0 : t; v.img = 0; v.imgSet = false;  // clicking the selected event again goes back to live
      renderCams(); syncOthers(room);
    }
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

// A card's ◀ (dir 1: older) or ▶ (-1): a click, ← →, a swipe, and again and again while held (hold.js). From event to event,
// or through every capture image (the arrows button). A promise, settled once the picture is shown; false: none further.
async function stepCard(room, dir) {
  const v = viewOf(room), older = dir > 0, c = S.cameras.find((x) => x.room === room);
  if (!c) return false;
  if (STEP_ALL && capRooms().includes(room) && !v.cap) {  // every image, from an event or live: the capture image just before / after that moment
    const t0 = v.t, at = t0 || lastPictureAt(room) || nowS();
    if (!t0 && !older) return false;
    lastRoom = room;
    const W = await loadCapImages(room, at), i = older ? W.L.findLastIndex((x) => x.t < at) : W.L.findIndex((x) => x.t > at);
    if (i < 0 || v.t !== t0 || v.cap) return false;  // none, or the card moved meanwhile
    v.t = 0; v.img = 0; v.imgSet = false; v.cap = { at: W.L[i].t, i };
  } else if (!STEP_ALL && v.cap) {  // events only, from a capture image: the event before / after it
    const at = v.cap.at, next = () => adjEventAt(room, at, older ? -1 : 1), nb = next();
    if (!nb) return older && camHist(room).length <= 25 ? load().then(() => !!next()) : false;  // the oldest one loaded: fetch the older events
    v.cap = null; v.t = nb.t; v.img = 0; v.imgSet = false;
  } else if (v.cap) {  // browsing the capture: one image at a time
    const cap = v.cap;
    lastRoom = room;
    const n = await capStep(room, room, { at: cap.at, i: cap.i ?? 0 }, -dir);
    if (!n || v.cap !== cap) return false;
    cap.at = n.at; cap.i = n.i;
    if (PLAY.on && PLAY.rooms.includes(room)) PLAY.at = n.at;
  } else {
    const hist = camHist(room), was = v.t ? hist.findIndex((h) => h.t === v.t) + 1 : 0;
    const idx = Math.max(0, Math.min(hist.length, was + dir));
    if (idx === was) return false;
    v.t = idx ? hist[idx - 1].t : 0; v.img = 0; v.imgSet = false;
    if (idx && hist.length <= 25) load();  // fetch the older events
  }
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
// its ◀ ▶ do (so they follow the arrows button), or skips back / forward while it plays (playback.js); a zone without a camera steps through its events.
let keyRoom = null;
document.addEventListener("pointerdown", (ev) => { const c = ev.target.closest?.(".cam[data-room]"); if (c) keyRoom = c.dataset.room; }, true);
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
  if (ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || document.querySelector("dialog[open]")
    || ev.target.closest?.("input, select, textarea, [contenteditable], #ptrack")) return;
  const room = keyRoom || lastRoom, left = ev.key === "ArrowLeft";
  if (!room || playArrow(ev, room)) return;
  const b = document.querySelector(`.cam[data-room="${room}"] .step.${left ? "prev" : "next"}`);
  if (b) { ev.preventDefault(); if (!b.disabled) stepCard(room, left ? 1 : -1); return; }
  const z = cardOf(room);
  if (!z?.history?.length) return;
  ev.preventDefault();
  const hist = [...z.history].reverse(), v = viewOf(room);  // newest first
  let idx = v.t ? hist.findIndex((h) => h.t === v.t) + 1 : 0;
  idx = Math.max(0, Math.min(hist.length, idx + (left ? 1 : -1)));
  v.t = idx ? hist[idx - 1].t : 0; v.img = 0; v.imgSet = false;
  renderCams();
});
