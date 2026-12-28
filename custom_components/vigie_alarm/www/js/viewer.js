// ---- Media viewer: a camera event (its pictures and its clip, with its details below), a live camera (its picture
// keeps refreshing), a journal picture or an LLM call's image (the pictures next to it). ← → or the thumbnails browse.
// From a camera (an event or live), the period bar (#pbar) comes along, in its own box above the picture, the header's
// play, speed and HD in its title; it is the zone's timeline there: its drags set the period, a marker opens that
// event, a click elsewhere the capture's image at that moment. ← → past an event's first or last picture go on to the
// older or newer event (swipes too, on a phone). An event or a capture image outside the period moves the period to
// it (same length). Its controls play this camera here (playback.js: the period bar is where playing moves), as the
// card's do: a camera's own clip is played so too, from its event, whose title then links to the file. A clip ▶ can't play
// (its span not known yet, no picture beside it) stays an item with its own controls (play, time, seek, sound, full screen).
// The header's arrows button (#tl-step, playback.js) comes along too: ← → from event to event, or through every capture image.
const Z0 = () => ({ items: [], idx: 0, room: null, live: false, cap: [], pills: "", tail: "", evT: 0, capt: null, foot: 0, follow: false, tok: 0 });
let Z = Z0();
const zAnchor = Object.fromEntries(["pbar", "hd-only"].map((id) => { const a = document.createComment(id); $(id).before(a); return [id, a]; }));
function zoomBarRoom() { return $("zoom").open && $("pbar").closest("#zoom") ? Z.room : null; }  // the camera whose viewer holds the period bar (hoisted: playback.js asks at load)
const stepAll = () => STEP_ALL && !!Z.room && capRooms().includes(Z.room);  // ← → through every capture image
function adjEventAt(room, t, d) {  // the nearest event with pictures before (d < 0) or after (d > 0) the moment t
  const hist = camHist(room).filter(hasMedia);  // newest first
  return d < 0 ? hist.find((h) => h.t < t) : hist.findLast((h) => h.t > t);
}
function zoomTakeBar(on) {
  if (on === !!$("pbar").closest("#zoom")) return;
  $("zoom").classList.toggle("cam", on);  // two boxes: the bar, the picture
  pWide = false;  // the viewer's bar starts on the period alone; the page's gets its margin back
  if (on) { $("zoom-top").append($("pbar")); $("p-pb").append($("tl-step"), $("hd-only")); }
  else {
    zAnchor.pbar.after($("pbar")); zAnchor["hd-only"].after($("hd-only"));
    $("tl-step").hidden = false;
    placePlayback();  // the arrows button, sync and speed back where the screen wants them
  }
  fitBar(false); drawBar();  // at once: the period alone in the viewer, with its margin on the page
}
const zoomMoment = () => Z.capt?.at || Z.foot || Z.evT;  // the moment the viewer shows (0: live)
function zoomTransport() {  // the viewer on a camera's moment (not a clip): its controls play the camera (playback.js)
  const it = Z.items[Z.idx];
  return $("zoom").open && !!Z.room && !Z.live && recRooms().includes(Z.room) && it?.kind !== "video";
}
function zoomPlayPrep() {  // ▶ in the viewer: the camera's card on the viewer's moment, the viewer follows the playing
  if (!$("zoom").open || !Z.room || !recRooms().includes(Z.room)) return;
  const room = Z.room, at = Z.evT ? clipStart(room, Z.evT) : zoomMoment();
  lastRoom = room;
  if (at) capShow(room, at); else toLive(room);  // live: from the period's start
  if (Z.live) { Z.live = false; hdRoom = null; lvHost(null); }  // its HD frames or live video stop: the film's images now
  Z.follow = true;
}
function openViewer(items, idx = 0, { room = null, live = false, cap = [], pills = "", tail = "", note = "", evT = 0, capt = null, foot = 0 } = {}) {
  // cap: the title's first pills; pills: html after them (the status); tail: html after the picture's own pill (the LLM button); note: the text over the picture
  // foot: the second of a Frigate frame shown (footage.js)
  if (Z.follow && PLAY.on) playStop();  // another picture asked for: playing stops
  zoomHost(null);
  Z = { ...Z, items, idx: Math.max(0, Math.min(idx, items.length - 1)), room, live, cap, pills, tail, evT, capt, foot, follow: false };
  if (!live) lvHost(null);  // a live video shown there goes back to its card
  $("zoom-note").innerHTML = note; $("zoom-note").classList.remove("open");
  if (room && recRooms().includes(room)) lastRoom = room;  // ▶ and Space play this camera
  if (room && !live) periodHold(evT || capt?.at);  // an event or a capture image outside the period
  zoomTl();
  if (!$("zoom").contains(tip)) $("zoom").append(tip);  // the dialog is in the top layer: the tooltip must be inside it
  $("zoom-thumbs").innerHTML = items.length < 2 ? "" : items.map((it, i) => it.kind === "video"
    ? `<span class="zth zv" data-zi="${i}"><video src="${esc(it.src)}" muted preload="metadata"></video><b>${ic("play")}</b></span>`
    : `<img class="zth" data-zi="${i}" src="${esc(it.src)}" alt="" onerror="this.outerHTML='<span class=&quot;zth gone&quot; data-zi=&quot;${i}&quot;></span>'">`).join("");  // gone: a grey tile
  showZoom();
  if (!$("zoom").open) { $("zoom").showModal(); $("zoom").focus(); }  // the viewer itself, not its first link
  zoomTakeBar(!!room && !!cardOf(room));
  thumbShow();
  if (zoomBarRoom()) $("tl-step").hidden = !capRooms().includes(room);  // only a camera the capture takes has images between its events
}
async function openZoom(img) {  // a journal picture or an LLM call's image, with its neighbours
  const box = img.closest(".tl-imgs, .imgs");
  const imgs = box ? [...box.querySelectorAll("img")].filter((x) => x.style.display !== "none") : [img];
  const tok = ++Z.tok;
  const urls = await Promise.all(imgs.map((x) => resigned(x.currentSrc || x.src)));  // drawn long ago, maybe: its URL no longer valid
  if (tok !== Z.tok) return;  // another picture was asked for meanwhile
  openViewer(imgs.map((x, i) => ({ src: urls[i], kind: "img", cap: x.dataset.cap || x.title || "" })), imgs.indexOf(img));
}
const camHist = (room) => [...(S?.cameras.find((c) => c.room === room)?.history || [])].reverse();  // newest first
const hasMedia = (ev) => evFiles(ev).files.length > 0 || !!ev.video;
async function openEvent(room, ev, at = "def") {  // at: "def" (its usual first picture), "first", "last" (its last image)
  const tok = ++Z.tok;
  const { files, def } = evFiles(ev);
  const urls = await Promise.all(files.map(mediaUrl));
  const vurl = ev.video ? await mediaUrl(ev.video) : null;
  if (tok !== Z.tok) return;  // another event was asked for meanwhile (an arrow held down)
  const f0 = (i) => String(files[i]);
  const name = (i) => files[i] === ev.frigate_thumb ? "Frigate" : i === files.length - 1 && ev.hd ? "HD" : (ev.mode === "check" || ev.mode === "garden") && files.length > 1
    ? (i === files.length - 1 ? $t("latest") : f0(i).endsWith("_strip.jpg") ? $t("last seconds") : $t("previous")) : "";
  const items = files.map((f, i) => ({ src: urls[i], kind: "img", cap: name(i) })).filter((x) => x.src);
  const played = vurl && items.length && ev.clip && clipAt(footCam(room), ev.clip[0]);  // ▶ plays it (playback.js)
  if (vurl && !played) items.push({ src: vurl, kind: "video", cap: "" });
  const file = played ? `<a class="zp" href="${esc(vurl)}" target="_blank" rel="noopener" data-tipid="zfile" data-tip="${$t("Open the clip's file")}" aria-label="${$t("Open the clip's file")}">${ic("filmstrip")} ${dur(ev.clip[1] - ev.clip[0])}</a>` : "";
  if (!items.length) { if (recRooms().includes(room)) zoomEventMoment(room, ev.t); return; }  // no picture of its own: the capture's nearest
  const imgs = items.filter((x) => x.kind === "img");
  const first = at === "first" ? 0 : at === "last" ? items.indexOf(imgs[imgs.length - 1] || items[items.length - 1])
    : items.findIndex((x) => x.src === urls[def]);
  openViewer(items, first < 0 ? 0 : first, { room, cap: [roomName(room), when(ev.t)], pills: camStatusPill(ev), tail: file + evCallsBtn(ev), note: evNote(ev), evT: ev.t });
}
async function openCapture(room, n) {  // the viewer on one capture image: n = {at, i} in the viewer's window
  const tok = ++Z.tok;
  const W = capWin("z:" + room, n.at), x = W && W.L[n.i];
  if (!x) return;
  const src = await mediaUrl(x.path);
  if (tok !== Z.tok || !src) return;
  for (const j of [n.i - 2, n.i - 1, n.i + 1, n.i + 2]) if (W.L[j]) signedNow(W.L[j].path, false);
  openViewer([{ src, kind: "img", cap: x.hd ? "HD" : "" }], 0,
    { room, cap: [roomName(room), when(x.t)], capt: { at: x.t, i: n.i } });
}
function adjEvent(room, t, d) {  // the nearest event with pictures, older (d < 0) or newer (d > 0) than t; live (t = 0) is the newest
  const hist = camHist(room);
  let i = t ? hist.findIndex((h) => h.t === t) : -1;
  if (t && i < 0) return null;
  for (i -= d; i >= 0 && i < hist.length; i -= d) if (hasMedia(hist[i])) return hist[i];
  return null;
}
const zoomTl = () => drawBar();  // the viewer's timeline is the period bar: its selected marker, its line at the image shown
function zoomPickEvent(t) {  // a marker on the viewer's bar: that event, here (the card underneath keeps what it shows)
  if (Z.follow && PLAY.on) playStop();
  const e = camHist(Z.room).find((h) => h.t === t);
  tip.hidden = true; tipEl = null;
  if (e && (e.mode === "area" || !hasMedia(e))) zoomPickMoment(e.t);  // no picture of its own: the capture's image at that moment
  else if (e && e.t !== Z.evT) openEvent(Z.room, e);
}
function zoomPickMoment(at) {  // the viewer's bar elsewhere: the capture's image nearest that moment (Frigate's frame where it has
  // none near and has footage there); a promise, settled once shown
  const room = Z.room;
  tip.hidden = true; tipEl = null;
  if (Z.follow && playing(room)) { capGoto(room, Math.min(at, nowS())); return Promise.resolve(); }  // playing: it goes on from there
  if (!room || !recRooms().includes(room)) return Promise.resolve();
  return openMoment(room, Math.min(at, nowS()), () => room === Z.room);
}
function openMoment(room, at, wanted = () => true) {  // the viewer on a camera's moment, as zoomPickMoment says; `wanted`: still, once the images are listed
  const c = cardOf(room);
  if (!capRooms().includes(room)) return openFootage(room, at);
  return loadCapImages(room, at, "z:" + room).then((W) => {
    if (!wanted()) return;
    const i = W.L.length ? capNearest(W.L, at) : -1;
    const far = i < 0 || Math.abs(W.L[i].t - at) > (c.timing?.every || 10) / 2 + 0.5;
    if (c?.frigate && far && (i < 0 || footMaybe(room, at))) return openFootage(room, at, i >= 0 ? () => openCapture(room, { at, i }) : null);
    if (i >= 0) return openCapture(room, { at, i });
  });
}
function zoomEventMoment(room, t) {  // an event without a picture opened (its card): the viewer on the capture image nearest it
  const c = cardOf(room);
  if (!capRooms().includes(room)) return openFootage(room, t);
  return loadCapImages(room, t, "z:" + room).then((W) => {
    if (!W.L.length) return c?.frigate ? openFootage(room, t) : null;
    const i = capNearest(W.L, t);
    return openCapture(room, { at: W.L[i].t, i });
  });
}
// A drag along the viewer's bar (period_bar.js): the moment under the pointer, one at a time, the newest waiting
const ZS = { busy: false, want: null, show: null };  // show: the moment the bar's line stays on until it is shown
function zoomScrub(t) {
  ZS.want = t; ZS.show = t;
  if (ZS.busy) return;
  ZS.busy = true; ZS.want = null;
  zoomPickMoment(t).catch(() => {}).finally(() => setTimeout(() => {
    ZS.busy = false;
    if (ZS.want != null) zoomScrub(ZS.want);
    else { ZS.show = null; drawBar(); }
  }, DRAG_EVERY));
}
async function openFootage(room, at, orElse = null) {  // the viewer on Frigate's frame of second `at` (full size, loaded before
  // it replaces the picture shown); ← → step FOOT_STEP s. No frame: orElse() (the nearest capture image), or "nothing here"
  const tok = ++Z.tok, t = Math.round(at);
  const r = await ws({ type: "vigie_alarm/frigate_still", room, t }).catch(() => null);
  const url = r?.url ? await new Promise((ok) => { const im = new Image(); im.onload = () => ok(r.url); im.onerror = () => ok(null); im.src = r.url; }) : null;
  if (tok !== Z.tok) return;
  if (!url && orElse) return orElse();
  openViewer([url ? { src: url, kind: "img", cap: "" } : { src: "", kind: "none", cap: "" }], 0, { room, cap: [roomName(room), when(t)], foot: t });
}
let thumbAt = "";
function thumbShow() {  // the selected thumbnail in sight, once per picture: its row scrolls, not the page
  const row = $("zoom-thumbs"), on = row.querySelector(".zth.on"), key = `${Z.tok} ${Z.evT} ${Z.idx}`;
  if (!on || !$("zoom").open || key === thumbAt) return;
  thumbAt = key;
  const r = row.getBoundingClientRect(), o = on.getBoundingClientRect();
  row.scrollLeft += o.left + o.width / 2 - (r.left + r.width / 2);
}
new ResizeObserver(() => $("zoom").style.setProperty("--ztop-h", `${$("zoom-top").offsetHeight}px`)).observe($("zoom-top"));  // the bar over the picture
function showZoom() {
  const it = Z.items[Z.idx]; if (!it) return;
  const img = $("zoom-img"), vid = $("zoom-vid"), isVid = it.kind === "video", host = it.kind === "host", none = it.kind === "none";
  $("zoom-pz").hidden = isVid || host || none; $("zoom-vz").hidden = !isVid && !host; vid.hidden = !isVid; zoomGone(none || (!!it.src && it.src === goneSrc));  // the same src again: no new error event
  $("zoom-ctl").hidden = !(isVid || zoomTransport()); zoomCtlPaint();
  if (host || none) { /* the camera's footage, its card's video brought here (zoomHost); nothing recorded at that moment */ }
  else if (isVid) { if (vid.getAttribute("src") !== it.src) { pzVidReset(); vid.src = it.src; vid.play().catch(() => {}); } }
  else { vid.pause(); img.src = it.src; pzFollow(it); }  // the picture's zoom (pinchzoom.js): kept on the same camera
  $("zoom-open").hidden = !it.src;  // a live video, Frigate's footage playing: no file to open
  if (it.src) $("zoom-open").href = it.src;
  document.querySelectorAll("#zoom-thumbs .zth").forEach((x) => x.classList.toggle("on", +x.dataset.zi === Z.idx));
  thumbShow();
  const tag = Z.live ? document.querySelector(`.cam[data-room="${Z.room}"] .view .tag`)?.textContent.trim() : "";
  const pill = (t) => `<span class="zp">${esc(t)}</span>`;
  const pos = [it.cap, Z.items.length > 1 ? `${Z.idx + 1}/${Z.items.length}` : ""].filter(Boolean).join(" · ");
  $("zoom-cap").innerHTML = (Z.live ? [roomName(Z.room), tag] : Z.cap).filter(Boolean).map(pill).join("") + Z.pills + (pos ? pill(pos) : "") + Z.tail;
  const ev = Z.room && !Z.live;  // a camera event: the arrows go on to the next events
  if (filmable()) { $("zoom-prev").hidden = $("zoom-next").hidden = true; return; }  // playing: ↺ ↻ instead (film_bar.js)
  if (Z.foot) { $("zoom-prev").hidden = $("zoom-next").hidden = false; return; }  // a Frigate frame: FOOT_STEP s older / newer
  if (Z.capt || (stepAll() && !Z.live)) { $("zoom-prev").hidden = $("zoom-next").hidden = false; return; }  // a capture image, or every image: older / newer ones
  if (stepAll()) { $("zoom-prev").hidden = false; $("zoom-next").hidden = true; return; }  // live, every image: the capture's latest
  $("zoom-prev").hidden = !(Z.items.length > 1 || (Z.room && (Z.idx > 0 || adjEvent(Z.room, Z.evT, -1))));
  $("zoom-next").hidden = !(ev ? Z.idx < Z.items.length - 1 || adjEvent(Z.room, Z.evT, 1) : Z.items.length > 1);
}
// The image or clip shown is missing (a 404: deleted, or never saved), or nothing recorded that moment: a grey block in
// its place, as on the card (the controls playing the camera stay).
let goneSrc = "";
function zoomGone(on) {
  const it = Z.items[Z.idx], g = $("zoom-gone");
  goneSrc = on ? it?.src || "" : "";
  g.hidden = !on; $("zoom-pz").classList.toggle("gone", on); $("zoom-vid").classList.toggle("gone", on);
  if (!on) return;
  g.innerHTML = noImgIcon(it?.kind === "none" ? $t("no footage or capture image at this time") : it?.kind === "video" ? $t("clip not available (deleted or not saved)") : NO_IMAGE);
  if (!zoomTransport()) $("zoom-ctl").hidden = true;
}
for (const el of [$("zoom-img"), $("zoom-vid")])  // only the item still shown (not one stepped away from, nor a cleared src)
  el.addEventListener("error", () => { const src = el.getAttribute("src"); if (src && src === Z.items[Z.idx]?.src) zoomGone(true); });
const zoomShown = () => ($("zoom-pz").hidden ? Promise.resolve(true) : $("zoom-img").decode().catch(() => {}).then(() => true));
async function stepZoom(d) {  // a promise, settled once the picture is shown; false: none further (hold.js)
  if (Z.follow && PLAY.on) playStop();  // ← → during the film: it stops on the image shown, then steps
  const all = stepAll();
  if (Z.room && Z.foot) {
    const at = Math.min(nowS() - 15, Z.foot + d * FOOT_STEP);
    if (d > 0 && at <= Z.foot) return false;
    await openFootage(Z.room, at);
    return zoomShown();
  }  // a Frigate frame
  if (Z.room && Z.capt && !all) {  // a capture image, events only: the event before / after it
    const room = Z.room, at = Z.capt.at, next = () => adjEventAt(room, at, d), nb = next();
    if (!nb) return d < 0 && camHist(room).length <= 25 ? load().then(() => !!next()) : false;  // the oldest one loaded: fetch the older events
    await openEvent(room, nb, d < 0 ? "last" : "first");
    return zoomShown();
  }
  if (all && !Z.capt) {  // an event or live, every image: the capture image just before / after that moment
    if (Z.live && d > 0) return false;
    const room = Z.room, at = Z.live ? nowS() : Z.evT, tok = Z.tok;
    const W = await loadCapImages(room, at, "z:" + room), i = d < 0 ? W.L.findLastIndex((x) => x.t < at) : W.L.findIndex((x) => x.t > at);
    if (tok !== Z.tok || i < 0) return false;
    await openCapture(room, { at: W.L[i].t, i });
    return zoomShown();
  }
  if (Z.room && Z.capt) {  // a capture image, every image: the older / newer one
    const room = Z.room, tok = Z.tok, n = await capStep("z:" + room, room, Z.capt, d);
    if (!n || tok !== Z.tok) return false;
    await openCapture(room, n);
    return zoomShown();
  }
  if (Z.room) {  // a camera: within the event, then on to the older / newer event; no wrapping
    const j = Z.idx + d;
    if (!Z.live && j >= 0 && j < Z.items.length) { Z.idx = j; showZoom(); return zoomShown(); }
    const room = Z.room, t = Z.live ? 0 : Z.evT, next = () => adjEvent(room, t, d), nb = next();
    if (!nb) return d < 0 && camHist(room).length <= 25 ? load().then(() => !!next()) : false;  // the oldest one loaded: fetch the older events (as the card's ◀)
    await openEvent(room, nb, d < 0 ? "last" : "first");
    return zoomShown();
  }
  if (Z.items.length < 2) return false;
  Z.idx = (Z.idx + d + Z.items.length) % Z.items.length; showZoom();
  return zoomShown();
}
function zoomFollow(room) {  // the viewer on a camera playing (a click on its card): it follows the playing
  openViewer([{ src: "", kind: "host", cap: "" }], 0, { room, cap: [roomName(room), hhmmss(PLAY.at)], foot: PLAY.at });
  Z.follow = true;
  followZoom();
}
function zoomCtlPaint() {  // the viewer's controls playing its camera: ▶ / ❚❚, the clock, the speed, the sound, ■ (no seek: the period bar is it)
  const tp = zoomTransport(), ctl = $("zoom-ctl");
  ctl.classList.toggle("tp", tp);
  $("zc-back").hidden = $("zc-fwd").hidden = tp && (!canSkip(Z.room) || filmable());  // beside the bar then (film_bar.js)
  $("zc-seek").hidden = tp; $("zc-speed").hidden = !tp; $("zc-full").hidden = tp || !$("zoom-vid").requestFullscreen && !$("zoom-vid").webkitEnterFullscreen;
  $("zc-mute").hidden = tp;  // a clip's; playing the camera: its own button, in the picture's bottom right corner (as the card's)
  const snd = tp ? soundLook(Z.room) : null, sound = $("zc-sound"), key = snd ? snd.join("|") : "";
  sound.hidden = !snd;
  if (snd && sound.dataset.look !== key) {
    sound.dataset.look = key; sound.classList.toggle("none", snd[2] === "none");
    sound.setAttribute("aria-label", snd[1]); sound.innerHTML = ic(snd[0]);
    sound.dataset.tipid = "zc-sound"; sound.dataset.tip = snd[1];
    if (tipEl === sound) showTip(sound);
  }
  if (!tp) { $("zc-stop").hidden = true; return; }
  const mine = playing(Z.room), on = mine && !PLAY.paused, icon = on ? "pause" : "play";
  if ($("zc-play").dataset.ic !== icon) { $("zc-play").dataset.ic = icon; $("zc-play").innerHTML = ic(icon); }
  $("zc-stop").hidden = !mine;
  $("zc-time").textContent = hhmmss(mine ? PLAY.at : zoomMoment());
  $("zc-speed").textContent = `${PLAY.speed}×`;
}
function zoomHost(room) {  // the camera's video in the viewer (its card's element, moved), or back in its card
  for (const [r, F] of Object.entries(FV)) {
    if (!F.hosted || r === room) continue;
    F.hosted = false; F.video.style.transform = "";
    pzVidReset(); footAttach(); pzCards();
  }
  const F = room && FV[room];
  if (F && (!F.hosted || F.video.parentNode !== $("zoom-vid").parentNode)) {
    F.hosted = true; F.video.style.transform = "";
    $("zoom-vid").after(F.video); pzVidReset(F.video);
  }
}
function zoomToLive(room) {  // the viewer on the camera live (the bar's live button), as a click on its card's live picture
  if (!$("zoom").open || isPrivate(camOf(room))) return;
  const lv = lvUp(room), src = document.querySelector(`.cam[data-room="${room}"] .view img`)?.getAttribute("src");
  if (!lv && !src) return;
  openViewer([lv ? { src: "", kind: "host" } : { src, kind: "img" }], 0, { room, live: true });
  liveViewerOpened(room);
}
function followZoom() {  // the cards were redrawn: the viewer's timeline too; a live camera's viewer follows its new picture
  if (!$("zoom").open) return;
  const room = Z.room, v = Z.follow && playing(room) && view[room];
  if (Z.follow && room && !Z.live && !playing(room)) {  // the film stopped (■): the viewer keeps the camera's footage, as its card does
    Z.follow = false;
    const at = view[room]?.cap?.at || Z.foot || Z.capt?.at;
    if (Z.items[Z.idx]?.kind === "host" && at) { zoomHost(null); zoomPickMoment(at); return; }  // the video goes back to its card: the capture's image of that moment
  }
  if (v?.cap) {  // playing: what its card shows, here (its video, or its image; its window becomes the viewer's for ← → once it stops)
    const gap = PLAY.gap[room] ? `<span class="zp warn">${ic("alert-outline")} ${$t("no footage")}</span>` : "";
    const base = { evT: 0, idx: 0, pills: gap, tail: "" };
    if (playVidOn(room) && FV[room]) {
      zoomHost(room);
      Object.assign(Z, base, { capt: null, foot: PLAY.at, items: [{ src: "", kind: "host", cap: "" }], cap: [roomName(room), hhmmss(PLAY.at)] });
    } else {
      zoomHost(null);
      const cimg = document.querySelector(`.cam[data-room="${room}"] .view > img`);
      const none = !cimg && document.querySelector(`.cam[data-room="${room}"] .view > .noimg:not(.ghost)`);  // nothing there (a ghost: loading)
      if (!cimg && !none) { zoomTl(); zoomCtlPaint(); return; }
      const W = capImgs[room], cap = !!cardOf(room)?.capture && !none;
      if (W && cap) capImgs["z:" + room] = W;
      Object.assign(Z, base, { capt: cap ? { at: v.cap.at, i: W ? capNearest(W.L, v.cap.at) : 0 } : null, foot: cap ? 0 : v.cap.at,
        items: [none ? { src: "", kind: "none", cap: "" } : { src: cimg.getAttribute("src"), kind: "img", cap: "" }], cap: [roomName(room), when(v.cap.at)] });
    }
    $("zoom-note").innerHTML = ""; $("zoom-thumbs").innerHTML = "";
    zoomTl(); showZoom(); return;
  }
  zoomHost(null);
  zoomTl();
  if (!Z.live) { if (Z.room) showZoom(); return; }  // the arrows: an older event may have been loaded
  if (isPrivate(camOf(Z.room))) { $("zoom").close(); return; }  // privacy mode: no live image, not even the last one
  if (lvUp(Z.room)) { lvHost(Z.room); Z.items = [{ src: "", kind: "host" }]; Z.idx = 0; showZoom(); return; }  // its live video (stream.js)
  lvHost(null);
  const img = document.querySelector(`.cam[data-room="${Z.room}"] .view img`);
  if (img) { Z.items = [{ src: img.getAttribute("src"), kind: "img" }]; Z.idx = 0; showZoom(); }
}
const noteFits = (n) => !n.classList.contains("open") && n.scrollWidth <= n.clientWidth;  // closed and not cut: nothing more to show
$("zoom-note").onpointerenter = () => { const n = $("zoom-note"); n.classList.toggle("fits", noteFits(n)); };  // the pointer cursor only where a click opens it
$("zoom-note").onclick = (ev) => {
  ev.stopPropagation();
  const n = $("zoom-note");
  if (noteFits(n)) return;  // opening a one-line text would only move it
  n.classList.toggle("open");
};
// A clip: our own controls in the bottom stack (right of the thumbnails, never under them; on a phone held upright, over the picture): play, −5 s / +5 s, time, seek, sound, full
// screen (the clip alone, with the browser's controls while there: ours stay behind; an iPhone: its own player).
// A click on the clip or Space plays / pauses it.
{
  const vid = $("zoom-vid"), seek = $("zc-seek");
  const mmss = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const paint = () => {
    if (zoomTransport()) { zoomCtlPaint(); return; }
    $("zc-play").innerHTML = ic(vid.paused ? "play" : "pause");
    $("zc-mute").innerHTML = ic(vid.muted ? "volume-off" : "volume-high");
    $("zc-time").textContent = `${mmss(vid.currentTime)} / ${mmss(vid.duration)}`;
    if (document.activeElement !== seek) seek.value = vid.duration ? Math.round(vid.currentTime / vid.duration * 1000) : 0;
  };
  for (const e of ["play", "pause", "timeupdate", "loadedmetadata", "durationchange", "volumechange", "ended", "emptied"]) vid.addEventListener(e, paint);
  const toggle = () => { if (vid.paused) vid.play().catch(() => {}); else vid.pause(); };
  $("zc-play").onclick = () => (zoomTransport() ? playToggle(Z.room) : toggle());
  for (const [id, d] of [["zc-back", -1], ["zc-fwd", 1]]) {
    $(id).innerHTML = icSkip(d, SKIP_REAL);
    $(id).onclick = () => { if (zoomTransport()) playSkip(Z.room, d); else if (vid.duration) vid.currentTime = Math.max(0, Math.min(vid.duration, vid.currentTime + d * SKIP_REAL)); };
  }
  $("zc-speed").onclick = (ev) => speedMenu(ev.currentTarget);
  $("zc-stop").onclick = () => playStop();
  vid.addEventListener("click", () => { if (!vid.controls) toggle(); });  // full screen: the browser's controls do it
  $("zoom").addEventListener("click", (ev) => { if (ev.target.matches?.(".zvz > video.fvid") && playing(Z.room)) playPause(); });  // the camera's footage: pause
  seek.oninput = () => { if (vid.duration) vid.currentTime = seek.value / 1000 * vid.duration; };
  seek.onchange = () => seek.blur();
  $("zc-mute").onclick = () => { vid.muted = !vid.muted; };
  $("zc-sound").onclick = () => soundToggle(Z.room);
  const fs = vid.requestFullscreen ? () => vid.requestFullscreen().catch(() => { fsOn = false; }) : vid.webkitEnterFullscreen ? () => vid.webkitEnterFullscreen() : null;
  $("zc-full").hidden = !fs;
  let fsOn = false, fsLeft = 0;  // ours: the Escape that leaves full screen may reach the viewer before the browser says it left
  $("zc-full").onclick = () => { if (fs) { fsOn = true; fs(); } };
  document.addEventListener("fullscreenchange", () => {
    vid.controls = document.fullscreenElement === vid;
    if (!document.fullscreenElement) { fsOn = false; fsLeft = Date.now(); }
  });
  vid.addEventListener("webkitendfullscreen", () => { fsOn = false; fsLeft = Date.now(); });  // an iPhone's own player
  $("zoom").addEventListener("cancel", (ev) => { if (fsOn || document.fullscreenElement || Date.now() - fsLeft < 800) ev.preventDefault(); });  // Escape: out of full screen only
  $("zoom").addEventListener("close", () => { if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== " " || !$("zoom").open || vid.hidden || zoomTransport() || ev.target.closest?.("button, input, select, textarea")) return;
    ev.preventDefault(); toggle();
  });
}
$("zoom-close").onclick = () => $("zoom").close();
$("zoom-prev").onclick = () => stepZoom(-1);
$("zoom-next").onclick = () => stepZoom(1);
$("zoom-thumbs").addEventListener("click", (ev) => { const th = ev.target.closest(".zth"); if (th) { Z.idx = +th.dataset.zi; showZoom(); } });
$("zoom").addEventListener("click", (ev) => { if (ev.target === $("zoom")) $("zoom").close(); });  // backdrop
$("zoom").addEventListener("close", () => {
  zoomHost(null);
  lvHost(null);
  const vid = $("zoom-vid"); vid.pause(); vid.removeAttribute("src"); vid.load();
  zoomTakeBar(false);  // the period bar and the controls back in the page
  $("zoom-img").removeAttribute("src"); $("zoom-thumbs").innerHTML = ""; thumbAt = "";
  pzReset(null);  // the next opening starts on the whole picture
  Z = { ...Z0(), tok: Z.tok + 1 };  // an event still being signed won't reopen the viewer
  hdRoom = null;  // its HD frames stop; the card goes back to its own polling
  document.body.append(tip); tip.hidden = true; tipEl = null;
});
// Swipes (a phone): on a card's picture they step as its ◀ ▶ do; in the viewer they step like ← → (not while the picture
// is zoomed: a drag pans it, pinchzoom.js). Neither while the camera plays: no ◀ ▶ then. Left = newer / next.
let swipe = null, swallowClick = 0;
document.addEventListener("touchstart", (ev) => {
  const z = ev.target.closest?.("#zoom .zmedia"), v = !z && ev.target.closest?.(".cam .view");
  if (ev.touches.length !== 1 || (!z && !v) || pzZoomedAt(ev.target) || ev.target.closest("button, a, .zthumbs, .zctl")) { swipe = null; return; }
  const p = ev.touches[0];
  swipe = { x: p.clientX, y: p.clientY, zoom: !!z, room: v && v.closest(".cam").dataset.room };
}, { passive: true });
document.addEventListener("touchmove", (ev) => { if (swipe && ev.touches.length > 1) swipe = null; }, { passive: true });
document.addEventListener("touchend", (ev) => {
  const s = swipe; swipe = null;
  if (!s) return;
  const p = ev.changedTouches[0], dx = p.clientX - s.x, dy = p.clientY - s.y;
  if (Math.abs(dx) < 40 || Math.abs(dx) < 1.5 * Math.abs(dy)) return;
  swallowClick = Date.now();
  const d = dx < 0 ? 1 : -1;  // finger to the left: the next (newer) one
  if (s.zoom) { if ($("zoom").open && !filmable()) stepZoom(d); return; }
  // the card may have been redrawn during the swipe: its buttons, found again
  const b = document.querySelector(`.cam[data-room="${s.room}"] .view .step.${d > 0 ? "next" : "prev"}`);
  if (b && !b.disabled) stepCard(s.room, -d);
}, { passive: true });
document.addEventListener("click", (ev) => {  // a swipe isn't a tap: no viewer opening on its way
  if (Date.now() - swallowClick < 400 && ev.target.closest?.(".cam .view img, #zoom .zmedia")) { ev.stopPropagation(); ev.preventDefault(); }
}, true);
document.addEventListener("keydown", (ev) => {
  // on the video the arrows seek; on the period bar's handles they move them (default prevented); a picker keeps its own
  if (!$("zoom").open || ev.defaultPrevented || ev.target.tagName === "VIDEO" || ev.target.closest?.("select, input")) return;
  if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
  if (filmable() && playArrow(ev, Z.room)) return;  // the camera playing here: back / forward
  if (ev.key === "ArrowLeft") stepZoom(-1); else stepZoom(1);
});

