// ---- A zone's sensors, at the right of its card's heading: its camera (ping), sirens and speakers, contacts, smoke and leak
// detectors. An icon per group, then its dots; one line whatever their number. A click on them opens the zone's list:
// each by its name, its state and since when, and what can be done (a contact marked closed), then the way to its page in Home Assistant.
//
// A sensor here: {look: its dot's classes (colour and glow), name, state: in words, since, byp: bypassed, entity: its page's,
// act: the list's other button}. The dots, up to DOTS_MAX of a group: one each. More: one per look, drawn as a small
// stack, then how many share it, the worst first, so one in trouble is never hidden in a number.
const DOTS_MAX = 3;
const lookRank = (look) => (/\bbad\b/.test(look) ? 0 : /\bwarn\b/.test(look) ? 2 : /\bok\b/.test(look) ? 6 : 4) + (/\bincident\b/.test(look) ? 0 : 1);  // no answer or detecting, open, bypassed, closed; what just happened before the rest
function dotGroups(items) {  // [{look, items}]: the dots to draw
  if (items.length <= DOTS_MAX) return items.map((x) => ({ look: x.look, items: [x] }));
  const by = new Map();
  for (const x of items) by.set(x.look, [...(by.get(x.look) || []), x]);
  return [...by].map(([look, xs]) => ({ look, items: xs })).sort((a, b) => lookRank(a.look) - lookRank(b.look));
}

function camItems(c) {  // the camera's network: green while it answers pings, red while not
  if (!c.ping) return [];
  const up = c.ping.state === "on";
  return [{ look: up ? "ok" : "bad", name: $t("Camera"), state: up ? $t("reachable") : $t("no answer"), since: c.ping.since, entity: c.image }];
}
// Its sirens of their own (e.g. a Zigbee siren, a siren.*), then the speakers that play the alarm sound: green reachable, red
// not; a siren's glows orange for 5 min after Vigie alerted it unreachable, red while it still is.
function sirenItems(c) {
  const zone = roomName(c.room), list = c.sirens || [], spk = (s) => s.kind === "speaker";
  return [...list.filter((s) => !spk(s)), ...list.filter(spk)].map((s, i) => {
    const down = s.state === "unavailable" || s.state === "missing";
    const lost = !!s.key && (S.engine.sirens_lost || []).includes(s.key), inc = s.key ? recentOf("sirens", s.key) : [];
    return { look: `${down ? "bad" : "ok"}${inc.length ? ` incident${lost ? " lostnow" : ""}` : ""}`, since: down ? s.since : null, entity: s.entity,
      name: spk(s) ? $t`${zone} speaker · alarm sound` : $t`${zone} siren${i ? ` ${i + 1}` : ""}`,  // HA's names don't say the room
      state: down ? $t("unreachable") : $t("reachable") };
  });
}
// Green: closed, yellow: open, red: unavailable, grey: bypassed (the alarm ignores it, whatever its state). An open one can be marked
// closed (its "closed" message was lost).
function doorItems(c) {
  return S.contacts.filter((d) => d.area === c.room).map((d) => {
    const open = d.state === "on", byp = isBypassed(d), cls = byp ? "byp" : open ? "warn" : d.state === "off" ? "ok" : "bad";
    const glow = recentOf("contacts", d.entity).length ? " incident" : contactTrigger(d) ? " armed" : "";
    return { look: cls + glow, name: d.label, state: open ? $t("open") : d.state === "off" ? $t("closed") : $t(d.state), since: d.since, byp, entity: d.entity,
      act: open ? `<button data-closed="${esc(d.entity)}">${$t("Mark closed")}</button>` : "" };
  });
}
// Smoke, leak… detectors, a group per hazard. Green: nothing; red and glowing: on now; red alone: it doesn't answer.
function detectorGroups(c) {
  const by = {};
  for (const d of c.detectors || []) (by[d.hazard] ||= []).push(d);
  return Object.entries(by).map(([k, ds]) => ({ icon: hazardIcon([k]), items: ds.map((d) => {
    const on = d.state === "on", off = d.state === "off";
    return { look: `${off ? "ok" : "bad"}${on ? " incident lostnow" : ""}`, name: d.name || roomName(c.room), since: d.since, entity: d.entity,
      state: on ? $t("it detects something") : off ? $t("nothing detected") : $t(d.state || "unknown") };
  }) }));
}
const sensorGroups = (c) => [{ icon: ic("cctv"), items: camItems(c) }, { icon: ic("bullhorn"), items: sirenItems(c) }, { icon: ic("door"), items: doorItems(c) },
  ...detectorGroups(c)].filter((g) => g.items.length);
const sensorState = (x) => `${x.state}${x.since ? $t` since ${when(x.since)}` : ""}${x.byp ? ` · ${$t("bypassed")}` : ""}`;

function sensorLine(c) {  // the heading's: hovered, a dot names its sensors
  const groups = sensorGroups(c);
  if (!groups.length) return "";
  const dots = (g, i) => dotGroups(g.items).map((d) => `<span class="dot ${d.look}${d.items.length > 2 ? " many" : d.items.length > 1 ? " two" : ""}" data-tipid="${esc(`sn-${c.room}-${i}-${d.look}-${d.items[0].name}`)}"`
    + ` data-tip="${esc(d.items.map((x) => `${x.name} · ${sensorState(x)}`).join("\n"))}"></span>${d.items.length > 1 ? `<span class="n">${d.items.length}</span>` : ""}`).join("");
  return `<button class="status" data-sensors="${esc(c.room)}" aria-haspopup="dialog" aria-label="${esc($t`${roomName(c.room)}: its sensors`)}">`
    + groups.map((g, i) => `<span class="grp">${g.icon}${dots(g, i)}</span>`).join("") + `</button>`;
}

// The list, over the cards (they are drawn again every few seconds): drawn again with them.
let sensorsRoom = null, sensorsHtml = "";
function sensorsOpen(room) {
  hideTip();
  sensorsRoom = room; sensorsHtml = "";
  sensorsPaint();
  sheetOpen("sensors-dlg", () => document.querySelector(`.cam[data-room="${CSS.escape(sensorsRoom)}"] [data-sensors]`));
}
function sensorsPaint() {  // with the cards (renderCams)
  const c = sensorsRoom && cardOf(sensorsRoom);
  if (!c) return;
  const row = (g) => (x) => `<li>${g.icon}<span class="dot ${x.look}"></span><span class="sn-t"><b>${esc(x.name)}</b><span class="muted small">${esc(sensorState(x))}</span></span>${x.act || ""}`
    + `${x.entity ? `<button data-haentity="${esc(x.entity)}" aria-label="${$t("Its page in Home Assistant")}">${ic("open-in-new")}</button>` : ""}</li>`;
  const html = `<div class="sheet-h"><b>${esc(roomName(c.room))}</b><button class="dlg-close sheet-x" aria-label="${$t("Close")}">${ic("close")}</button></div>`
    + `<ul>${sensorGroups(c).map((g) => g.items.map(row(g)).join("")).join("")}</ul>`;
  if (html === sensorsHtml) return;
  $("sensors-dlg").innerHTML = sensorsHtml = html;
  sheetPlace("sensors-dlg");
}
$("sensors-dlg").addEventListener("close", () => { sensorsRoom = null; });
