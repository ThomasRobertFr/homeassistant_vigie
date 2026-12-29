// ---- The camera cards (and the zones without a camera). Nothing waits for a picture: a card is drawn at once;
// an <img> is added with the picture's (signed) URL and the browser loads it on top of the last picture that
// finished loading (the view's background), so switching events never blinks or lags. Signing a /media path is a
// tiny websocket call, cached for an hour and started ahead for the neighbouring events (and a hovered marker's).
let camTimer = 0;
function scheduleCams() { clearTimeout(camTimer); camTimer = setTimeout(() => S && renderCams(), 30); }
const lastLoaded = {}, lastLive = {};  // room -> the last picture that finished loading: the backdrop while the next one loads; whether it was the live one
document.addEventListener("load", (ev) => {
  const el = ev.target;
  if (!el.matches?.(".cam .view > img")) return;
  const room = el.closest(".cam").dataset.room;
  lastLoaded[room] = el.currentSrc || el.src; lastLive[room] = el.classList.contains("liveimg");
}, true);

// A camera recorded by Frigate: its frame of that second is shown when no capture image is within capture.every / 2
// and Frigate has footage there (else the nearest capture image, however far). capL: the capture window's images
// (null: not loaded). The card and its timeline's cursor (timeline.js) both ask.
function showsStill(c, capL, at) {
  if (!c.frigate || !(capL || !c.capture)) return false;
  const near = capL && capL.length ? capL[capNearest(capL, at)] : null;
  return !near || (Math.abs(near.t - at) > (c.timing?.every || 10) / 2 + 0.5 && footMaybe(c.room, at) && !frigateStillFailed(c.room, at));
}
// A moment whose picture isn't known yet: is there one, as far as the page knows (its capture's stretches, Frigate's
// footage)? If not, the card waits on a blank view: the last picture behind it would pass for that moment's.
function pictureLikely(c, at, still) {  // still: Frigate's frame is awaited; it may not have it, so never over the live picture
  if (still) return hasFootage(c.room, at) && !lastLive[c.room];
  const slack = c.timing?.every || 10;
  return (!!c.frigate && hasFootage(c.room, at)) || (c.captures || []).some((k) => at >= k.t0 - slack && at <= (k.t1 ?? nowS()) + slack);
}
const cardOf = (room) => S.cameras.find((c) => c.room === room) || (S.zones || []).find((z) => z.room === room);
const zoneOnly = (room) => !S.cameras.some((c) => c.room === room);  // a zone without a camera

// A zone with `hide_empty` and nothing to show: its card is left out. Something to show: an event or a picture in the
// period shown (or picked), a camera that isn't private, a door open or a detector on now, a siren or camera in trouble.
function hiddenEmpty(c) {
  if (!zoneInfo(c.room)?.hide_empty) return false;
  const v = viewOf(c.room), [t0, t1] = tlRange(), now = nowS(), cam = !zoneOnly(c.room);
  return !(v.t || v.cap || c.detecting || (cam && !isPrivate(c)) || S.engine.lost.includes(c.room)
    || (c.history || []).some((e) => e.t <= t1 + 60 && (e.end ?? e.t) >= t0)
    || (c.footage || []).some((e) => e.clip[0] <= t1 && e.clip[1] >= t0)
    || (c.captures || []).some((k) => k.t0 <= t1 && (k.t1 ?? now) >= t0)
    || (c.sensors || []).some((s) => motionPoints(s.entity, t0, t1).length)
    || (c.sirens || []).some((s) => s.state === "unavailable")
    || S.contacts.some((d) => d.area === c.room && d.state !== "off"));
}

const LIVE_FRESH = 60;  // s: how long the card keeps a finished check's verdict over the live picture
let liveExpiry = 0;
function detection(c) {
  // What Vigie is doing about this camera now, from its own events (nothing while disarmed: no check, no event): the
  // newest person check, running ("Checking…") or finished less than LIVE_FRESH s ago (its verdict). Not the sensor.
  const ev = (c.history || []).findLast((e) => e.kind === "camera" && e.mode !== "area" && e.mode !== "contact" && e.mode !== "recording"
    && e.why !== "recording" && e.source !== "frigate" && (e.pending || (e.status && e.status !== "trace")));
  if (!ev) return null;
  if (ev.pending) return ev;
  const left = (ev.done ?? ev.end ?? ev.t) + LIVE_FRESH - Date.now() / 1000;
  if (left <= 0) return null;
  clearTimeout(liveExpiry); liveExpiry = setTimeout(scheduleCams, left * 1000 + 200);  // repaint when it expires
  return ev;
}

function livePill(c, priv, stale, tag) {
  // The live picture's pill, its red dot (grey while the camera is private, or not answering) and its age: all of it is
  // the privacy switch, where the camera has one.
  const dot = `<span class="live${priv === "private" ? " private" : stale ? " off" : ""}"></span> ${tag}`;
  if (!priv) return `<span class="tag">${dot}</span>`;
  const on = priv === "active", tip = on ? $t("Click: make it private") : $t("Private. Click: show it");  // clicking makes it private when active
  return `<button class="tag" data-priv="${c.room}" data-on="${on}" data-tipid="priv-${esc(c.room)}" data-tip="${tip}" aria-label="${tip}">${dot}</button>`;
}

function livePills(ev) {  // what Vigie's check says about the camera now (top left, by the live dot)
  return ev ? evStatusPill(ev) : "";
}

function presign(hist, idx) {
  // Sign (not draw) the pictures of the events around the one shown, so ◀ ▶ and a click on the timeline find them ready.
  for (const i of [idx - 2, idx - 1, idx, idx + 1, idx + 2]) {
    const ev = i >= 1 ? hist[i - 1] : null;
    if (ev) { const { files, def } = evFiles(ev); signedNow(files[def], false); }
  }
}

const evCapBusy = new Set();  // rooms whose capture window is being read for an event without a picture
function evCapLoad(room, at) {
  if (evCapBusy.has(room)) return;
  evCapBusy.add(room);
  loadCapImages(room, at).finally(() => { evCapBusy.delete(room); scheduleCams(); });
}
function backupPill(c) {  // its usual images fail: these come from its backup (camera.fallback)
  return c.images?.backup && !isPrivate(c) ? `<span class="evpill warn" data-tipid="bk-${esc(c.room)}" data-tip="${$t("Its usual image fails or is frozen: these come from its backup image")}">${$t("backup image")}</span>` : "";
}
const cardCache = {}, tlCache = {};  // room -> the HTML last drawn: the card (its timeline aside), its timeline
function paintCards(rooms, htmls, tls) {
  // Replace only the cards whose markup changed: untouched cards keep their <img> (no reload, no flash). When only
  // the timeline changed (the period being dragged, the clock), only the timeline is replaced.
  const box = $("cams"), full = (i) => htmls[i].replace("<!--TL-->", tls[i]);
  const same = box.children.length === rooms.length && rooms.every((r, i) => box.children[i].dataset.room === r);
  if (!same) { box.innerHTML = rooms.map((_, i) => full(i)).join(""); rooms.forEach((r, i) => { cardCache[r] = htmls[i]; tlCache[r] = tls[i]; }); return; }
  rooms.forEach((r, i) => {
    if (cardCache[r] === htmls[i]) {
      if (tlCache[r] === tls[i]) return;
      tlCache[r] = tls[i];
      const old = box.children[i].querySelector(":scope > .tlb");
      if (old) { old.outerHTML = tls[i]; return; }
    }
    cardCache[r] = htmls[i]; tlCache[r] = tls[i];
    const tpl = document.createElement("template");
    tpl.innerHTML = full(i);
    box.children[i].replaceWith(tpl.content.firstElementChild);
  });
}

const NO_IMAGE = $t("image not available (deleted or not saved)");
const noImgIcon = (why) => `<span class="noimg-ic" role="img" aria-label="${esc(why)}" data-tip="${esc(why)}">${ic("image-off-outline")}</span>`;  // no picture to show: a barred image, why in its tooltip
const noImg = (why) => `<div class="noimg">${noImgIcon(why)}</div>`;
function imgGone(el) { el.outerHTML = noImg(NO_IMAGE); }  // an <img> that didn't load
function renderCams() {
  cardMeasure();  // once, before anything is drawn
  renderPeriod();
  ensureMotion();
  ensureTlHealth();
  ensureFootage();
  playButtons();
  const cams = S.cameras.filter((c) => !hiddenEmpty(c)).sort((a, b) => camRank(a.room) - camRank(b.room));
  const tls = [];
  const htmls = cams.map((c) => {
    const hist = [...(c.history || [])].reverse();  // newest first
    const v = view[c.room] || (view[c.room] = { t: 0, img: 0 });
    let idx = v.t ? hist.findIndex((h) => h.t === v.t) + 1 : 0;
    if (v.t && idx === 0) { v.t = 0; idx = 0; }
    if (v.t) v.cap = null;  // an event was picked (timeline, journal): it replaces the capture
    const ev = idx ? hist[idx - 1] : null;
    tls.push(timelineHtml(c, hist, ev ? ev.t : 0));
    let img = "", strip = "", tag = "", waiting = false, likely = true;  // tag: html; waiting: the picture is being signed; likely: there is one (pictureLikely)
    let privLive = false, stale = false;  // live: privacy mode (no image at all); the capture's pushes stopped (dimmed)
    const capW = v.cap ? capWin(c.room, v.cap.at) : null, capL = capW ? capW.L : null;  // browsing the capture: its window
    let capNoImg = "", lastPic = null;
    // A camera recorded by Frigate: Frigate's frame of that second when no capture image is within capture.every / 2
    // and Frigate has footage there (else the nearest capture image, however far)
    const capNear = capL && capL.length ? capL[capNearest(capL, v.cap?.at)] : null;
    const still = v.cap && !houseDrag() && showsStill(c, capL, v.cap.at);  // the page's bar dragged: only Vigie's images (tracks.js)
    const gap = playing(c.room) && PLAY.gap[c.room];  // a gap in its footage while playing: said in the tag
    if (v.cap && playVidOn(c.room)) {  // its footage playing (playback.js): the still under the video, the clock painted in place
      img = FV[c.room]?.poster || "";
      tag = `<span class="ftime"></span>`;
    } else if (v.cap && still && (!playing(c.room) || !c.capture)) {  // playing: the capture images it steps through
      if (capNear) v.cap.i = capNearest(capL, v.cap.at);  // ◀ ▶ go on through the capture from there
      img = frigateStillNow(c.room, v.cap.at); waiting = !img && !frigateStillFailed(c.room, v.cap.at);
      likely = pictureLikely(c, v.cap.at, true);
      if (!img && !waiting) capNoImg = $t("no footage at this time");
      tag = esc(when(v.cap.at));
    } else if (v.cap) {
      tag = esc(when(v.cap.at));  // the moment picked, until its image's own time
      if (!capL) { waiting = true; likely = pictureLikely(c, v.cap.at); }
      else if (!capL.length) capNoImg = $t("no image kept around this time");
      else {
        v.cap.i = capNearest(capL, v.cap.at);  // from its time, never a stale index: the window may have been replaced
        const x = capL[v.cap.i];
        img = signedNow(x.path); waiting = !img;
        for (const j of [v.cap.i - 2, v.cap.i - 1, v.cap.i + 1, v.cap.i + 2]) if (capL[j]) signedNow(capL[j].path, false);
        tag = esc(when(x.t));
      }
    } else if (!ev) {
      if (isPrivate(c)) privLive = true;
      else {
        const L = liveSrc(c.room, imgTick);  // Vigie's latest image of the camera (HD in the viewer)
        const lv = lvUp(c.room);  // its live video plays over it (stream.js)
        stale = !lv && (liveDown(c) || (!!c.images?.captured && liveStale(c.room)));
        lastPic = !lv && liveDown(c) ? c.images?.last : null;  // gone: what it saw last (kept with the journal: vigie.py)
        if (lastPic) { img = signedNow(lastPic.path); waiting = !img; tag = $t`Last picture ${esc(when(lastPic.t))}`; }
        else if (L.src) { img = LIVE_IMG; tag = lv ? "" : `<span class="liveago"></span>`; }  // the age filled in place by paintLive; a live video: the glowing dot alone
        else waiting = !L.none && !stale;
      }
    } else {
      const { files, def } = evFiles(ev);
      const pick = Math.min(v.img ?? 0, Math.max(0, files.length - 1));
      const sel = v.imgSet ? pick : def;
      img = files.length ? signedNow(files[sel]) : ""; waiting = files.length > 0 && !img;
      tag = esc(when(ev.t));
      if (!files.length && c.capture) {  // no picture of its own (camera back online…): the capture image nearest it
        const W = capWin(c.room, ev.t);
        if (!W) { waiting = true; likely = pictureLikely(c, ev.t); evCapLoad(c.room, ev.t); }
        else if (W.L.length) {
          const x = W.L[capNearest(W.L, ev.t)];
          img = signedNow(x.path); waiting = !img;
          tag = `${esc(when(ev.t))} · ${$t`image ${esc(hhmmss(x.t))}`}`;
        }
      }
    }
    if (!v.cap) presign(hist, idx);
    const lost = S.engine.lost.includes(c.room);
    const det = detection(c);
    const priv = c.privacy ? (isPrivate(c) ? "private" : "active") : null;
    const camTrig = cameraTrigger(c), camInc = recentOf("cameras", c.room);
    const camGlow = camInc.length ? ` incident${lost ? " lostnow" : ""}` : camTrig ? " armed" : "";
    if (!img && !waiting) delete lastLoaded[c.room];  // nothing shown: nothing behind the next one
    const blank = waiting && !(likely && lastLoaded[c.room]);
    const prev = img === LIVE_IMG || privLive || blank ? null : lastLoaded[c.room];  // live: paintLive sets it
    return `<div class="card cam${camGlow}" data-room="${c.room}">
      <h3><span class="emo">${roomIcon(c.room, "camera-outline")}</span><span class="name">${esc(roomName(c.room))}</span>
${sensorLine(c)}</h3>
      <div class="cambox"><div class="view${stale ? " stale" : ""}${gap ? " gap" : ""}"${prev ? ` style="background-image:url('${esc(prev)}')"` : ""}>${privLive ? `<div class="noimg private">${ic("eye-off-outline")}</div>` : img === LIVE_IMG ? `<img class="liveimg" alt="">` : img ? `<img src="${esc(img)}" alt=""${lastPic ? ` data-last="${lastPic.t}"` : ""} onerror="imgGone(this)">` : waiting ? `<div class="noimg ghost${blank ? " blank" : ""}"></div>` : noImg(capNoImg || (ev ? $t("no image for this event") : $t("no live image")))}
        <span class="ttop">${ev || v.cap ? `<span class="tag">${tag}${gap ? ` · <span class="nofoot-t">${ic("alert-outline")} ${$t("no footage")}</span>` : ""}</span>` : livePill(c, priv, stale, tag)}${v.cap ? "" : ev ? evStatusPill(ev) : livePills(det)}</span>
        ${(() => { const b = v.cap ? "" : ev ? evMediaPill(ev) : (stale ? `<span class="evpill warn">${lastPic && c.ping?.state === "off" ? $t`lost at ${esc(when(c.ping.since))}` : $t("not answering")}</span>` : "") + backupPill(c) + lvPill(c.room); return b ? `<span class="evpills">${b}</span>` : ""; })()}
        ${playControls(c, v, ev)}
        ${canSkip(c.room) ? "" /* playing: ↺ ↻ instead */ : v.cap ? `<button class="step prev" data-nav="${c.room}" data-dir="1" ${capL?.length || hist.length ? "" : "disabled"}>${ic("chevron-left")}</button>
        <button class="step next" data-nav="${c.room}" data-dir="-1" ${capL?.length || hist.length ? "" : "disabled"}>${ic("chevron-right")}</button>`
        : `<button class="step prev" data-nav="${c.room}" data-dir="1" ${idx >= hist.length && !c.capture ? "disabled" : ""}>${ic("chevron-left")}</button>
        <button class="step next" data-nav="${c.room}" data-dir="-1" ${idx === 0 ? "disabled" : ""}>${ic("chevron-right")}</button>`}
        ${idx || v.cap ? `<button class="tolive" data-nav="${c.room}" data-dir="live" aria-label="${$t("back to live")}">${ic("broadcast")}</button>` : ""}</div>
      </div>
      <!--TL-->
    </div>`;
  });
  // the zones without a camera: heading (doors, sirens), a barred camera in a picture's frame (the selected event in words), the timeline
  const zones = (S.zones || []).filter((z) => !hiddenEmpty(z)).sort((a, b) => camRank(a.room) - camRank(b.room));
  for (const z of zones) {
    const hist = [...(z.history || [])].reverse();
    const v = viewOf(z.room), ev = v.t ? hist.find((h) => h.t === v.t) : null;
    if (v.t && !ev) v.t = 0;
    tls.push(timelineHtml({ ...z, capture: false }, hist, ev ? ev.t : 0));
    htmls.push(`<div class="card cam zone" data-room="${z.room}">
      <h3><span class="emo">${roomIcon(z.room)}</span><span class="name">${esc(roomName(z.room))}</span>
${sensorLine(z)}</h3>
      <div class="noimg zonebox">${ev ? `<div>${tlTip(ev)}</div>` : `<span class="noimg-ic" role="img" aria-label="${$t("No camera in this zone")}" data-tip="${$t("No camera in this zone")}">${ic("camera-off-outline")}</span>`}</div>
      <!--TL-->
    </div>`);
  }
  paintCards([...cams, ...zones].map((c) => c.room), htmls, tls);
  if (FB.any) filmPlace();  // their strips, where the clock is (film_bar.js)
  footAttach();  // the playing videos back in their cards
  lvSync();  // the live videos: opened, closed, back in their cards (stream.js)
  for (const c of cams) paintLive(c.room, false);
  sensorsPaint();  // the zone's list, if open (sensors.js)
  pzCards();  // a zoomed card's picture (pinchzoom.js): its zoom again after a redraw
  tickAgo();
  followZoom();
  keepTip();
}

