// ---- The camera cards (and the zones without a camera). Nothing waits for a picture: a card is drawn at once;
// an <img> is added with the picture's (signed) URL and the browser loads it on top of the last picture that
// finished loading (the view's background), so switching events never blinks or lags. Signing a /media path is a
// tiny websocket call, cached for an hour and started ahead for the neighbouring events (and a hovered marker's).
let camTimer = 0;
function scheduleCams() { clearTimeout(camTimer); camTimer = setTimeout(() => S && renderCams(), 30); }
const lastLoaded = {};  // room -> the last picture that finished loading: the backdrop while the next one loads
document.addEventListener("load", (ev) => {
  const el = ev.target;
  if (el.matches?.(".cam .view > img")) lastLoaded[el.closest(".cam").dataset.room] = el.currentSrc || el.src;
}, true);

// The camera's network: its icon and a dot, green while it answers pings, red while not (lost: Vigie alerted it
// unreachable while armed; the card glows red too).
function camChip(c, lost) {
  if (!c.ping) return "";
  const up = c.ping.state === "on";
  const tip = up ? "" : ` data-tipid="cam-${esc(c.room)}" data-tip="${esc($t`No answer since ${when(c.ping.since)}`)}"`;
  return `<span class="grp link" data-camdev="${esc(c.image)}"${tip}>${ic("cctv")}<span class="dot ${up ? "ok" : "bad"}"></span></span>`;
}

// A zone's sirens (the configuration's zones.<room>.sirens): a loudspeaker icon and a dot per siren with an entity of
// its own (e.g. a Zigbee siren, a siren.*), for its availability (green reachable, red not; it glows like a door's: orange
// for 5 min after Vigie alerted it unreachable, red while it still is), then a speaker icon and a dot per speaker
// that plays the alarm sound (the camera speakers: red while HA has it unavailable).
function sirenChip(c) {  // every siren of the zone after one loudspeaker icon: its own (e.g. a Zigbee siren, siren.*) first, then its speakers
  const zone = roomName(c.room);
  const dot = (s, i) => {
    const down = s.state === "unavailable" || s.state === "missing";
    const lost = !!s.key && (S.engine.sirens_lost || []).includes(s.key), inc = s.key ? recentOf("sirens", s.key) : [];
    const glow = inc.length ? ` incident${lost ? " lostnow" : ""}` : "";
    const what = s.kind === "speaker" ? $t`${zone} speaker · alarm sound` : $t`${zone} siren${i ? ` ${i + 1}` : ""}`;  // HA's names don't say the room
    const tip = `${what}${down ? ` · ${$t`unreachable since ${when(s.since)}`}` : ""}`;
    return `<span class="dot ${down ? "bad" : "ok"}${glow}" data-tipid="siren-${esc(s.entity)}" data-tip="${esc(tip)}"></span>`;
  };
  const list = c.sirens || [], own = list.filter((s) => s.kind !== "speaker"), spk = list.filter((s) => s.kind === "speaker");
  return list.length ? `<span class="grp">${ic("bullhorn")}${[...own.map(dot), ...spk.map((s) => dot(s, 0))].join("")}</span>` : "";
}
// A camera recorded by Frigate: its frame of that second is shown when no capture image is within capture.every / 2
// and Frigate has footage there (else the nearest capture image, however far). capL: the capture window's images
// (null: not loaded). The card and its timeline's cursor (timeline.js) both ask.
function showsStill(c, capL, at) {
  if (!c.frigate || !(capL || !c.capture)) return false;
  const near = capL && capL.length ? capL[capNearest(capL, at)] : null;
  return !near || (Math.abs(near.t - at) > (c.timing?.every || 10) / 2 + 0.5 && footMaybe(c.room, at) && !frigateStillFailed(c.room, at));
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

function liveMarker(c, priv, stale) {
  // The red "live" dot doubles as the privacy switch: grey while the camera is private, or not answering.
  const off = stale ? " off" : "";
  if (!priv) return `<span class="live${off}"></span>`;
  const on = priv === "active";  // clicking makes it private when active
  return `<button class="live ${priv === "private" ? "private" : off}" data-priv="${c.room}" data-on="${on}" data-tipid="priv-${esc(c.room)}" data-tip="${on ? $t("Click: make it private") : $t("Private. Click: show it")}"></button>`;
}

function livePills(ev) {  // what Vigie's check says about the camera now (top left, by the live dot)
  return ev ? evStatusPill(ev) : "";
}
function doorDot(d) {
  // Green: closed, yellow: open (click: mark closed, its closed packet was lost), red: unavailable,
  // grey: bypassed (the alarm ignores it, whatever its state).
  const open = d.state === "on", byp = isBypassed(d), cls = byp ? "" : open ? "warn" : d.state === "off" ? "ok" : "bad";
  const trig = contactTrigger(d), inc = recentOf("contacts", d.entity);
  const glow = inc.length ? " incident" : trig ? " armed" : "";
  const tip = `${d.label} · ${open ? $t("open") : d.state === "off" ? $t("closed") : $t(d.state)}${$t` since ${when(d.since)}`}${byp ? ` · ${$t("bypassed")}` : ""}${open ? `\n${$t("Really closed? Click to mark it closed")}` : ""}`;
  const attrs = `data-tipid="${esc(d.entity)}" data-tip="${esc(tip)}"`;
  return open ? `<button class="dot ${cls}${glow}" data-closed="${esc(d.entity)}" ${attrs}></button>` : `<span class="dot ${cls}${glow}" ${attrs}></span>`;
}

// A zone's smoke, leak… detectors, after its doors: an icon per hazard and a dot per detector. Green: nothing; red and glowing:
// on now; red alone: it doesn't answer.
function detectorChips(c) {
  const by = {};
  for (const d of c.detectors || []) (by[d.hazard] ||= []).push(d);
  const dot = (d) => {
    const on = d.state === "on", off = d.state === "off", name = d.name || roomName(c.room);
    const what = on ? $t("it detects something") : off ? $t("nothing detected") : $t(d.state || "unknown");
    return `<span class="dot ${off ? "ok" : "bad"}${on ? " incident lostnow" : ""}" data-tipid="det-${esc(d.entity)}" data-tip="${esc(`${name} · ${what}${d.since ? $t` since ${when(d.since)}` : ""}`)}"></span>`;
  };
  return Object.entries(by).map(([k, ds]) => `<span class="grp">${hazardIcon([k])}<span class="doors">${ds.map(dot).join("")}</span></span>`).join("");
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
function renderCams() {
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
    let img = "", strip = "", tag = "", waiting = false;  // tag: html; waiting: the picture is being signed
    let privLive = false, stale = false;  // live: privacy mode (no image at all); the capture's pushes stopped (dimmed)
    const capW = v.cap ? capWin(c.room, v.cap.at) : null, capL = capW ? capW.L : null;  // browsing the capture: its window
    let capNoImg = "", lastPic = null;
    // A camera recorded by Frigate: Frigate's frame of that second when no capture image is within capture.every / 2
    // and Frigate has footage there (else the nearest capture image, however far)
    const capNear = capL && capL.length ? capL[capNearest(capL, v.cap?.at)] : null;
    const still = v.cap && showsStill(c, capL, v.cap.at);
    const gap = playing(c.room) && PLAY.gap[c.room];  // a gap in its footage while playing: said in the tag
    if (v.cap && playVidOn(c.room)) {  // its footage playing (playback.js): the still under the video, the clock painted in place
      img = FV[c.room]?.poster || "";
      tag = `<span class="ftime"></span>`;
    } else if (v.cap && still && (!playing(c.room) || !c.capture)) {  // playing: the capture images it steps through
      if (capNear) v.cap.i = capNearest(capL, v.cap.at);  // ◀ ▶ go on through the capture from there
      img = frigateStillNow(c.room, v.cap.at); waiting = !img && !frigateStillFailed(c.room, v.cap.at);
      if (!img && !waiting) capNoImg = $t("no footage at this time");
      tag = esc(when(v.cap.at));
    } else if (v.cap) {
      if (!capL) waiting = true;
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
        if (!W) { waiting = true; evCapLoad(c.room, ev.t); }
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
    const doors = S.contacts.filter((d) => d.area === c.room);
    const camTrig = cameraTrigger(c), camInc = recentOf("cameras", c.room);
    const camGlow = camInc.length ? ` incident${lost ? " lostnow" : ""}` : camTrig ? " armed" : "";
    const prev = img === LIVE_IMG || privLive ? null : lastLoaded[c.room];  // live: paintLive sets it
    return `<div class="card cam${camGlow}" data-room="${c.room}">
      <h3><span class="emo">${roomIcon(c.room, "camera-outline")}</span><span class="name">${esc(roomName(c.room))}</span>
<span class="status${c.detectors?.length ? " tight" : ""}">${camChip(c, lost)}${sirenChip(c)}${doors.length ? `<span class="grp">${ic("door")}<span class="doors">${doors.map(doorDot).join("")}</span></span>` : ""}${detectorChips(c)}</span></h3>
      <div class="cambox"><div class="view${stale ? " stale" : ""}${gap ? " gap" : ""}"${prev ? ` style="background-image:url('${esc(prev)}')"` : ""}>${privLive ? `<div class="noimg private">${ic("eye-off-outline")}</div>` : img === LIVE_IMG ? `<img class="liveimg" alt="">` : img ? `<img src="${esc(img)}" alt=""${lastPic ? ` data-last="${lastPic.t}"` : ""} onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'noimg',textContent:'${NO_IMAGE}'}))">` : waiting ? `<div class="noimg ghost"></div>` : `<div class="noimg">${capNoImg || (ev ? $t("no image for this event") : $t("no live image"))}</div>`}
        <span class="ttop"><span class="tag">${ev || v.cap ? tag : `${liveMarker(c, priv, stale)} ${tag}`}${gap ? ` · <span class="nofoot-t">${ic("alert-outline")} ${$t("no footage")}</span>` : ""}</span>${v.cap ? "" : ev ? evStatusPill(ev) : livePills(det)}</span>
        ${(() => { const b = v.cap ? "" : ev ? evMediaPill(ev) : (stale ? `<span class="evpill warn">${lastPic && c.ping?.state === "off" ? $t`lost at ${esc(when(c.ping.since))}` : $t("not answering")}</span>` : "") + backupPill(c) + lvPill(c.room); return b ? `<span class="evpills">${b}</span>` : ""; })()}
        ${playControls(c, v, ev)}
        ${v.cap ? `<button class="step prev" data-nav="${c.room}" data-dir="1" ${(STEP_ALL ? capL?.length : hist.length) ? "" : "disabled"}>${ic("chevron-left")}</button>
        <button class="step next" data-nav="${c.room}" data-dir="-1" ${(STEP_ALL ? capL?.length : hist.length) ? "" : "disabled"}>${ic("chevron-right")}</button>`
        : `<button class="step prev" data-nav="${c.room}" data-dir="1" ${idx >= hist.length && !(STEP_ALL && c.capture) ? "disabled" : ""}>${ic("chevron-left")}</button>
        <button class="step next" data-nav="${c.room}" data-dir="-1" ${idx === 0 ? "disabled" : ""}>${ic("chevron-right")}</button>`}
        ${idx || v.cap ? `<button class="tolive" data-nav="${c.room}" data-dir="live" aria-label="${$t("back to live")}">${ic("broadcast")}</button>` : ""}</div>
      </div>
      <!--TL-->
    </div>`;
  });
  // the zones without a camera: heading (doors, sirens), the selected event in words, the timeline
  const zones = (S.zones || []).filter((z) => !hiddenEmpty(z)).sort((a, b) => camRank(a.room) - camRank(b.room));
  for (const z of zones) {
    const hist = [...(z.history || [])].reverse();
    const v = viewOf(z.room), ev = v.t ? hist.find((h) => h.t === v.t) : null;
    if (v.t && !ev) v.t = 0;
    tls.push(timelineHtml({ ...z, capture: false }, hist, ev ? ev.t : 0));
    const doors = S.contacts.filter((d) => d.area === z.room);
    htmls.push(`<div class="card cam zone" data-room="${z.room}">
      <h3><span class="emo">${roomIcon(z.room)}</span><span class="name">${esc(roomName(z.room))}</span>
<span class="status${z.detectors?.length ? " tight" : ""}">${sirenChip(z)}${doors.length ? `<span class="grp">${ic("door")}<span class="doors">${doors.map(doorDot).join("")}</span></span>` : ""}${detectorChips(z)}</span></h3>
      <div class="zonebox">${ev ? tlTip(ev) : $t("No camera in this zone: its doors and events below.")}</div>
      <!--TL-->
    </div>`);
  }
  paintCards([...cams, ...zones].map((c) => c.room), htmls, tls);
  footAttach();  // the playing videos back in their cards
  lvSync();  // the live videos: opened, closed, back in their cards (stream.js)
  for (const c of cams) paintLive(c.room, false);
  pzCards();  // a zoomed card's picture (pinchzoom.js): its zoom again after a redraw
  tickAgo();
  followZoom();
  keepTip();
}

