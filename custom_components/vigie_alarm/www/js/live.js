// ---- Live pictures: they come from Vigie, never straight from the camera, and never for a camera in privacy mode
// (its live view is a grey box with an eye-off icon; its past is still shown). Pushed (vigie_alarm/live/subscribe): every
// new image Vigie keeps, SD or HD, whoever asked for it (the capture, the alarm's checks), is shown at once. A camera the capture
// takes (vigie_alarm/state's `images.captured`: the capture runs, the camera is in capture.rooms, not private) is never asked
// for: when its pushes stop, Vigie itself is leaving it alone (a backoff after failures, an urgent action, an HD frame
// still running) and vigie_alarm/image would refuse too; after liveStaleMs without a push its last picture is dimmed,
// "not answering". Any other camera (the capture off, or not in capture.rooms) is pulled: asked for (vigie_alarm/image) at each
// poll (3 s), one request at a time: Vigie's latest image if recent enough, else a new one through its queue (the
// alarm's requests go first). The next picture is preloaded and swapped in when it is there, so nothing blinks.
const liveImg = {};  // room -> {src, at, kind, key: shown; loading: the key being preloaded; busy, tick, none;
                     //          pushAt: the last push received (ms, the browser's clock); pushT: {kind: the last one's time}}
const camOf = (room) => S?.cameras?.find((c) => c.room === room);
// From each camera's `timing` in vigie_alarm/state (capture.every, its timeouts, separate_queues),
// so they follow the settings. Without separate queues a still image can wait behind an HD frame.
const timing = (room) => ({ every: 3.3, direct: 3, hd: 8, separate: false, ...(camOf(room)?.timing || {}) });
const liveStaleMs = (room) => {  // ms without a push: a captured camera is "not answering"
  const t = timing(room);
  return (t.every + t.direct + (t.separate ? 0 : t.hd) + 2) * 1000;
};
const isPrivate = (c) => !!c?.privacy && c.privacy.state !== "off";  // as the capture sees it: unavailable is private too
const pulled = (room) => { const c = camOf(room); return !!c && !c.images?.captured && !isPrivate(c); };
let liveSince = Date.now();  // the page shown (its subscription made): a captured camera's silence counts from then at most
function liveStale(room) {  // a captured camera's pushes stopped
  return Date.now() - Math.max(liveImg[room]?.pushAt || 0, liveSince) > liveStaleMs(room);
}
function onLive(r) {  // a pushed image
  const L = liveImg[r.room] || (liveImg[r.room] = {});
  const seen = L.pushT || (L.pushT = {});  // the last push of each kind: a new subscription sends the latest ones again
  if (r.t > (seen[r.kind] || 0)) {
    seen[r.kind] = r.t;
    if (camOf(r.room)?.images?.captured && liveStale(r.room)) scheduleCams();  // it was dimmed: drawn again
    L.pushAt = Date.now();
  }
  if (L.at && r.t * 1000 < L.at) return;  // older than the picture shown
  showLive(r.room, r);
}
// A camera Vigie knows is gone (its ping fails, or lost while armed) and with no recent picture: said at once, without
// waiting for its pushes to stop.
const liveDown = (c) => (c.ping?.state === "off" || S.engine.lost.includes(c.room)) && Date.now() - (liveImg[c.room]?.at || 0) > liveStaleMs(c.room);
const lastPictureAt = (room) => { const c = camOf(room), x = c && liveDown(c) && !isPrivate(c) ? c.images?.last : null; return x ? x.t : 0; };  // a lost camera's card shows it (cards.js); 0: no
let liveUnsub = null;  // the subscription's unsubscribe; while it is being made, its own {} (a later one's differs)
let liveWanted = false, liveTried = 0;  // the page is visible; the last subscription asked for (ms)
const LIVE_RETRY = 15000;
function liveDrop() {
  const u = liveUnsub; liveUnsub = null;
  if (typeof u === "function") Promise.resolve().then(u).catch(() => {});
}
async function liveMake(first = false) {
  const mine = liveUnsub = {};
  liveTried = Date.now();
  try {
    const u = await (await hassConn()).subscribeMessage(onLive, { type: "vigie_alarm/live/subscribe" });
    if (liveUnsub === mine) { liveUnsub = u; if (first) liveSince = Date.now(); }
    else Promise.resolve().then(u).catch(() => {});  // hidden meanwhile
  } catch (_) { if (liveUnsub === mine) liveUnsub = null; }  // refused: liveRetry
}
function liveSubscribe(on) {  // only while the page is visible: a hidden tab gets nothing
  liveWanted = on;
  if (!on) liveDrop();
  else if (!liveUnsub) { liveSince = Date.now(); return liveMake(true); }
}
// At each poll: the subscription refused (Home Assistant restarting), or gone quiet (Vigie reloaded: every camera the
// capture takes is silent), is made again, at most every LIVE_RETRY ms, the old one dropped first. `liveSince` stays: a
// camera really down stays "not answering" through the retries. Private cameras aren't captured: their silence is no sign.
function liveRetry() {
  if (!liveWanted || document.hidden || stopped || Date.now() - liveTried < LIVE_RETRY) return;
  if (liveUnsub && typeof liveUnsub !== "function") return;  // being made
  const cams = (S?.cameras || []).filter((c) => c.images?.captured && !isPrivate(c));
  const quiet = (c) => Date.now() - Math.max(liveImg[c.room]?.pushAt || 0, liveSince) > liveStaleMs(c.room);
  if (liveUnsub && !(cams.length && cams.every(quiet))) return;
  liveDrop();
  return liveMake();
}
function liveViewerOpened(room) { if (lvUp(room)) followZoom(); }  // a live camera opened in the viewer: its card's video, if any, moved there (stream.js)
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
function showLive(room, r) {  // a vigie_alarm/image answer -> preloaded, then shown (true: a new picture was shown)
  const L = liveImg[room] || (liveImg[room] = {});
  if (!r) { if (!L.src) { L.none = true; scheduleCams(); } return Promise.resolve(false); }
  const key = `${r.kind}:${r.t}`;
  if (key === L.key || key === L.loading) return Promise.resolve(false);
  L.loading = key;
  return new Promise((ok) => {
    const im = new Image();
    im.onload = () => {
      if (L.loading === key) {
        const first = !L.src;
        Object.assign(L, { src: r.url, at: r.t * 1000, kind: r.kind, key, loading: null, none: false });
        if (first || !paintLive(room)) scheduleCams();  // the card's markup changes only for its first picture
      }
      ok(true);
    };
    im.onerror = () => { if (L.loading === key) L.loading = null; ok(false); };
    im.src = r.url;
  });
}
// A live card's picture is not in its markup (a new one every 3 s would replace the whole card and redraw every
// timeline): paintLive swaps its <img> src (already preloaded) and its age in place.
const LIVE_IMG = "\u0000live";
function paintLive(room, follow = true) {  // false: no live <img> on that card (drawn otherwise): a full redraw is needed
  const L = liveImg[room], card = document.querySelector(`.cam[data-room="${room}"]`);
  const img = card?.querySelector(".view img.liveimg");
  if (!img || !L?.src) return false;
  const old = img.getAttribute("src");
  if (old !== L.src) {
    img.closest(".view").style.backgroundImage = `url('${old || L.src}')`;  // under it while the new one decodes
    img.src = L.src;
    const tag = card.querySelector(".liveago");
    if (tag) { tag.innerHTML = agoStable(L.at / 1000); tickAgo(); }
    if (follow && Z.live && Z.room === room) followZoom();
  }
  return true;
}
function liveSrc(room, tick) {  // the card's live picture: pushed; a pulled camera is also asked at each poll
  const L = liveImg[room] || (liveImg[room] = {});
  if (pulled(room) && !lvUp(room) && !L.busy && L.tick !== tick) {
    L.busy = true; L.tick = tick;
    ws({ type: "vigie_alarm/image", room }).then((r) => showLive(room, r)).catch(() => {}).finally(() => { L.busy = false; });
  }
  return L;
}
