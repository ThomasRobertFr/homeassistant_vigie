"""The keypad's typed code and the panel's reading of the alarm, run by node on the real files (skipped without node)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

STUBS = """
const vm = require("vm"), fs = require("fs");
let now = 1e12;
class El { dispatchEvent() {} }
const ctx = { HTMLElement: El, CustomEvent: class {}, Event: class {}, console, URLSearchParams, location: { search: "" },
  setInterval: (f) => (ctx.tick = f, 1), clearInterval() {}, addEventListener() {}, Date: class extends Date { static now() { return now; } },
  document: { body: { classList: { add() {} } }, createElement: () => ({}) }, ic: (x) => x, esc: (x) => x, $t: (x, ...v) => typeof x === "string" ? x : String.raw({ raw: x }, ...v), $n: (n, a, b) => (n === 1 ? a : b).replace("#", n), LOC: "en-GB",
  classes: {}, customElements: { define(n, c) { ctx.classes[n] = c; }, get: (n) => n === "bubble-card" || undefined, whenDefined: () => new Promise(() => {}) } };
ctx.window = ctx; vm.createContext(ctx);
const load = (f, more = "") => vm.runInContext(fs.readFileSync(f, "utf8") + more, ctx);
"""


def node(script):
    res = subprocess.run(["node", "-e", STUBS + script], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr[-1500:]
    return json.loads(res.stdout)


@pytest.mark.parametrize("tag", ["vigie-alarm-keypad-card", "vigie-alarm-keypad-plain"])
def test_a_code_left_on_the_keypad_is_forgotten(tag):
    out = node(f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
const c = new ctx.classes[{json.dumps(tag)}](), out = {{}};
c._code = ""; c._config = {{ entity: "alarm_control_panel.vigie" }}; c._updateClock = c._updateDots = c._render = c._build = () => {{}};
c.connectedCallback();
const type = (s) => [...s].forEach((k) => c._key(k));
type("99"); now += 14000; ctx.tick(); out.soon = c._code;
type("1"); now += 14000; ctx.tick(); out.typing = c._code;  // each key gives 15 s more
now += 1000; ctx.tick(); out.left = c._code;
type("99"); now += 60000; type("1234"); out.asleep = c._code;  // no tick meanwhile: a tablet's screen off
const states = (s) => ({{ states: {{ "alarm_control_panel.vigie": {{ state: s, attributes: {{}} }} }}, language: "en", locale: {{}} }});
c._layout = c._sig = "x"; c._buttons = [];
c.hass = states("pending"); c.hass = states("triggered"); out.countdown = c._code;
c.hass = states("disarmed"); out.disarmed = c._code;
type("12"); let dots = null; c._updateDots = () => {{ dots = c._code.length; }}; c.disconnectedCallback(); out.gone = c._code; out.dots = dots;
console.log(JSON.stringify(out));
""")
    assert out == {"soon": "99", "typing": "991", "left": "", "asleep": "1234", "countdown": "1234", "disarmed": "", "gone": "", "dots": 0}


def test_the_panel_reads_bypassed_contacts_and_visits():
    out = node(f"""
load({json.dumps(str(ROOT / "www" / "js" / "state.js"))}, `
;globalThis.read = (s) => {{ S = s; return {{ byp: isBypassed({{ entity: "b.window" }}), other: isBypassed({{ entity: "b.door" }}),
  door: contactTrigger({{ entity: "b.door" }}), window: contactTrigger({{ entity: "b.window" }}), mode: armedMode(), label: ALARM[S.alarm.state]?.[0] }}; }};`);
const engine = {{ arm_mode: "armed_night", contacts_watched: ["b.door"], lost: [] }};
console.log(JSON.stringify([
  ctx.read({{ alarm: {{ state: "armed_away", bypassed_sensors: ["b.window"] }}, engine }}),
  ctx.read({{ alarm: {{ state: "armed_custom_bypass", bypassed_sensors: null }}, engine: {{ ...engine, contacts_watched: [] }} }})]));
""")
    assert out[0] == {"byp": True, "other": False, "door": True, "window": False, "mode": "away", "label": "Away"}
    assert out[1] == {"byp": False, "other": False, "door": False, "window": False, "mode": "night", "label": "Visit"}


def test_an_incident_is_named_by_its_mode():
    out = page("""
js("core", "state");
const name = (arm_mode, incident_night, home_alarm = false) => V("incidentName")({ arm_mode, incident_night, home_alarm });
console.log(JSON.stringify([name("armed_away", false), name("armed_night", true), name("armed_home", true),
  name(null, false, true), name("armed_home", false, true)]));
""")
    assert out == ["Away", "Night", "Home", "Manual", "Manual"]


def test_an_unknown_name_in_the_journal_is_shown_as_it_is():
    """A journal kept from another version may hold a mode or an event the page has no words for."""
    out = page("""
js("core", "state", "events");
const s = { mode: "armed_elsewhere" };
console.log(JSON.stringify([V("sessionName")(s), V("sessionIcon")(s).length > 0,
  V("WHY_TEXT").contact.length > 0, V("WHY_TEXT").camera_person || "camera_person"]));
""")
    assert out == ["Armed", True, True, "camera_person"]


def test_a_section_turned_on_is_saved_with_its_fields():
    """Vigie refuses a garden without its zone: turning it on saves nothing yet, Save sends both."""
    out = node(f"""
const on = {{}}, els = {{}}, sent = [];
const el = (id) => els[id] ||= {{ dataset: {{}}, disabled: id === "cfg-save", setAttribute() {{}}, querySelectorAll: () => [], scrollIntoView() {{}}, classList: {{ toggle() {{}}, add() {{}} }} }};
Object.assign(ctx, {{ $: el, VIEW: "tools", toast() {{}}, sure: async () => true, when: String, CSS: {{ escape: (x) => x }},
  ws: async (m) => {{ if (m.type === "vigie_alarm/config_save") sent.push(JSON.parse(JSON.stringify(m))); return ctx.CFG0; }} }});
Object.assign(ctx.document, {{ addEventListener: (k, f) => (on[k] ||= []).push(f), querySelectorAll: () => [],
  querySelector: (q) => q.includes("data-section") ? {{ closest: () => el("section") }} : null }});
ctx.CFG0 = {{ schema: [{{ key: "garden", path: "garden", kind: "section", optional: true, help: "",
    children: [{{ key: "zone", path: "garden.zone", kind: "text", required: true }}] }}],
  values: {{}}, present: [], off: [], yaml: "", running: true, status: {{ revision: 3, history: [], pending: [] }} }};
load({json.dumps(str(ROOT / "www" / "js" / "config.js"))}, "\\n;CFG = CFG0; globalThis.edit = (p, v) => {{ cfgEdits[p] = v; }};");
const click = (t) => Promise.all(on.click.map((f) => f({{ preventDefault() {{}}, target: {{ closest: (q) => q.includes("#cfg-editor button") ? t : null, matches: () => false }} }})));
(async () => {{
  await click({{ dataset: {{ section: "garden", to: "on" }} }});
  const shown = els["cfg-editor"].innerHTML.includes("garden.zone"), before = sent.length;
  ctx.edit("garden.zone", "yard");
  const saving = click({{ id: "cfg-save", dataset: {{}} }}), frozen = els["cfg-editor"].inert;  // nothing typed meanwhile is lost
  await saving;
  console.log(JSON.stringify({{ inert: [frozen, els["cfg-editor"].inert], shown, before, open: els.section.open, sent: sent.map((m) => Object.entries(m.changes)) }}));
}})();
""")
    assert out == {"inert": [True, False], "shown": True, "before": 0, "open": True, "sent": [[["garden", {}], ["garden.zone", "yard"]]]}


def test_sections_turned_off_wait_for_save_while_something_is_to_fix():
    """An empty garden and an empty whatsapp: turning one off alone would be refused because of the other."""
    out = node(f"""
const els = {{}}, on = {{}}, sent = [];
const el = (id) => els[id] ||= {{ dataset: {{}}, disabled: id === "cfg-save", setAttribute() {{}}, querySelectorAll: () => [], classList: {{ toggle() {{}}, add() {{}} }} }};
Object.assign(ctx, {{ $: el, VIEW: "tools", toast() {{}}, when: String, sure: async () => true,
  ws: async (m) => {{ if (m.type === "vigie_alarm/config_save") sent.push(JSON.parse(JSON.stringify(m)).changes); return ctx.CFG0; }} }});
Object.assign(ctx.document, {{ addEventListener: (k, f) => (on[k] ||= []).push(f), querySelectorAll: () => [], querySelector: () => null }});
ctx.CFG0 = {{ schema: [], values: {{}}, present: [], off: [], yaml: "", running: true, status: {{ revision: 3, history: [], warnings: ["garden: x", "whatsapp: x"] }} }};
load({json.dumps(str(ROOT / "www" / "js" / "config.js"))}, "\\n;CFG = CFG0; globalThis.fixed = () => {{ CFG = {{ ...CFG0, status: {{ revision: 4, history: [] }} }}; }};");
const click = (t) => Promise.all(on.click.map((f) => f({{ preventDefault() {{}}, target: {{ closest: (q) => q.includes("#cfg-editor button") ? t : null, matches: () => false }} }})));
(async () => {{
  await new Promise((ok) => setTimeout(ok, 20));  // the page's own first load is over
  const garden = {{ closest: () => null, dataset: {{ section: "garden", to: "remove" }} }};
  await click(garden); await click({{ closest: () => null, dataset: {{ section: "whatsapp", to: "remove" }} }});
  const before = sent.length, shown = garden.textContent;
  await click({{ id: "cfg-save", dataset: {{}} }});
  ctx.fixed(); els["cfg-save"].disabled = true;
  await click({{ dataset: {{ section: "drive", to: "remove" }} }});  // nothing to fix: at once
  console.log(JSON.stringify([before, shown, sent]));
}})();
""")
    assert out == [0, "Off once saved", [{"garden": None, "whatsapp": None}, {"drive": None}]]


def test_the_settings_show_what_to_change_as_text():
    out = node(f"""
const els = {{}}, on = {{}}, sent = [];
const el = (id) => els[id] ||= {{ dataset: {{}}, disabled: id === "cfg-save", setAttribute() {{}}, querySelectorAll: () => [], classList: {{ toggle() {{}}, add() {{}} }} }};
Object.assign(ctx, {{ $: el, VIEW: "tools", toast() {{}}, when: String, esc: (x) => String(x).replace(/</g, "&lt;"),
  ws: async (m) => {{ if (m.type === "vigie_alarm/config_save") sent.push(JSON.parse(JSON.stringify(m))); return ctx.CFG0; }} }});
Object.assign(ctx.document, {{ addEventListener: (k, f) => (on[k] ||= []).push(f), querySelectorAll: () => [], querySelector: () => null }});
ctx.CFG0 = {{ schema: [], values: {{}}, present: [], off: [], yaml: "", running: true, status: {{ revision: 3, history: [] }} }};
load({json.dumps(str(ROOT / "www" / "js" / "config.js"))}, "\\n;globalThis.show = (s) => {{ CFG = {{ ...CFG0, status: {{ ...CFG0.status, ...s }} }}; renderConfig(); return $('cfg-editor').innerHTML; }};");
const click = (t) => Promise.all(on.click.map((f) => f({{ preventDefault() {{}}, target: {{ closest: (q) => q.includes("#cfg-editor button") ? t : null, matches: () => false }} }})));
(async () => {{
  const none = ctx.show({{}}), some = ctx.show({{ warnings: ["zones.<b>x: old"], outdated: false }}), old = ctx.show({{ warnings: ["a"], outdated: true }});
  await click({{ id: "cfg-renew", dataset: {{}} }});
  console.log(JSON.stringify([none.includes("cfg-warnings"), some.includes("<li>zones.&lt;b>x: old</li>"), some.includes("cfg-renew"), old.includes("cfg-renew"), sent]));
}})();
""")
    assert out[:4] == [False, True, False, True]
    assert out[4] == [{"type": "vigie_alarm/config_save", "revision": 3, "changes": {}}]


# A few elements, enough for the page's scripts run alone: `$(id)`, children, text.
DOM = """
const els = {}, timers = [], mk = (id) => ({ id, children: [], dataset: {}, style: {}, textContent: "", innerHTML: "", hidden: false,
  className: "", classList: { on: {}, toggle(c, v) { this.on[c] = !!v; }, add(c) { this.on[c] = true; }, remove(c) { this.on[c] = false; } },
  setAttribute(k, v) { this[k] = v; }, addEventListener() {},
  append(...xs) { xs.forEach((x) => { this.children.push(x); x.parent = this; }); }, remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); } });
Object.assign(ctx.document, { body: mk("body"), createElement: () => mk(), getElementById: (id) => els[id] ||= mk(id), querySelectorAll: () => [],
  querySelector: () => null, addEventListener() {} });
Object.assign(ctx, { setTimeout: (f, ms) => (timers.push([f, ms]), timers.length), clearTimeout() {}, addEventListener() {}, structuredClone });
delete ctx.ic; delete ctx.esc;
const js = (...files) => files.forEach((f) => load(JS + "/" + f + ".js"));
const V = (code) => vm.runInContext(code, ctx);  // a const or let of the page
const settle = () => new Promise((ok) => setImmediate(ok));
"""


def page(script):
    return node(f"const JS = {json.dumps(str(ROOT / 'www' / 'js'))};" + DOM + script)


def test_every_settings_section_has_a_group_and_an_icon():
    from vigie_core.schema import SCHEMA

    out = page("""
ctx.VIEW = "live";
js("core", "config");
console.log(JSON.stringify([V("CFG_GROUPS").flatMap((g) => Object.entries(g.icons)), Object.keys(V("MDI"))]));
""")
    icons, known = out
    assert sorted(k for k, _ in icons) == sorted(n.key for n in SCHEMA)  # each once, none unknown
    assert {i for _, i in icons} <= set(known)


def test_someone_s_type_decides_which_fields_show():
    from vigie_core.schema import node_at

    item = json.dumps(node_at("access").to_json()["item"])
    out = page(f"""
ctx.VIEW = "live";
js("core", "config");
ctx.ITEM = {item};
V("CFG = {{ schema: [], values: {{}}, present: [], off: [] }}");
const shown = (type) => [...V(`cfgTree(ITEM, ${{JSON.stringify(type ? {{ type }} : null)}}, "")`).matchAll(/data-key="(\\w+)" data-path="[^"]*"(?: data-types="[^"]*"( hidden)?)?/g)]
  .filter((m) => !m[2]).map((m) => m[1]);
console.log(JSON.stringify([null, "resident", "visitor", "google"].map(shown)));
""")
    assert out == [["name", "type", "code"], ["name", "type", "presence", "code", "notify", "duress_code"],
                   ["name", "type", "presence", "code", "stay"], ["name", "type", "code"]]


def test_a_section_in_no_group_is_still_shown():
    out = page("""
ctx.VIEW = "live";
js("core", "config");
V(`CFG = { schema: ["panel", "brand_new", "zones"].map((k) => ({ key: k, path: k, kind: "text" })), values: {}, present: [], off: [] }`);
const html = V("cfgForm()");
console.log(JSON.stringify([...html.matchAll(/<h3>(.*?)<|data-sec="(.*?)"/g)].map((m) => m[1] || m[2])));
""")
    assert out == ["The house", "zones", "General", "panel", "Other", "brand_new"]


LOST = "{ type: 'result', success: false, error: { code: 3, message: 'Connection lost' } }"


def test_a_failed_action_says_why_and_stays_until_dismissed():
    """Home Assistant's connection rejects with a number, a whole answer or its error: words for each."""
    out = page(f"""
js("core");
let flags = 0;
Object.assign(ctx, {{ S: {{}}, load() {{}}, renderFlags() {{ flags++; }} }});
const go = (err) => V("run")("Sounds muted", async () => {{ if (err !== undefined) throw err; }});
(async () => {{
  const said = [];
  for (const e of [3, {LOST}, {{ code: "not_armed", message: "Refused <b>" }}, new Error("broken"), "text", {{ code: "odd" }}, {{}}, null]) said.push(ctx.errText(e));
  await go(3); await go({LOST}); await go({{ code: "x", message: "Refused <b>" }}); await go();
  timers.forEach(([f]) => f());  // every timer: nothing goes by itself
  const fails = els.fails.children, shown = fails.map((f) => f.children[0].textContent.replace(/^[\\d:]+ · /, ""));
  const html = fails.map((f) => f.children[0].innerHTML).join("");
  fails[0].children[1].onclick();
  console.log(JSON.stringify({{ said, shown, html, left: fails.length, flags }}));
}})();
""")
    lost = "Connection to Home Assistant lost"
    assert out["said"] == [lost, lost, "Refused <b>", "broken", "text", "Unknown error (odd)", "Unknown error", "Unknown error"]
    maybe = f"Sounds muted: {lost}. It may not have been done: check"
    assert out["shown"] == [maybe, maybe, "Sounds muted: Refused <b>"]  # as text: no HTML
    assert out["html"] == "" and out["left"] == 2 and out["flags"] == 3


def test_without_vigie_the_page_says_the_alarm_is_off():
    out = page(f"""
js("core", "state");
let answer = {{ alarm: {{ state: "armed_away" }} }}, asked = 0;
Object.assign(ctx, {{ showFeatures() {{}}, fillSelects() {{}}, render() {{}}, renderFlags() {{}}, periodFetchRange: () => null,
  journalTab: "", selectedSession: null, liveSubscribe() {{}}, liveRetry() {{}}, MON: {{}},
  hassConnection: {{ conn: {{ subscribeEvents: async () => () => {{}}, sendMessagePromise: async (m) => {{ if (answer.code) throw answer; return answer; }} }} }} }});
ctx.parent = {{ hassConnection: ctx.hassConnection }};
js("link", "alarm", "boot");
const seen = () => ({{ error: els.error.textContent, off: !!ctx.document.body.classList.on.stopped, pill: els["h-alarm"]?.innerHTML.includes("Alarm off") || false,
  verdict: els["s-verdict"]?.innerHTML.includes("the alarm is off") || false }});
(async () => {{
  await settle(); const out = [seen()];
  answer = {{ code: "not_running", message: "Vigie isn't running: the alarm is off" }};
  await ctx.load(); out.push(seen());
  await V("run")("House privacy on", async () => {{ asked++; }});
  out.push(els.fails.children.map((f) => f.children[0].textContent.slice(11)), asked);
  answer = {{ alarm: {{ state: "armed_away" }} }};
  await ctx.load(); out.push(seen().off, seen().error);
  answer = {{ code: "unknown_command", message: "Unknown command." }};  // Home Assistant starting: Vigie isn't there yet
  await ctx.load(); out.push(seen().off, seen().error);
  answer = 3; Object.assign(ctx.hassConnection.conn, {{ sendMessagePromise: async () => {{ throw 3; }} }});
  await ctx.load(); out.push(seen().off, seen().error);  // the connection cut: still what was known last
  console.log(JSON.stringify(out));
}})();
""")
    why = "Vigie isn't running: the alarm is off"
    assert out == [{"error": "", "off": False, "pill": False, "verdict": False}, {"error": why, "off": True, "pill": True, "verdict": True},
                   [f"House privacy on: {why}"], 0, False, "",
                   True, "Vigie isn't loaded: the alarm is off. Home Assistant may still be starting",
                   True, "Error: Connection to Home Assistant lost"]


LIVE = """
js("core", "state", "live");
Object.assign(ctx, { HD_ONLY: false, scheduleCams() {}, Image: class {}, conn: { subs: 0, open: 0, refuse: false,
  async subscribeMessage(cb) { this.subs++; if (this.refuse) throw { code: "unknown_command", message: "Unknown command." }; this.open++; this.cb = cb; return async () => { this.open--; }; } } });
ctx.parent = { hassConnection: { conn: ctx.conn } };
const { conn } = ctx, step = async (ms) => { now += ms; ctx.liveRetry(); await settle(); };
const cams = (...list) => V("(x) => { S = x; }")({ cameras: list.map(([room, captured, privacy]) => ({ room, images: { captured }, privacy: { state: privacy || "off" }, timing: { every: 3, direct: 3, hd: 8, hd_every: 10 } })) });
const push = (room, t = now / 1000) => conn.cb({ room, kind: "direct", t, url: "u" });
"""


def test_the_live_images_are_subscribed_to_again():
    out = page(LIVE + """
(async () => {
  const out = {};
  cams(["a", true], ["b", true], ["c", false, "on"]);
  conn.refuse = true; await ctx.liveSubscribe(true);
  for (let i = 0; i < 10; i++) await step(3000);  // 30 s refused, at each 3 s poll
  out.refused = conn.subs;
  conn.refuse = false; await step(15000); out.back = [conn.subs, conn.open];
  for (let i = 0; i < 20; i++) { push("a"); await step(3000); }  // one camera down, the other alive: Vigie answers
  out.oneDown = [conn.subs, conn.open, ctx.liveStale("a"), ctx.liveStale("b")];
  const last = now / 1000 - 3;
  let dimmed = true;
  for (let i = 0; i < 20; i++) { await step(3000); push("a", last); if (i > 7) dimmed &&= ctx.liveStale("a"); }  // all quiet: Vigie reloaded, or every camera down
  out.quiet = [conn.subs, conn.open]; out.dimmed = dimmed;  // the same image sent again isn't news
  const n = conn.subs;
  ctx.document.hidden = true; ctx.liveSubscribe(false); await settle(); await step(60000); out.hidden = [conn.subs - n, conn.open];
  ctx.document.hidden = false; await step(60000); out.left = conn.subs - n;  // the page gone (pagehide): not made again
  cams(["c", false, "on"]); await ctx.liveSubscribe(true); const m = conn.subs;
  await step(60000); await step(60000); out.private = [conn.subs - m, conn.open];
  console.log(JSON.stringify(out));
})();
""")
    assert out.pop("quiet") == [8, 1]  # 60 s silent: after 16 s, then every 15 s: never two at once
    assert out == {"refused": 3, "back": [4, 1], "oneDown": [4, 1, False, True], "dimmed": True, "hidden": [0, 0],
                   "left": 0, "private": [0, 1]}


def test_pictures_are_signed_again_once_home_assistant_is_back():
    """Home Assistant signs with a new secret at each start: the URLs signed before are refused (401)."""
    out = page("""
js("core", "footage");
let run = 1; const on = {}, gone = [];
const conn = { addEventListener: (k, f) => { on[k] = f; }, removeEventListener: (k) => { delete on[k]; },
  sendMessagePromise: async (m) => ({ path: encodeURI(m.path) + "?authSig=" + run }) };
Object.assign(ctx, { parent: { hassConnection: Promise.resolve({ conn }) }, addEventListener: (k, f) => gone.push(f), scheduleCams() {} });
(async () => {
  const out = {}, sign = () => ctx.mediaUrl("/media/cameras/a b.jpg");
  out.first = await sign(); run = 2; out.kept = await sign();
  V("STILL").a = { url: "/api/still?authSig=1", t: 5, failed: 7 };
  on.ready(); out.now = ctx.signedNow("/media/cameras/a b.jpg", false); await settle();
  out.back = await sign(); out.still = [V("STILL").a.url, V("STILL").a.failed];
  run = 3; now += 3600e3;  // drawn over an hour ago
  out.drawn = await ctx.resigned("http://ha:8123/media/media/cameras/a%20b.jpg?authSig=2");
  out.other = await ctx.resigned("http://ha:8123/local/x.jpg");
  gone.forEach((f) => f()); out.left = Object.keys(on);
  console.log(JSON.stringify(out));
})();
""")
    url = "/media/media/cameras/a%20b.jpg?authSig="
    assert out == {"first": url + "1", "kept": url + "1", "now": "", "back": url + "2", "still": ["", 0],
                   "drawn": url + "3", "other": "http://ha:8123/local/x.jpg", "left": []}


def test_how_a_frigate_detection_reads():
    out = page("""
js("core", "events");
const say = (ev) => [ctx.camStatusMeta(ev).label, ctx.camExtraInfo(ev)];
console.log(JSON.stringify({
  alone: say({ source: "frigate", label: "person", status: "trace", mode: "recording", why: "recording", frigate_id: "1" }),
  checked: say({ frigate_id: "1", frigate_label: "person", status: "pet", mode: "llm", why: "sensor_llm", sensor_name: "Occupancy", frames: ["a"],
    verdict: { model: "m", human: false } }),
  pictures: say({ frigate_id: "1", frigate_label: "person", status: "trace", mode: "evidence", why: "sensor_cooldown", frames: ["a"] }),
  own: say({ status: "trace", mode: "recording", why: "recording" }),
  typed: say({ status: "trace", mode: "recording", why: "recording", detected: "person" }) }));
""")
    assert out == {"alone": ["Frigate · person", "Detected by Frigate"],
                   "checked": ["Pet", "Occupancy · checked by the LLM · detected by Frigate · m"],
                   "pictures": ["Frigate · person", "LLM skipped: cooldown · detected by Frigate"],
                   "own": ["Recording", "Camera's own recording"],
                   "typed": ["Recording · person", "Camera's own recording"]}


def test_a_frigate_error_hides_the_footage_for_a_minute_only():
    out = page("""
js("core", "timeline", "footage");
let down = true; const asked = [];
Object.assign(ctx, { S: { cameras: ["a", "b"].map((room) => ({ room, frigate: { instance: "frigate", camera: room } })) },
  tlRange: () => [now / 1000 - 3 * 3600, now / 1000], nowS: () => now / 1000, renderCams() {}, ws: async (m) => {
    asked.push(m.camera);
    if (down && m.camera === "a") throw { code: "unknown_error" };
    return [{ start_time: m.after, end_time: m.before }]; } });
const round = async () => { ctx.ensureFootage(); for (let i = 0; i < 20; i++) { await settle(); timers.splice(0).forEach(([f]) => f()); } };
const at = now / 1000 - 3600, seen = () => [V("hasFootage")("a", at), V("footMaybe")("a", at), V("hasFootage")("b", at)];
(async () => {
  await round(); const out = [asked.join(""), seen()];
  now += 50e3; await round(); out.push(asked.join(""));
  now += 11e3; down = false; await round(); out.push(asked.join(""), seen());
  console.log(JSON.stringify(out));
})();
""")
    assert out[0] == "ab" and out[1] == [False, True, True]  # not read, so not said missing; the other camera's read
    assert out[2].count("a") == 1 and out[3].count("a") == 2 and out[4] == [True, True, True]


def test_a_footage_player_stopped_while_the_token_refreshes_is_not_made():
    out = page("""
js("core", "timeline", "footage");
let made = 0, refreshed; class Hls { constructor() { made++; } on() {} loadSource() {} attachMedia() {} destroy() {}
  static isSupported() { return true; } } Hls.Events = { ERROR: "e" };
ctx.Hls = Hls;
const video = () => ({ addEventListener() {}, remove() {} });
Object.assign(ctx, { S: { cameras: [] }, tlRange: () => [now / 1000 - 3600, now / 1000], nowS: () => now / 1000,
  PLAY: { speed: 1 }, loadHls: async () => Hls, ws: async () => ({ url: "/x" }),
  haAuth: async () => ({ expired: true, accessToken: "t", refreshAccessToken: () => new Promise((ok) => { refreshed = ok; }) }) });
ctx.document.createElement = video; ctx.document.querySelector = () => null;
(async () => {
  const out = [];
  for (const stop of [true, false]) {
    const p = V("vidLoad")("a", now / 1000 - 600); await settle(); await settle();
    if (stop) V("vidDrop")("a");
    refreshed(); await p; out.push(made);
  }
  console.log(JSON.stringify(out));
})();
""")
    assert out == [0, 1]


def test_a_long_footage_is_asked_in_playlists_frigate_can_make():
    """Frigate fails on a playlist of more than 1080 segments (3 h): from a moment 5 h ago, the first ends well before, and the next goes on from there."""
    out = page("""
ctx.matchMedia = () => ({ matches: false, addEventListener() {} });
for (const id of ["tl-step", "hd-only", "tl-period"]) Object.assign(ctx.document.getElementById(id), { before() {}, after() {} });
ctx.zoomBarRoom = () => null; ctx.filmWide = () => 60;
js("core", "timeline", "footage", "playback");
class Hls { constructor() { this.config = {}; } on() {} loadSource() {} attachMedia() {} destroy() {} static isSupported() { return true; } }
Hls.Events = { ERROR: "e" };
const asked = [], T = now / 1000, video = () => ({ addEventListener() {}, remove() {}, pause() {}, play: async () => {}, paused: true, currentTime: 0, classList: { toggle() {}, remove() {} } });
Object.assign(ctx, { S: { cameras: [{ room: "a", frigate: { instance: "f", camera: "a" } }] }, tlRange: () => [T - 18000, T], nowS: () => T,
  loadHls: async () => Hls, haAuth: async () => null, ws: async (m) => { asked.push([m.start - T, m.end - T]); return { url: "/x" }; }, view: { a: { cap: {} } } });
ctx.document.createElement = video; ctx.document.querySelector = () => null;
V("FOOT").by.a = { spans: [[T - 18000, T]], seen: [[T - 18000, T]] };
const PLAY = V("PLAY"), FV = V("FV");
(async () => {
  Object.assign(PLAY, { on: true, rooms: ["a"], at: T - 18000, speed: 1 });
  V("playVid")("a"); await settle(); await settle();
  FV.a.ready = true; FV.a.waiting = false;
  PLAY.at = T - 18000 + 3600; V("playVid")("a"); await settle();  // halfway: nothing new
  PLAY.at = FV.a.e - 2; V("playVid")("a"); await settle(); await settle();
  V("vidDrop")("a");
  console.log(JSON.stringify(asked));
})();
""")
    assert out == [[-18000, -10800], [-10802, -3602]]


def test_the_latest_footage_is_read_once_a_minute():
    out = page("""
js("core", "timeline", "footage");
const asked = [];
Object.assign(ctx, { S: { cameras: [{ room: "a", frigate: { instance: "frigate", camera: "a" } }] }, renderCams() {},
  tlRange: () => [now / 1000 - 3 * 3600, now / 1000], nowS: () => now / 1000,
  ws: async (m) => { asked.push(m.before - m.after); return [{ start_time: m.after, end_time: m.before }]; } });
const round = async () => { ctx.ensureFootage(); for (let i = 0; i < 20; i++) { await settle(); timers.splice(0).forEach(([f]) => f()); } };
(async () => {
  await round(); const out = [asked.length];
  for (let i = 0; i < 19; i++) { now += 3e3; await round(); }  // the polls of the next 57 s
  out.push(asked.length);
  now += 6e3; await round(); out.push(asked.length, asked.at(-1), V("hasFootage")("a", now / 1000 - 700));
  console.log(JSON.stringify(out));
})();
""")
    assert out[:3] == [1, 1, 2] and 600 <= out[3] <= 670 and out[4]  # then the last 10 min, and what passed since


CLIPS = """
ctx.matchMedia = () => ({ matches: false, addEventListener() {} });
for (const id of ["tl-step", "hd-only", "tl-period"]) Object.assign(ctx.document.getElementById(id), { before() {}, after() {} });
ctx.zoomBarRoom = () => null; ctx.cardOf = (room) => ctx.S.cameras.find((c) => c.room === room);
js("core", "timeline", "footage", "playback");
const rec = (t, a, b, path) => ({ t, why: "recording", clip: [a, b], video: path });
const yard = { room: "yard", clips: true, capture: true, captures: [{ t0: 0, t1: null }],
  history: [rec(105, 100, 140, "/media/1.mp4"), rec(136, 136, 180, "/media/2.mp4"), { t: 300, why: "recording", video: "/media/3.mp4" }, rec(503, 500, 540, "/media/4.mp4")] };
ctx.S = { cameras: [yard, { room: "hall", clips: true, frigate: { instance: "f", camera: "hall" }, history: yard.history }, { room: "plain", capture: true, history: [] }] };
"""


def test_a_cameras_own_clips_are_its_footage():
    out = page(CLIPS + """
const at = (t) => V("clipAt")(yard, t)?.path || null;
const hall = ctx.S.cameras[1], start = V("clipStart"), has = V("hasFootage");
console.log(JSON.stringify({ at: [99, 100, 135, 138, 180, 310, 520].map(at), next: V("clipAfter")(yard, 180).path, none: V("clipAfter")(yard, 500),
  start: [start("yard", 105), start("yard", 300), start("yard", 7)], has: [has("yard", 120), has("yard", 200), has("plain", 120)],
  hall: [V("clipAt")(hall, 120), has("hall", 120), start("hall", 105)], rec: V("recRooms")(), spans: V("footSpans")("yard") }));
""")
    assert out["at"] == [None, "/media/1.mp4", "/media/1.mp4", "/media/2.mp4", None, None, "/media/4.mp4"]  # overlapping: the last started
    assert out["next"] == "/media/4.mp4" and out["none"] is None
    assert out["start"] == [100, 300, 7]  # a clip's first second; no span known, no such event: the moment itself
    assert out["has"] == [True, False, False]
    assert out["hall"] == [None, False, 105]  # Frigate records it too: Frigate's footage plays, not its clips
    assert out["rec"] == ["yard", "hall", "plain"] and out["spans"] == [[100, 140], [136, 180], [500, 540]]


def test_clips_that_are_no_event_play_too():
    out = page(CLIPS + """
Object.assign(yard, { history: yard.history.slice(0, 1), footage: [{ clip: [500, 540], video: "/media/4.mp4" }] });
const pct = (t) => t / 10, marks = V("clipMarks")(yard, 0, 1000, pct);
console.log(JSON.stringify({ at: [120, 520, 600].map((t) => V("clipAt")(yard, t)?.path || null), next: V("clipAfter")(yard, 140).a,
  marks, wide: V("clipMarks")(yard, 490, 560, (t) => t - 490), frigate: V("clipMarks")({ ...yard, frigate: {} }, 0, 1000, pct) }));
""")
    assert out["at"] == ["/media/1.mp4", "/media/4.mp4", None] and out["next"] == 500
    assert out["marks"].count("ownclip") == 1 and "left:50.00%" in out["marks"] and 'data-t="500"' in out["marks"]
    assert " pick" not in out["marks"] and " pick" not in out["wide"] and out["frigate"] == ""


def test_a_clip_the_browser_cant_play_leaves_the_capture():
    out = page(CLIPS + """
const on = {}, video = { style: {}, videoWidth: 4, videoHeight: 3, addEventListener: (e, f) => { (on[e] = on[e] || []).push(f); }, pause() {}, remove() {}, removeAttribute() {}, load() {} };
ctx.document.createElement = () => video; ctx.document.querySelector = () => null;
ctx.ws = async () => ({ path: "/signed" });
(async () => {
  const PLAY = V("PLAY"); Object.assign(PLAY, { speed: 1, at: 120 });
  const out = [V("wantsVid")("yard")];
  await V("clipLoad")("yard", V("clipAt")(yard, 120));
  on.loadedmetadata.forEach((f) => f()); out.push(video.src, video.currentTime);
  on.error.forEach((f) => f()); out.push(V("wantsVid")("yard"));
  PLAY.at = 520; out.push(V("wantsVid")("yard"));  // the next one is tried
  PLAY.speed = 15; out.push(V("wantsVid")("yard"));  // that fast: the capture's images
  console.log(JSON.stringify(out));
})();
""")
    assert out == [True, "/signed", 20, False, True, False]


# The page's clock and period around the player: T is now; a period of an hour ending 2 h before it.
PLAYING = CLIPS + """
const T = Math.floor(now / 30000) * 30, moved = [];
let period = [T - 10800, T - 7200];
const PLAY = V("PLAY"), PERIOD = { last: false };
Object.assign(yard, { clips: false, captures: [{ t0: T - 86400, t1: null }] });
Object.assign(ctx, { PERIOD, nowS: () => Math.floor(now / 30000) * 30, tlRange: () => period, performance: { now: () => now }, view: { yard: { cap: { at: 0, i: -1 } } }, renderCams() {}, filmWide: () => 90 * PLAY.speed,
  periodHold(t, o) { const [a, b] = period, len = Math.max(b - a, o.min); if (t >= a && t <= b) return; const e = Math.min(T, t + len / 2); period = [e - len, e]; moved.push(o.playing); } });
V("playImg = () => false; capGoto = (room, at) => { PLAY.at = at; }");
const at = (t, speed = 1) => { Object.assign(PLAY, { on: true, paused: false, at: t, rooms: ["yard"], speed, last: now, hold: false, grab: false }); };
const tick = (s) => { now += s * 1000; ctx.playTick(); now -= s * 1000; };
"""


def test_playing_goes_past_the_period():
    """A session's period or one chosen: the clock leaves it on either side, and it follows, its length kept."""
    out = page(PLAYING + """
const out = {}, look = () => [PLAY.on, PLAY.at - T, ...period.map((x) => x - T)];
at(T - 7201); tick(2); out.after = look();
period = [T - 10800, T - 7200]; at(T - 10799); ctx.playSkip("yard", -1); out.before = look();
period = [T - 10800, T - 7200]; at(T - 7201); PLAY.grab = true; PLAY.at = T - 7000; tick(0); out.dragged = look(); PLAY.grab = false; tick(0); out.released = look();
period = [T - 7500, T - 7200]; at(T - 7201, 240); tick(1); out.fast = look();
out.moved = moved.every(Boolean);
period = [T - 3600, T]; at(T - 1); tick(2); out.now = look();
PERIOD.last = true; at(T - 3630); moved.length = 0; tick(0); out.live = [moved.length]; at(T - 3700); tick(0); out.live.push(moved.length);
console.log(JSON.stringify(out));
""")
    assert out["after"] == [True, -7199, -8999, -5399]
    assert out["before"] == [True, -10804, -12604, -9004]
    assert out["dragged"] == [True, -7000, -10800, -7200] and out["released"] == [True, -7000, -8800, -5200]
    assert out["fast"] == [True, -6961, -21600, 0]  # long enough not to move again at once
    assert out["moved"] and out["now"][:2] == [False, 0]  # it stops now, nowhere else
    assert out["live"] == [0, 1]  # its start slides with now: a little behind it, still live


def test_the_arrow_keys_skip_while_playing():
    """Playing or paused; one skip every 150 ms while held; not playing, or with a modifier: the page's own steps."""
    out = page(PLAYING + """
const out = [], key = (k, o = {}) => { let stopped = false; const r = ctx.playArrow({ key: k, preventDefault() { stopped = true; }, ...o }, o.room || "yard"); out.push([r, stopped, PLAY.at - T]); };
at(T - 9000, 2); PLAY.paused = true;
key("ArrowLeft"); key("ArrowRight"); key("ArrowRight", { repeat: true });
now += 150; PLAY.last = now; key("ArrowRight", { repeat: true });
key("ArrowRight", { altKey: true }); key("ArrowRight", { room: "plain" });
PLAY.on = false; key("ArrowRight");
console.log(JSON.stringify(out));
""")
    assert out == [[True, True, -9010], [True, True, -9000], [True, True, -9000], [True, True, -8990]] + [[False, False, -8990]] * 3


def test_an_empty_stretch_is_skipped_past_the_period_too():
    """To the next recording, wherever it is; never over footage that isn't read yet."""
    out = page(PLAYING + """
const FOOT = V("FOOT"), skip = V("skipTo"), out = [];
yard.captures = [{ t0: T - 9000, t1: T - 8000 }, { t0: T - 3000, t1: null }];
at(T - 7900);
out.push(skip(T - 7900) - T);
yard.frigate = { instance: "f", camera: "yard" };
FOOT.by.yard = { spans: [], seen: [[T - 9000, T - 5000]], failed: 0 };
out.push(skip(T - 7900) - T, skip(T - 5000), skip(T - 4000));
FOOT.by.yard.failed = now; out.push(skip(T - 4000) - T);
FOOT.by.yard = { spans: [], seen: [[T - 9000, T]], failed: 0 }; out.push(skip(T - 4000) - T);
yard.captures.pop(); out.push(skip(T - 4000));
console.log(JSON.stringify(out));
""")
    assert out == [-3000, -5000, None, None, -3000, -3000, None]


def test_a_tooltip_shows_its_text_as_written():
    """data-tip is text, a help's <…> included; data-tip-html (an event, a session, an entity) escapes what it is given."""
    out = page("""
ctx.SETUP = null;
js("core", "state", "events", "tooltip", "timeline", "journal", "setup");
Object.assign(ctx, { nowS: () => now / 1000, innerWidth: 900, innerHeight: 900 });
const el = (dataset) => ({ dataset, getBoundingClientRect: () => ({ left: 0, width: 1, bottom: 1, top: 1 }) });
const tip = els.tip, X = '<img src=x onerror=go()>', out = [];
ctx.showTip(el({ tip: "switch.<id>_alarm\\n<b>" })); out.push(tip.textContent, tip.innerHTML, tip.classList.on.text);
ctx.showTip(el({ tipHtml: "<b>x</b>" })); out.push(tip.innerHTML, tip.classList.on.text);
V("(x) => { S = x; }")({ contacts: [], cameras: [], zone_info: [{ key: "z", name: X, icon: X }], sessions: [] });
const ses = { id: "s", mode: X, started: 1, ended: 9, incidents: [] };
const rich = [ctx.tlTip({ t: 1, status: X, sensor_name: X, why: X, source: X, error: X, verdict: { human: true, confidence: 1, description: X, changes: X, model: X } }),
  ctx.tlTip({ t: 1, mode: "contact", contacts: [{ entity: X, label: X, state: X, t: 1 }] }), ctx.tlTip({ t: 1, mode: "area", area: X, msg: X, alarm: X, event: X, siren: X }),
  ctx.segTip(ses, { t0: 1, t1: 9, span: null }), ctx.segTip(ses, { t0: 1, t1: 9, span: { kind: "visit", by: X } }),
  V("entityName")({ entity: X, state: X, since: 1 }, X)];
for (const kind of ["alarm", "contact", "garden", "tamper", "summary", "?"]) rich.push(ctx.nonCamEventHtml({ kind, t: 1, by: X, mode: X, milestone: X, label: X, alarm: X, event: X, text: X, model: X, msg: X }));
out.push(rich.length, rich.filter((h) => h.includes("<img")).length);
console.log(JSON.stringify(out));
""")
    assert out == ["switch.<id>_alarm\n<b>", "", True, "<b>x</b>", False, 12, 0]


def test_every_icon_the_page_draws_is_embedded():
    """ic() of a name outside MDI draws nothing."""
    www = ROOT / "www"
    known = set(page('js("core"); console.log(JSON.stringify(Object.keys(V("MDI"))));'))
    names = set(re.findall(r'data-ic="([^"]+)"', (www / "panel.html").read_text()))
    for f in (www / "js").glob("*.js"):
        for args in re.findall(r"\bic\(([^()]*)\)", f.read_text()):
            names |= set(re.findall(r'(?:^|[?:|]\s*)"([a-z0-9-]+)"', args))
    out = page("""
js("core", "state", "events");
V("(x) => { S = x; }")({ contacts: ["window", "sliding", "garage", "door"].map((kind) => ({ entity: kind, label: kind, kind })) });
const drawn = (entity, state) => ctx.contactMeta({ contacts: [{ entity, label: "Fenêtre", state }] }).icon;
const icons = ["window", "sliding", "garage", "door"].flatMap((k) => [drawn(k, "off"), drawn(k, "on")]);
console.log(JSON.stringify([new Set(icons).size, icons.every(Boolean), drawn("gone", "on") === drawn("door", "on"),
  Object.values(V("ALARM")).map((x) => x[2]), Object.values(V("SESSION_ICONS"))]));
""")
    assert out[:3] == [8, True, True]
    assert len(names) > 60 and names | {"shield-outline", *out[3], *out[4]} <= known, sorted((names | set(out[3]) | set(out[4])) - known)


@pytest.mark.parametrize("tag", ["vigie-alarm-keypad-card", "vigie-alarm-keypad-plain"])
def test_the_keypad_says_why_it_was_refused(tag):
    """By the refusal's key, whatever its text; by its exact text without a key; never silently."""
    out = node(f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
const c = new ctx.classes[{json.dumps(tag)}](), out = [];
c._config = {{ entity: "alarm_control_panel.vigie" }}; c._showError = c._render = c._updateDots = () => {{}};
const key = (translation_key, message = "Texte", translation_domain = "vigie_alarm") => ({{ code: "service_validation_error", message, translation_key, translation_domain }});
(async () => {{
  for (const language of ["en", "fr"]) for (const err of [key("code_wrong"), key("code_locked"), key("code_visitor"), key("not_armed"), {{ error: key("code_wrong") }},
    {{ code: "service_validation_error", message: "Validation error: Wrong code" }}, key("code_wrong", "Not ours", "other"), {{ code: "x", message: "Device blocked" }},
    3, {{ error: {{ code: 3, message: "Connection lost" }} }}, {{ code: "unknown_error", message: "" }}, {{}}, undefined]) {{
    c._hass = {{ language, callService: async () => {{ throw err; }} }};
    out.push([await c._call("alarm_disarm", {{ code: "1" }}), c._error]);
  }}
  c._hass.callService = async () => {{}}; out.push([await c._call("alarm_disarm", {{}}), c._error]);
  console.log(JSON.stringify(out));
}})();
""")
    lost, failed = "Connection lost: check the alarm's state", "It failed: check the alarm's state"
    assert out[:13] == [[False, m] for m in ("Wrong code", "Too many tries, try again later", "A visitor's code can't do that", "The alarm is already off",
                                             "Wrong code", "Wrong code", "Not ours", "Device blocked", lost, lost, failed, failed, failed)]
    assert out[13] == [False, "Code incorrect"] and all(not ok and why for ok, why in out[13:26])
    assert out[26] == [True, ""]


# A small DOM, enough for the cards: what they write as innerHTML becomes elements with their attributes, texts and listeners.
CARD_DOM = """
const plain = (s) => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" })[e]);
const ticks = new Map(), felt = [];
class Elt {
  constructor() {
    Object.assign(this, { tag: "", attrs: {}, children: [], text: "", on: {}, style: {}, shadowRoot: null });
    const has = (c) => this.className.split(" ").includes(c);
    const set = (c, on) => { this.className = [...this.className.split(" ").filter((x) => x && x !== c), ...(on ? [c] : [])].join(" "); };
    this.classList = { contains: has, add: (c) => set(c, true), remove: (c) => set(c, false), toggle: (c, on = !has(c)) => set(c, on) };
  }
  get tagName() { return this.tag.toUpperCase(); }
  get id() { return this.attrs.id; }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = v; }
  get dataset() { return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith("data-")).map(([k, v]) => [k.slice(5), v])); }
  get textContent() { return this.tag === "style" ? "" : this.text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.clear(); this.text = String(v); }
  set innerHTML(html) {
    this.clear();
    const open = [this];
    for (const [, end, tag, attrs, text] of html.matchAll(/<(\\/?)([\\w-]+)((?:\\s+[\\w-]+(?:="[^"]*")?)*)\\s*>|([^<]+)/g)) {
      if (end) open.pop();
      else if (tag) {
        const el = ctx.document.createElement(tag);
        for (const [, k, v] of attrs.matchAll(/([\\w-]+)(?:="([^"]*)")?/g)) el.attrs[k] = plain(v || "");
        open.at(-1).append(el);
        open.push(el);
      } else if (text.trim()) open.at(-1).append(Object.assign(new Elt(), { text: plain(text.trim()) }));
    }
  }
  clear() { this.text = ""; this.children.forEach((c) => c.gone()); this.children = []; }
  gone() { this.disconnectedCallback?.(); [...this.children, ...(this.shadowRoot?.children || [])].forEach((c) => c.gone()); }
  append(...els) { for (const el of els) { el.parent = this; this.children.push(el); el.connectedCallback?.(); } }
  remove() { this.gone(); this.parent.children = this.parent.children.filter((c) => c !== this); }
  attachShadow() { return (this.shadowRoot = new Elt()); }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  getElementById(id) { return this.all().find((e) => e.id === id) || null; }
  querySelectorAll(q) {
    const [, attr, value] = q.match(/^\\[([\\w-]+)(?:=(\\w+))?\\]$/) || [];
    return this.all().filter((e) => attr ? attr in e.attrs && (value === undefined || e.attrs[attr] === value) : e.classList.contains(q.slice(1)));
  }
  querySelector(q) { return this.querySelectorAll(q)[0] || null; }
  addEventListener(type, f) { (this.on[type] ||= []).push(f); }
  click() { if (!("disabled" in this.attrs)) (this.on.click || []).forEach((f) => f({ stopPropagation() {} })); }
  dispatchEvent(e) { if (e.type === "haptic") felt.push(e.detail); }
}
class Bubble extends Elt { setConfig(c) { this.config = c; } get textContent() { return this.config.name; } }
let bubble = false, bubbleLoaded;
const loading = new Promise((done) => { bubbleLoaded = () => { bubble = true; ctx.classes["bubble-card"] = Bubble; done(); }; });
Object.assign(ctx, { HTMLElement: Elt, CustomEvent: class { constructor(type, init) { Object.assign(this, { type }, init); } },
  setInterval: (f) => { const id = {}; ticks.set(id, f); return id; }, clearInterval: (id) => ticks.delete(id), requestAnimationFrame() {} });
ctx.customElements.get = (n) => ctx.classes[n];
ctx.customElements.whenDefined = () => loading;
ctx.document.createElement = (tag) => Object.assign(new (ctx.classes[tag] || Elt)(), { tag });
const wait = (s) => { now += s * 1000; [...ticks.values()].forEach((f) => f()); };

// The keypad as its user meets it: `see` what it shows, `press` a key or a button by its words.
const deep = (el) => [...el.children, ...(el.shadowRoot?.children || [])].flatMap((c) => [c, ...deep(c)]);
const calls = [];
let answer = async () => {}, card, language = "en";
const show = (state, attributes = {}, more = {}) => {
  card.hass = { language, callService: (...a) => { calls.push(a); return answer(); },
    states: { ...(state && { "alarm_control_panel.vigie": { state, attributes } }), ...more } };
};
const buttons = () => deep(card).filter((e) => e.classList.contains("act") || "data-arm" in e.attrs || "data-act" in e.attrs);
const see = () => {
  const els = deep(card), words = (id) => els.find((e) => e.id === id)?.textContent;
  const pad = els.find((e) => e.classList.contains("pad"));
  return { buttons: buttons().map((b) => b.textContent), keys: els.filter((e) => "data-key" in e.attrs).length,
    typed: pad ? pad.querySelectorAll(".on").length : null, dots: pad ? pad.querySelector(".dots").children.length : null,
    error: pad ? pad.querySelector(".error").textContent : null, shake: !!pad?.classList.contains("shake"),
    clock: words("time") === undefined ? null : [words("clabel"), words("time"), words("cbelow")],
    busy: els.some((e) => e.classList.contains("busy") || (e.dataset.key === "ok" && "disabled" in e.attrs)) };
};
const press = (...what) => what.forEach((w) => (deep(card).find((e) => e.dataset.key === w) || buttons().find((b) => b.textContent === w)).click());
const type = (code) => press(...code);
const settle = () => new Promise((done) => setTimeout(done));
const make = (tag, config = {}) => { card = ctx.document.createElement(tag); card.setConfig(config); new Elt().append(card); };
"""

KEYPADS = {  # each way a keypad is drawn: (Bubble Card is installed, the element, its configuration)
    "with Bubble Card": (True, "vigie-alarm-keypad-card", {}),
    "bubble: false": (True, "vigie-alarm-keypad-card", {"bubble": False}),
    "without Bubble Card": (False, "vigie-alarm-keypad-card", {}),
    "the plain one alone": (False, "vigie-alarm-keypad-plain", {}),
}


@pytest.fixture(params=KEYPADS.values(), ids=list(KEYPADS))
def keypad(request):
    """Runs a script on a keypad (`out`: what it returns), drawn each way."""
    installed, tag, config = request.param

    def run(script):
        return node(CARD_DOM + f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
if ({json.dumps(installed)}) bubbleLoaded();
const TAG = {json.dumps(tag)}, CONFIG = {json.dumps(config)}, out = {{}};
make(TAG, CONFIG);
(async () => {{ {script}
  console.log(JSON.stringify(out)); }})();
""")
    return run


TARGET = {"entity_id": "alarm_control_panel.vigie"}
SHOWN = {"buttons": [], "keys": 0, "typed": None, "dots": None, "error": None, "shake": False, "clock": None, "busy": False}
PAD = {**SHOWN, "keys": 12, "typed": 0, "dots": 4, "error": ""}


def test_the_keypad_offers_what_the_state_allows(keypad):
    out = keypad("""
const s = now / 1000, at = (k, ...a) => { show(...a); out[k] = see(); };
at("disarmed", "disarmed");
at("arming", "arming", { arm_mode: "armed_away", expires_at: s + 90 });
wait(1); out.later = see().clock;
at("pending", "pending", { arm_mode: "armed_away", expires_at: s + 31 });
at("triggered", "triggered", { arm_mode: "armed_away" });
for (const m of ["armed_home", "armed_night", "armed_away", "armed_vacation"]) at(m, m, { arm_mode: m });
at("visit", "armed_custom_bypass", { arm_mode: "armed_night", visit_limit: s + 3601 });
at("visit_until", "armed_custom_bypass", { arm_mode: "armed_night", visit_until: s + 61, visit_limit: s + 3601 });
at("visit_open", "armed_custom_bypass", { arm_mode: "armed_night" });
for (const x of ["unavailable", "unknown", ""]) at("no " + x, x);
language = "fr"; at("fr", "disarmed");
""")
    assert out["disarmed"] == {**SHOWN, "buttons": ["Night", "Away", "Vacation"]}
    assert out["arming"] == {**SHOWN, "buttons": ["Skip delay", "Cancel"], "clock": ["Arming in", "1:30", ""]}
    assert out["later"] == ["Arming in", "1:29", ""]
    assert out["pending"] == {**PAD, "clock": ["Sirens in", "0:30", ""]}
    assert all(out[k] == PAD for k in ("triggered", "armed_home", "armed_night", "armed_away", "armed_vacation"))
    assert out["visit"] == {**SHOWN, "buttons": ["Arm again"], "clock": ["Ends at the latest in", "1:00:00", "extended while someone moves"]}
    label, left, below = out["visit_until"]["clock"]
    assert (label, left) == ("Ends in", "1:00") and below.startswith("extended automatically until ")
    assert out["visit_open"]["clock"] == ["While someone moves", "", ""]
    assert all(out[k] == SHOWN for k in ("no unavailable", "no unknown", "no "))
    assert out["fr"]["buttons"] == ["Nuit", "Absent", "Vacances"]


def test_the_keypad_arms_in_the_modes_it_is_given(keypad):
    out = keypad("""
show("disarmed"); press("Away"); await settle();
show("arming", { arm_mode: "armed_night" }); press("Skip delay"); await settle();
show("armed_custom_bypass", { arm_mode: "armed_vacation" }); press("Arm again"); await settle();
out.calls = [...calls]; out.felt = [...felt];
make(TAG, { ...CONFIG, modes: ["armed_vacation", "armed_night"], entity: "alarm_control_panel.other" });
show("disarmed", {}, { "alarm_control_panel.other": { state: "disarmed", attributes: {} } }); out.modes = see().buttons;
press("Vacation"); out.other = calls.at(-1); await settle();
make(TAG, { ...CONFIG, modes: ["armed_home"] }); show("disarmed"); press("Home"); out.home = calls.at(-1); await settle();
out.wrong = [["armed_custom_bypass"], "armed_away"].map((modes) => { try { make(TAG, { modes }); } catch (e) { return e.message; } });
out.size = [card.getCardSize(), card.getGridOptions(), card.constructor.getStubConfig()];
""")
    assert out["calls"] == [["alarm_control_panel", f"alarm_arm_{m}", {}, TARGET] for m in ("away", "night", "vacation")]
    assert out["felt"] == ["success"] * 3
    assert out["modes"] == ["Vacation", "Night"]
    assert out["home"] == ["alarm_control_panel", "alarm_arm_home", {}, TARGET]
    assert out["other"] == ["alarm_control_panel", "alarm_arm_vacation", {}, {"entity_id": "alarm_control_panel.other"}]
    assert out["wrong"] == ["vigie-alarm-keypad-card: modes must be among armed_home, armed_night, armed_away, armed_vacation"] * 2
    assert out["size"] == [6, {"columns": 12, "min_columns": 6, "rows": "auto"}, {"modes": ["armed_night", "armed_away", "armed_vacation"]}]


@pytest.mark.parametrize("tag, first, shown", [
    ("vigie-alarm-keypad-card", ["armed_night", "armed_away", "armed_vacation"], "Night, Away, Vacation"),
    ("vigie-alarm-row-card", ["armed_night", "armed_away"], "Night, Away")])
def test_the_cards_editor_offers_every_mode(tag, first, shown):
    """Home Assistant draws it from getConfigForm; a new card starts with its defaults written, and what it offers is taken."""
    out = node(CARD_DOM + f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
const C = ctx.classes[{json.dumps(tag)}], out = {{}};
for (const language of ["en", "fr"]) {{
  ctx.document.querySelector = (q) => q === "home-assistant" ? {{ hass: {{ language }} }} : null;
  const f = C.getConfigForm(), select = f.schema[0].selector.select;
  out[language] = [f.schema[0].name, f.computeLabel(f.schema[0]), select.options.map((o) => o.label), f.computeHelper(f.schema[0])];
  out.flags = [f.schema.length, select.multiple, select.reorder]; out.values = select.options.map((o) => o.value);
}}
out.stub = C.getStubConfig();
make({json.dumps(tag)}, out.stub); make({json.dumps(tag)}, {{ modes: [...out.values].reverse() }});
console.log(JSON.stringify(out));
""")
    assert out["values"] == ["armed_home", "armed_night", "armed_away", "armed_vacation"] and out["flags"] == [1, True, True]
    assert out["en"] == ["modes", "Modes shown", ["Home", "Night", "Away", "Vacation"],
                         f"The arm buttons, in this order. If never set: {shown}."]
    assert out["fr"][1:3] == ["Modes proposés", ["Présent", "Nuit", "Absent", "Vacances"]]
    assert out["stub"] == {"modes": first}


def test_a_code_typed_on_the_keypad(keypad):
    out = keypad("""
const typed = (k) => { const { typed: n, dots } = see(); out[k] = [n, dots]; };
show("armed_away", { arm_mode: "armed_away" });
press("ok"); out.empty = calls.length;
type("12"); typed("two"); press("back"); typed("one"); type("23456789"); typed("eight");  // 8 digits at most
press("ok"); typed("sent"); out.busy = see().busy; press("ok"); out.calls = calls; await settle(); out.free = see().busy; out.felt = [felt[0], felt.at(-1)];
type("12"); wait(14); typed("soon"); press("3"); wait(14); typed("typing"); wait(1); typed("left");
type("12"); now += 60000; press("3"); typed("asleep");  // no tick meanwhile: a tablet's screen off
show("pending", { arm_mode: "armed_away" }); typed("pending"); show("triggered", { arm_mode: "armed_away" }); typed("triggered");
show("disarmed"); show("armed_night", { arm_mode: "armed_night" }); typed("disarmed");
""")
    assert out["empty"] == 0 and out["two"] == [2, 4] and out["one"] == [1, 4] and out["eight"] == [8, 8]
    assert out["calls"] == [["alarm_control_panel", "alarm_disarm", {"code": "12345678"}, TARGET]] and out["sent"] == [0, 4]
    assert (out["busy"], out["free"]) == (True, False)
    assert out["felt"] == ["light", "success"]  # each key, then the answer
    assert (out["soon"], out["typing"], out["left"]) == ([2, 4], [3, 4], [0, 4])
    assert (out["asleep"], out["pending"], out["triggered"], out["disarmed"]) == ([1, 4], [1, 4], [1, 4], [0, 4])


def test_the_keypad_shows_a_refusal_until_the_next_key(keypad):
    out = keypad("""
show("armed_away", { arm_mode: "armed_away" });
const refusal = (translation_key) => ({ code: "service_validation_error", message: "x", translation_domain: "vigie_alarm", translation_key });
out.errors = [];
for (const err of [refusal("code_wrong"), refusal("code_locked"), refusal("code_visitor"), 3]) {
  answer = async () => { throw err; };
  type("12"); press("ok"); await settle();
  const said = see(); press("1"); const next = see(); press("back");
  out.errors.push([said.error, said.shake, said.typed, said.busy, next.error, next.shake, next.typed]);
}
out.felt = felt.filter((x) => x !== "light");
""")
    assert out["errors"] == [[why, True, 0, False, "", False, 1] for why in (
        "Wrong code", "Too many tries, try again later", "A visitor's code can't do that", "Connection lost: check the alarm's state")]
    assert out["felt"] == ["failure"] * 4


def test_cancelling_the_arming_takes_a_code(keypad):
    out = keypad("""
const arming = () => show("arming", { arm_mode: "armed_away", expires_at: now / 1000 + 90 });
arming(); press("Cancel"); out.cancel = see();
type("12"); arming(); out.typing = see().typed; press("Back"); out.back = see(); press("Cancel"); out.again = see().typed;
answer = async () => { throw 3; }; type("99"); press("ok"); await settle(); out.refused = see();
answer = async () => {}; type("1234"); press("ok"); await settle(); arming(); out.done = see().buttons;
press("Cancel"); show("armed_away", { arm_mode: "armed_away" }); arming(); out.next = see().buttons;  // the next arming starts afresh
""")
    clock = ["Arming in", "1:30", ""]
    assert out["cancel"] == {**PAD, "buttons": ["Back"], "clock": clock}
    assert out["typing"] == 2 and out["again"] == 0
    assert out["back"] == {**SHOWN, "buttons": ["Skip delay", "Cancel"], "clock": clock}
    assert out["refused"]["error"] == "Connection lost: check the alarm's state" and out["refused"]["buttons"] == ["Back"]
    assert out["done"] == out["next"] == ["Skip delay", "Cancel"]


def test_the_keypad_changes_design_once_bubble_card_is_loaded():
    out = node(CARD_DOM + f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
const out = [], look = () => out.push([see().buttons, deep(card).filter((e) => e.tagName === "BUBBLE-CARD").length, ticks.size]);
(async () => {{
  make("vigie-alarm-keypad-card"); show("disarmed"); look();
  bubbleLoaded(); await settle(); look();
  press("Night"); out.push(calls[0][1]); await settle();
  card.gone(); out.push(ticks.size);
  console.log(JSON.stringify(out));
}})();
""")
    modes = ["Night", "Away", "Vacation"]
    assert out == [[modes, 0, 2], [modes, 4, 2], "alarm_arm_night", 0]  # the header's line and the three buttons are Bubble's


def test_a_zone_that_hides_when_empty():
    """zones.<key>.hide_empty: its card is there only while the period shown has something of it, or something is on now."""
    text = (ROOT / "www" / "js" / "cards.js").read_text()
    body = text[text.index("function hiddenEmpty(c)"):text.index("const LIVE_FRESH = 60;")]
    out = node(f"""
let info, picked, contacts, lost, motion, cameras;
const zoneInfo = () => info, viewOf = () => picked, tlRange = () => [1000, 2000], nowS = () => 2000;
const zoneOnly = (r) => !cameras.includes(r), isPrivate = (c) => c.private, motionPoints = () => motion;
let S;
{body}
const hidden = (c = {{}}, o = {{}}) => {{
  info = {{ hide_empty: o.option ?? true }}; picked = o.picked || {{}}; motion = o.motion || []; cameras = o.cam ? ["z"] : [];
  S = {{ engine: {{ lost: o.lost || [] }}, contacts: o.contacts || [] }};
  return hiddenEmpty({{ room: "z", history: [], ...c }});
}};
console.log(JSON.stringify({{
  hidden: [hidden(), hidden({{ history: [{{ t: 500 }}] }}), hidden({{}}, {{ contacts: [{{ area: "z", state: "off" }}, {{ area: "y", state: "on" }}] }}),
    hidden({{ private: true, captures: [{{ t0: 100, t1: 200 }}] }}, {{ cam: true }}), hidden({{ sirens: [{{ state: "off" }}], sensors: [{{}}] }})],
  shown: [hidden({{}}, {{ option: false }}), hidden({{ history: [{{ t: 1500 }}] }}), hidden({{ history: [{{ t: 500, end: 1200 }}] }}), hidden({{ detecting: true }}),
    hidden({{}}, {{ contacts: [{{ area: "z", state: "on" }}] }}), hidden({{}}, {{ picked: {{ t: 500 }} }}), hidden({{ private: false }}, {{ cam: true }}),
    hidden({{ private: true, captures: [{{ t0: 100, t1: null }}] }}, {{ cam: true }}), hidden({{ sirens: [{{ state: "unavailable" }}] }}),
    hidden({{ sensors: [{{}}] }}, {{ motion: [1500] }}), hidden({{}}, {{ lost: ["z"] }})] }}));
""")
    assert out == {"hidden": [True] * 5, "shown": [False] * 11}


def test_a_moment_without_a_picture_waits_on_a_blank_view():
    """Clicking where nothing was recorded never shows the live picture, or the last one, while the page asks."""
    text = (ROOT / "www" / "js" / "cards.js").read_text()
    body = text[text.index("function pictureLikely("):text.index("const cardOf = ")]
    out = node(f"""
let footage = false;
const lastLive = {{}}, hasFootage = () => footage, nowS = () => 5000;
{body}
const c = {{ room: "z", frigate: {{}}, timing: {{ every: 10 }}, captures: [{{ t0: 1000, t1: 2000 }}, {{ t0: 4000, t1: null }}] }};
const out = [1500, 2005, 3000, 4500].map((t) => pictureLikely(c, t));
out.push(pictureLikely({{ room: "z" }}, 1500), pictureLikely(c, 1500, true));
footage = true; out.push(pictureLikely(c, 3000), pictureLikely(c, 3000, true));
lastLive.z = true; out.push(pictureLikely(c, 3000, true));
console.log(JSON.stringify(out));
""")
    assert out == [True, True, False, True, False, False, True, True, False]


def test_the_keypad_says_a_failure_where_it_shows_no_key(keypad):
    """Arming, skipping the delay, arming again after a visit, "I've seen it": said without the keys, gone once the state changes."""
    out = keypad("""
const said = () => deep(card).filter((e) => e.classList.contains("error")).map((e) => e.textContent).join("");
const LEAK = { "binary_sensor.vigie_hazard_leak": { state: "on", attributes: { name: "Water leak", labels: ["Sink"], warning: true } } };
answer = async () => { throw 3; };
out.said = [];
for (const [state, button, then] of [["disarmed", "Away", "arming"], ["arming", "Skip delay", "armed_away"], ["armed_custom_bypass", "Arm again", "arming"]]) {
  show(state, { arm_mode: "armed_away" }); press(button); await settle();
  const now = said(); show(then, { arm_mode: "armed_away" });
  out.said.push([now, said()]);
}
show("disarmed", {}, LEAK);
const seen = () => deep(card).find((e) => "data-hazard-seen" in e.attrs);
seen().click(); await settle(); await settle(); out.leak = [said(), !!seen().disabled];
answer = async () => {}; seen().click(); await settle(); await settle(); out.done = said();
""")
    lost = "Connection lost: check the alarm's state"
    assert out == {"said": [[lost, ""]] * 3, "leak": [lost, False], "done": ""}


def test_the_row_and_the_sensors_tell_a_silent_contact_and_a_leak():
    """A contact that doesn't answer is never "All closed"; a leak is said first."""
    out = node(CARD_DOM + f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
const zones = [{{ key: "k", name: "Kitchen", icon: "", contacts: [{{ entity: "b.door", name: "Back door" }}, {{ entity: "b.window", name: "Window" }}] }}];
const look = (door, window, leak, config = {{}}) => ["vigie-alarm-row-card", "vigie-alarm-sensors-card"].map((tag) => {{
  make(tag, {{ bubble: false, ...config }});
  card.hass = {{ language: "en", states: {{ "alarm_control_panel.vigie": {{ state: "disarmed", attributes: {{}} }}, "b.door": {{ state: door }}, "b.window": {{ state: window }},
    "binary_sensor.vigie_contacts_open": {{ state: "off", attributes: {{ zones, labels: window === "on" ? ["Window"] : [] }} }},
    ...(leak && {{ "binary_sensor.vigie_hazard_leak": {{ state: "on", attributes: {{ name: "Water leak", labels: ["Sink"] }} }} }}) }} }};
  const own = card.shadowRoot.getElementById("sub");
  return own ? own.innerHTMLSet : [...card.shadowRoot.querySelectorAll(".hazard"), card.shadowRoot.querySelector(".summary")].map((e) => e.textContent).join("|");
}});
const set = Object.getOwnPropertyDescriptor(Elt.prototype, "innerHTML").set;
Object.defineProperty(Elt.prototype, "innerHTML", {{ set(v) {{ this.innerHTMLSet = v; set.call(this, v); }}, get() {{ return this.innerHTMLSet; }} }});
console.log(JSON.stringify([look("off", "off"), look("unavailable", "off"), look("unknown", "on"), look("off", "off", true), look("off", "off", true, {{ hazards: false }})[0]]));
""")
    assert out == [["All closed", "All closed"], ["No answer: Back door"] * 2, ["Open: Window · No answer: Back door"] * 2,
                   ["Water leak: Sink · All closed", "Water leakSink|All closed"], "All closed"]


def test_monitoring_tells_what_is_down_while_disarmed():
    out = page("""
js("core", "state", "events", "monitor");
const of = (o) => { V("(x) => { S = x; }")({ cameras: [], contacts: [{ label: "Door", state: "off" }], sirens: { a: { state: "off" }, b: { state: "off" } }, sounds_on: true,
  zone_info: [{ key: "k", name: "Kitchen", chimes: ["a", "b"] }], ...o }); return ctx.monProblems({ lost: [], sirens_lost: [] }); };
console.log(JSON.stringify([of({}), of({ contacts: [{ label: "Door", state: "unavailable" }] }), of({ contacts: [{ label: "Door", state: "missing" }, { label: "Bay", state: "unavailable" }] }),
  of({ sirens: { a: { state: "off" }, b: { state: "unavailable" } } }), of({ sounds_on: false, hazards: [{ key: "leak", name: "Water leak", labels: ["Sink"] }] }),
  ...[["off", "on"], ["off", "off"], ["on", "off"]].map(([main, other]) => of({ internet: { state: main }, online: { state: other } })), of({ internet: { state: "off" }, online: null })]));
""")
    down = [["bad", "The internet is down"]]
    assert out[5:] == [[["bad", "The main internet link is down, Vigie uses the other one"]], down, [], down]
    assert out[:5] == [[], [["bad", "A door or window doesn't answer: opening it wouldn't set the alarm off (Door)"]],
                   [["bad", "2 doors or windows don't answer: opening them wouldn't set the alarm off (Door, Bay)"]],
                   [["bad", "The Kitchen siren 2 doesn't answer"]], [["bad", "Water leak: Sink"], ["warn", "Sounds are off: the sirens won't play"]]]


def test_an_old_state_is_not_shown_as_the_alarms():
    """The connection cut (refused, or a request left waiting): "Alarm state unknown", until an answer."""
    out = page("""
js("core", "state");
let send = async () => ({ alarm: { state: "armed_away" } });
Object.assign(ctx, { showFeatures() {}, fillSelects() {}, render() { ctx.document.getElementById("h-alarm").innerHTML = "armed"; ctx.document.getElementById("h-alarm").hidden = true; }, periodFetchRange: () => null,
  journalTab: "", selectedSession: null, liveSubscribe() {}, liveRetry() {}, MON: {},
  parent: { hassConnection: { conn: { subscribeEvents: async () => () => {}, sendMessagePromise: (m) => send(m) } } } });
js("link", "alarm", "boot");
const seen = () => [!!ctx.document.body.classList.on.unsure, els["h-alarm"].innerHTML.replace(/<.*> /, ""), els["h-alarm"].hidden];
(async () => {
  await settle(); const out = [seen()];
  send = async () => { throw 3; }; await ctx.load(); out.push(seen());
  send = async () => ({}); await ctx.load(); out.push(seen());
  let answer; send = () => new Promise((ok) => { answer = ok; });
  const waiting = ctx.load(); now += 14000; ctx.checkFresh(); out.push(seen()); now += 1000; ctx.checkFresh(); out.push(seen());
  await settle(); answer({}); await waiting; out.push(seen());
  console.log(JSON.stringify(out));
})();
""")
    ok, unknown = [False, "armed", True], [True, "Alarm state unknown", False]  # shown again, though a band had taken its place
    assert out == [ok, unknown, ok, ok, unknown, ok]


def test_the_period_leaves_the_session_with_it():
    """A session open, then the system journal: back to the live period, as when it is closed; a period dragged elsewhere stays."""
    out = page("""
js("core", "state", "events", "journal");
let back = 0;
Object.assign(ctx, { lastHours() { back++; ctx.PERIOD.sid = null; }, setPeriod(s, e, o) { ctx.PERIOD.sid = o.sid; }, PERIOD: { sid: null }, nowS: () => 9,
  renderCams() {}, load() {}, requestAnimationFrame() {} });
V("renderJournal = () => {}; (x) => { S = x; }")({ sessions: [{ id: "a", started: 1, ended: 5 }] });
const out = [];
ctx.openJournal("a"); ctx.openJournal("system"); out.push(back); ctx.closeJournal(); out.push(back);
ctx.openJournal("a"); ctx.PERIOD.sid = null; ctx.openJournal("system"); out.push(back);
ctx.openJournal("a"); ctx.closeJournal(); out.push(back);
console.log(JSON.stringify(out));
""")
    assert out == [1, 1, 1, 2]


def test_a_rehearsal_starts_and_ends_on_two_rows():
    out = page("""
for (const id of ["c-activity", "vevents"]) ctx.document.getElementById(id).addEventListener = () => {};
js("core", "state", "events", "activity");
console.log(JSON.stringify(ctx.activityRows([{ t: 1, type: "rehearsal", on: true }, { t: 181, type: "rehearsal", on: false }]).map((r) => [r.html, r.n])));
""")
    assert out == [["<b>Rehearsal over</b>", 1], ["<b>Alarm rehearsal</b>", 1]]


def test_the_sensors_and_the_row_say_it_with_bubble_card_too():
    out = node(CARD_DOM + f"""
load({json.dumps(str(ROOT / "cards" / "vigie-alarm-cards.js"))});
Elt.prototype.insertBefore = function (el, at) {{ el.parent = this; this.children = this.children.filter((c) => c !== el); this.children.splice(at ? this.children.indexOf(at) : this.children.length, 0, el); }};
bubbleLoaded();
const zones = [{{ key: "k", name: "Kitchen", icon: "", contacts: [{{ entity: "b.door", name: "Back door" }}] }}];
const states = (leak) => ({{ "alarm_control_panel.vigie": {{ state: "disarmed", attributes: {{}} }}, "b.door": {{ state: "unavailable" }},
  "binary_sensor.vigie_contacts_open": {{ state: "off", attributes: {{ zones, labels: [] }} }},
  ...(leak && {{ "binary_sensor.vigie_hazard_leak": {{ state: "on", attributes: {{ name: "Water leak", labels: ["Sink"] }} }} }}) }});
make("vigie-alarm-sensors-card"); const seen = () => [...card._rows.values()].map((r) => [r.el.config.name, r.text]);
card.hass = {{ language: "en", states: states(true) }}; const out = [seen()];
card.hass = {{ language: "en", states: states(false) }}; out.push(seen());
make("vigie-alarm-row-card"); card.hass = {{ language: "en", states: states(true) }}; out.push([card._bubble.config.icon, card._detail().text]);
console.log(JSON.stringify(out));
""")
    kitchen, system = ["Kitchen", "No answer: Back door"], ["System", "All working"]
    assert out == [[["Water leak", "Sink"], kitchen, system], [kitchen, system], ["mdi:water-alert", "Water leak: Sink · No answer: Back door"]]


def test_a_notification_opens_its_part_of_the_session():
    """At the moment it was sent: the part going on then (the most severe), else one just over, else the session."""
    out = page("""
js("core", "state", "timeline", "link");
const s = { incidents: [{ kind: "visit", t0: 100, t1: 900 }, { kind: "garden", level: 1, t0: 1000, t1: 1200 }, { kind: "alarm", level: 3, t0: 1200, t1: null }] };
const over = { incidents: [{ kind: "alarm", level: 3, t0: 1000, t1: 2000 }] };
console.log(JSON.stringify([50, 97, 1100, 1190, 5000].map((t) => ctx.linkSpan(s, t)).concat([2060, 2300].map((t) => ctx.linkSpan(over, t)))));
""")
    assert out == [None, 100, 1000, 1000, 1200, 1000, None]


def test_a_link_is_followed_once():
    out = page("""
js("core", "state", "timeline");
const opened = [], at = { search: "?moment=x&session=s1&t=1100", pathname: "/vigie_alarm", hash: "" };
Object.assign(ctx, { load: async () => {}, openJournal: (id) => opened.push([id]), openSpan: (id, t) => opened.push([id, t]), failed: (m) => opened.push(m) });
ctx.parent = { location: at, history: { state: 1, replaceState: (_s, _t, url) => { opened.push(url); at.search = url.includes("?") ? url.slice(url.indexOf("?")) : ""; } } };
els.zoom = { open: false };
js("link");
V("(x) => { S = x; }")({ cameras: [], sessions: [{ id: "s1", incidents: [{ kind: "alarm", level: 3, t0: 1000, t1: null }] }, { id: "fire", kind: "hazard", incidents: [{ kind: "hazard", t0: 1, t1: 2 }] }] });
(async () => {
  await ctx.openLink(); await ctx.openLink();
  at.search = "?session=fire&t=1"; await ctx.openLink();
  at.search = "?session=gone&t=1"; await ctx.openLink();
  at.search = "?tab=overview"; await ctx.openLink();  // Vigie tools' own
  console.log(JSON.stringify(opened));
})();
""")
    assert out == ["/vigie_alarm?moment=x", ["s1", 1000], "/vigie_alarm", ["fire"], "/vigie_alarm",
                   "What this notification was about is no longer in the journal"]


BANDS = """
js("core", "state", "alarm");
Object.assign(ctx, { cfgHass: () => ({ states: { "alarm_control_panel.vigie": { attributes: { trigger_reason: "Door <b>" } } } }) });
const T = now / 1000, base = { hazards: [], sounds_on: true, contacts: [{ entity: "d", label: "Door", state: "on" }, { entity: "w", label: "Window", state: "off" }], zone_info: [{ key: "l", name: "Living" }] };
const show = (alarm, engine = {}, state = {}) => { V("(x) => { S = x; }")({ ...base, ...state, alarm });
  const hides = ctx.renderBands(alarm, { arm_mode: "armed_away", lost: [], garden: {}, ...engine }), html = els.bands.innerHTML.replace(/<div class="t" id="(.*?)"[^>]*>/g, (m, id) => m + els[id].innerHTML);
  const text = html.replace(/<span class="s">.*?<\\/span>/g, "").replace(/<svg.*?<\\/svg>/g, "").replace(/<b data-left[^>]*><\\/b>/g, "0:00").replace(/<button.*?<\\/button>/g, "").replace(/<\\/(b|span)>/g, "|").replace(/<[^>]*>/g, "");
  return [hides, [...html.matchAll(/data-band="(\\w+)"/g)].map((m) => m[1]), text.split("|").map((x) => x.trim()).filter(Boolean)]; };
"""


def test_the_bands_say_what_needs_someone_now():
    out = page(BANDS + """
const leak = { key: "leak", name: "Water leak", labels: ["Sink"], warning: true };
console.log(JSON.stringify([show({ state: "disarmed" }), show({ state: "armed_night" }), show({ state: "arming", since: 1, delay: 60 }),
  show({ state: "pending", since: 1, delay: 60 }, { opened: ["Window", "someone in the kitchen"] }), show({ state: "disarmed" }, {}, { hazards: [leak] }),
  show({ state: "armed_away" }, { garden: { active: true, last: T - 5, alarm_at: T + 60 } }), show({ state: "armed_away" }, { garden: { active: true, last: T - 5, alarm_at: T - 1 } }),
  show({ state: "triggered" }, { sirens_on: true }, { hazards: [{ ...leak, warning: false }] })]));
""")
    assert out == [
        [False, [], []], [False, [], []],
        [True, ["skip", "cancel"], ["Arming · Away · 0:00 to leave", "Open: Door"]],
        [True, ["open"], ["0:00 to disarm", "Window opened", "someone in the kitchen"]],  # what started it, not all that is open
        [False, ["seen"], ["Water leak", "Sink", "The house is being warned"]],
        [False, ["open"], ["Someone in the garden", "Seen", "Alarm in 0:00 if they stay"]],
        [False, ["open"], ["Someone in the garden", "Seen"]],
        [True, ["open"], ["Water leak", "Sink", "ALARM", "Door &lt;b&gt;", "Sirens on"]]]


def test_the_alarms_band_says_what_is_heard_and_lost():
    """Sirens the silent alarm, the mute or a rehearsal hold back are never said to be on, though the engine asks for them."""
    out = page(BANDS + """
const alarm = { state: "triggered" }, on = { sirens_on: true, sustain_until: T + 60, incident: "i", capture: "i" };
const facts = (r) => r[2].slice(2);
console.log(JSON.stringify([facts(show(alarm, on)), facts(show(alarm, on, { quiet: { mode: "silent" } })), show(alarm, on, { quiet: { mode: "silent" } })[2][0],
  facts(show(alarm, on, { sounds_on: false })), facts(show(alarm, { ...on, sirens_on: false })),
  facts(show(alarm, { ...on, lost: ["l"], strong_until: T + 60 }, { summary: { incident: "i", likelihood: 0.9, text: "Someone took a bag" } })), els["band-0"].dataset.tip.split("\\n")[0],
  facts(show(alarm, { ...on, strong_until: T + 60 }, { summary: { incident: "before", likelihood: 0.9 } })),
  show({ state: "disarmed" }, on, { drill: { until: T + 60 } })]));
""")
    assert out == [["Sirens on, 0:00 left"], ["No sound in the house"], "SILENT ALARM", ["Sirens muted"], ["Sirens stopped"],
                   ["Sirens on, 0:00 left", "Lost: Living", "Burglary 90%"], "Someone took a bag",
                   ["Sirens on, 0:00 left", "Tampering detected"],
                   [False, ["drill"], ["REHEARSAL · 0:00", "Not a real alarm", "Sounds held back"]]]


def test_a_band_keeps_its_button_while_its_text_changes():
    """A sighting moves the sirens' end, a summary its likelihood: a click on Disarm in progress isn't lost."""
    out = page(BANDS + """
let drawn = 0, html = "";
Object.defineProperty(ctx.document.getElementById("bands"), "innerHTML", { get: () => html, set(v) { html = v; drawn++; } });
const alarm = { state: "triggered" }, on = { sirens_on: true, sustain_until: T + 60, capture: "i" }, sum = (likelihood) => ({ summary: { incident: "i", likelihood } });
const out = [show(alarm, on)[2].length, show(alarm, { ...on, sustain_until: T + 90 }, sum(0.5))[2].length, show(alarm, { ...on, lost: ["l"] }, sum(0.9))[2].length, drawn];
const garden = (last) => show({ state: "armed_away" }, { garden: { active: true, last } });
garden(T - 5); garden(T); out.push(drawn);
console.log(JSON.stringify(out));
""")
    assert out == [3, 4, 5, 1, 2]


def test_the_pages_keypad_is_the_cards():
    """alarm.js drives vigie-alarm-keypad-plain by these names, and draws its icons itself."""
    cards = (ROOT / "cards" / "vigie-alarm-cards.js").read_text()
    alarm = (ROOT / "www" / "js" / "alarm.js").read_text()
    for name in ("_cancelling", "_error", "_sig", "_key("):
        assert name in alarm and name in cards, name
    assert 'define("vigie-alarm-keypad-plain"' in cards and 'id="dots"' in cards
    known = set(page('js("core"); console.log(JSON.stringify(Object.keys(V("MDI"))));'))
    used = {m for part in (cards[:cards.index("class VigieKeypadCard")], cards[cards.index("class VigiePlainKeypad"):cards.index("const PLAIN_KEYPAD_CSS")])
            for m in re.findall(r"mdi:([a-z-]+)", part)}
    assert used <= known, used - known


def test_holding_an_arrow_steps_at_its_own_pace_and_never_ahead_of_the_pictures():
    """Each step: [when, in ms]. A release, the last picture and a picture that never comes end or pace the hold."""
    out = page("""
js("core", "hold");
const run = async (takes, { release = Infinity, last = Infinity } = {}) => {  // takes: ms until each step's picture is shown
  const t0 = now, at = [];
  let done = false;
  const queue = [];
  ctx.sleep = (ms) => new Promise((ok) => queue.push([now + ms, ok]));
  V("holdSteps")(() => { at.push(now - t0); return at.length >= last ? Promise.resolve(false) : new Promise((ok) => queue.push([now + takes, () => ok(true)])); },
    () => now - t0 < release).then(() => { done = true; });
  for (let i = 0; i < 400 && !done; i++) {
    await settle();
    if (!queue.length) break;
    queue.sort((a, b) => a[0] - b[0]);
    const [t, f] = queue.shift();
    now = Math.max(now, t); f();
  }
  return { at, done };
};
(async () => {
  console.log(JSON.stringify([await run(10, { release: 300 }), await run(10, { release: 800 }), await run(300, { release: 1100 }),
    await run(10, { last: 3 }), await run(1e6, { release: 5000 })]));
})();
""")
    assert out[0] == {"at": [0], "done": True}  # a tap
    assert out[1] == {"at": [0, 400, 520, 640, 760], "done": True}
    assert out[2] == {"at": [0, 400, 700, 1000], "done": True}  # slow pictures: one after the other
    assert out[3] == {"at": [0, 400, 520], "done": True}  # none further
    assert out[4] == {"at": [0, 4000], "done": True}  # never shown: not waited for longer


def test_a_zones_sensors_stay_on_one_line():
    """Up to 3: a dot each; more: a dot per look and how many share it, the worst first."""
    out = page("""
js("core", "sensors");
const dots = (...looks) => V("dotGroups")(looks.map((look) => ({ look }))).map((d) => [d.look, d.items.length]);
console.log(JSON.stringify([dots("ok", "warn", "ok"), dots("ok", "ok", "ok", "ok", "ok"),
  dots("ok armed", "ok", "byp", "warn", "ok armed", "bad", "warn incident", "ok"), dots("ok", "ok", "bad", "bad incident lostnow")]));
""")
    assert out[0] == [["ok", 1], ["warn", 1], ["ok", 1]]
    assert out[1] == [["ok", 5]]
    assert out[2] == [["bad", 1], ["warn incident", 1], ["warn", 1], ["byp", 1], ["ok armed", 2], ["ok", 2]]
    assert out[3] == [["bad incident lostnow", 1], ["bad", 1], ["ok", 2]]


def test_the_days_and_hours_of_going_to_a_date(monkeypatch):
    """Weeks from Monday, days of 23 and 25 h, the same time of day on another day, a dot per kind of incident."""
    monkeypatch.setenv("TZ", "Europe/Paris")
    out = page("""
const D = Date;
js("core", "state", "timeline");
Object.assign(ctx, { nowS: () => now / 1000, HOUR: 3600, lastRoom: null });
js("goto");
const at = (...a) => new D(...a).getTime() / 1000, days = (y, m) => V("monthDays")(at(y, m, 1));
const span = (d) => (V("nextDay")(d) - d) / 3600;
now = at(2026, 11, 12, 18, 10) * 1000;
ctx.set = (s) => V("S = null, (x) => { S = x; }")(s);
ctx.set({ sessions: [
  { id: "a", started: at(2026, 11, 10, 22), ended: at(2026, 11, 11, 7), incidents: [{ kind: "alarm", level: 3, t0: at(2026, 11, 10, 23, 50), t1: at(2026, 11, 11, 0, 20) }] },
  { id: "b", started: at(2026, 11, 12, 9), ended: null, incidents: [{ kind: "visit", t0: at(2026, 11, 12, 10), t1: at(2026, 11, 12, 11) }, { kind: "garden", level: 1, t0: at(2026, 11, 12, 18), t1: null }] }] });
const kinds = (d) => V("dayKinds")(at(2026, 11, d), at(2026, 11, d + 1));
console.log(JSON.stringify({
  dec: [days(2026, 11).findIndex((x) => x != null), days(2026, 11).filter((x) => x != null).length],
  feb: [days(2027, 1).findIndex((x) => x != null), days(2027, 1).filter((x) => x != null).length],
  oct: days(2026, 9).filter((x) => x != null).length,
  hours: [span(at(2026, 2, 29)), span(at(2026, 9, 25)), span(at(2026, 11, 12))],
  same: V("sameTime")(at(2026, 11, 12, 18, 6), at(2026, 2, 29)) === at(2026, 2, 29, 18, 6),
  kinds: [9, 10, 11, 12].map(kinds) }));
""")
    assert out["dec"] == [1, 31]  # 1 December 2026: a Tuesday
    assert out["feb"] == [0, 28] and out["oct"] == 31
    assert out["hours"] == [23, 25, 24]
    assert out["same"] is True
    assert out["kinds"] == [[], ["var(--bad)"], ["var(--bad)"], ["var(--st-possible_human)", "var(--span-visit)"]]


def test_a_held_arrow_stops_on_release_even_once_its_button_is_gone():
    """Each step redraws the card and replaces the pressed button: the cards' box has the pointer, so the release arrives."""
    out = page("""
js("core");
const on = {}, queue = [], captured = [];
ctx.document.addEventListener = (k, f) => { (on[k] ||= []).push(f); };
ctx.sleep = (ms) => new Promise((ok) => queue.push([now + ms, ok]));
for (const id of ["cams", "zoom", "goto-dlg"]) ctx.document.getElementById(id).setPointerCapture = () => captured.push(id);
let steps = 0, drawn = null;
const button = () => ({ dataset: { nav: "kitchen", dir: "1" }, closest() { return this; }, setPointerCapture() { captured.push("the button"); } });
ctx.stepCard = async (room, dir) => { steps++; drawn = button(); return true; };  // the card is drawn again
js("hold");
const fire = (k, ev = {}) => { const e = { isPrimary: true, button: 0, pointerId: 1, stopped: false, stopPropagation() { this.stopped = true; }, preventDefault() {}, ...ev }; on[k].forEach((f) => f(e)); return e; };
const pass = async (ms) => { for (const end = now + ms;;) {
  for (let i = 0; i < 5; i++) await settle();
  queue.sort((a, b) => a[0] - b[0]);
  if (!queue.length || queue[0][0] > end) { now = end; return; }
  const [t, ok] = queue.shift(); now = Math.max(now, t); ok();
} };
(async () => {
  const first = drawn = button();
  fire("pointerdown", { target: first });
  await pass(700);
  const held = steps, replaced = drawn !== first;
  fire("pointerup", { target: ctx.document.getElementById("cams") });
  const swallowed = [1, 1].map((detail) => fire("click", { target: drawn, detail }).stopped);  // the click that follows; not another one
  await pass(3000);
  const after = steps;
  fire("pointerdown", { target: button() }); fire("pointercancel"); await pass(2000);
  const keyboard = fire("click", { target: drawn, detail: 0 }).stopped;
  console.log(JSON.stringify({ captured, held, replaced, after, swallowed, cancelled: steps, keyboard }));
})();
""")
    assert out["captured"] == ["cams", "cams"] and out["replaced"]
    assert out["held"] == out["after"] == 4  # at 0, 400, 520 and 640 ms, none after the release
    assert out["cancelled"] == 5
    assert out["swallowed"] == [True, False] and out["keyboard"] is False


def test_a_question_is_answered_once():
    """sure(): the question apart from what it implies; Cancel, Escape and the backdrop say no; asked again, the first is a no."""
    out = page("""
const on = {};
Object.assign(els, { "sure-dlg": { open: false, showModal() { this.open = true; }, close() { this.open = false; }, addEventListener: (k, f) => { on[k] = f; } } });
for (const id of ["q", "more", "yes", "no"]) els["sure-" + id] = { focus() { els.focused = id; } };
ctx.hideTip = () => {};
js("core", "sure");
(async () => {
  const out = [], sure = V("sure");
  let p = sure("Drop it? It is lost.", "Drop", { danger: true });
  out.push(els["sure-q"].textContent, els["sure-more"].textContent, els.focused);
  els["sure-yes"].onclick(); out.push(await p, els["sure-dlg"].open);
  p = sure("Abandonner ?", "Oui"); out.push(els["sure-q"].textContent, els["sure-more"].hidden, els.focused);
  els["sure-dlg"].open = false; on.close(); out.push(await p);
  p = sure("One?", "Yes"); const q = sure("Two?", "Yes"); out.push(await p);
  on.click({ target: els["sure-dlg"] }); out.push(await q);
  console.log(JSON.stringify(out));
})();
""")
    assert out == ["Drop it?", "It is lost.", "no", True, False, "Abandonner\u00a0?", True, "yes", False, False, False]


def test_apply_now_waits_for_unsaved_changes_and_asks_about_the_files():
    """Unsaved changes: nothing asked. Files going to Drive: asked, then forced. Refused: why, in words. Applied: the page redrawn,
    and never "the alarm is off" meanwhile."""
    out = node(f"""
const on = {{}}, els = {{}}, sent = [], said = [], asked = [], during = [];
const el = (id) => els[id] ||= {{ dataset: {{}}, disabled: true, setAttribute() {{}}, querySelectorAll: () => [], classList: {{ toggle() {{}}, add() {{}} }} }};
let answers = [];
Object.assign(ctx, {{ $: el, VIEW: "tools", applying: false, toast() {{}}, failed: (m) => said.push(m), sure: async (m) => {{ asked.push(m); return true; }},
  when: String, load() {{ said.push("load"); }}, loadSetup() {{}}, errCode: (e) => e.code, errText: (e) => e.message,
  ws: async (m) => {{ if (m.type !== "vigie_alarm/config_apply") return ctx.CFG0; sent.push(!!m.force); during.push(ctx.applying);
    const a = answers.shift(); if (a) throw a; return {{ ...ctx.CFG0, status: {{ revision: 4, history: [], pending: [] }} }}; }} }});
Object.assign(ctx.document, {{ addEventListener: (k, f) => (on[k] ||= []).push(f), querySelectorAll: () => [], querySelector: () => null }});
ctx.CFG0 = {{ schema: [], values: {{}}, present: [], off: [], yaml: "", running: true, status: {{ revision: 4, history: [], pending: ["summary.every"] }} }};
load({json.dumps(str(ROOT / "www" / "js" / "config.js"))}, "\\n;CFG = CFG0; globalThis.draw = renderConfig;");
const shown = () => els["cfg-editor"].innerHTML.includes("cfg-apply");
(async () => {{
  await new Promise((ok) => setTimeout(ok, 20));
  ctx.draw();
  const before = shown();
  els["cfg-save"] = {{ disabled: false }}; await ctx.cfgApply(); const unsaved = sent.length;
  els["cfg-save"].disabled = true;
  answers = [{{ code: "armed", message: "x" }}]; await ctx.cfgApply();
  answers = [{{ code: "uploading", message: "x" }}, null]; await ctx.cfgApply();
  console.log(JSON.stringify({{ before, unsaved, sent, said, asked: asked.length, during, after: [shown(), ctx.applying, els["cfg-editor"].inert] }}));
}})();
""")
    assert out["before"] and out["unsaved"] == 0 and out["sent"] == [False, False, True] and out["asked"] == 1
    assert out["said"] == ["Applying the settings: only while the alarm is disarmed", "load", "load"]
    assert out["during"] == [True] * 3 and out["after"] == [False, False, False]


def test_the_coloured_yaml_is_the_text_itself():
    """Every character kept, on the whole demo configuration and on what a line-by-line reading could trip on."""
    from vigie_core import document as D

    house = Path(__file__).resolve().parents[2] / "tools" / "vigie_ui" / "house" / "vigie.yaml"
    odd = ["", "\n", "a: |\n  # not a comment: {x}\n\n  <b>&amp;\nb: 1", 'a: "x # y: z" # c', "a: 'it''s'", 'a: "over\n  lines" # c', "{a: [1, b}, ]: '", 'k: "open',
           "a#b: c#d", "- - x: !secret key", "\ta: 1  ", "url: http://x:80/#a", "a: >-\r\n  b\r\n", "%: @ ` ! & * ?", "é: ☃ 🚨"]
    texts = [D.render(D.load(house.read_text())), *odd]
    out = page(f"""
js("core", "yaml");
const plain = (h) => h.replace(/<span class="y-[a-z]+">|<\\/span>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
console.log(JSON.stringify({json.dumps(texts)}.map((t) => plain(ctx.yamlHtml(t)))));
""")
    assert out == texts


def test_yaml_is_coloured_by_what_it_is():
    out = page("""
js("core", "yaml");
const of = (t) => [...ctx.yamlHtml(t).matchAll(/y-([a-z]+)">([^<]*)</g)].map((m) => `${m[1]} ${m[2]}`);
console.log(JSON.stringify([of("- code: !secret my_key  # why"), of("t: |\\n  a: 1 # b\\nn: 90"), of("x: {on: true, l: [1, light.a]}"), of("m: over # c"),
  ctx.yamlLine("exit:\\n  home: 1\\n  # away: 2\\n  away: 3", "exit.away"), ctx.yamlLine("a:\\n  c: 1\\nb:\\n  c: 1", "b.c"), ctx.yamlLine("a: 1", "z")]));
""")
    assert out == [["punc -", "key code", "punc :", "tag !secret", "tag my_key", "com # why"],
                   ["key t", "punc :", "punc |", "str   a: 1 # b", "key n", "punc :", "num 90"],
                   ["key x", "punc :", "punc {", "key on", "punc :", "const true", "punc ,", "key l", "punc :", "punc [", "num 1", "punc ,", "punc ]", "punc }"],
                   ["key m", "punc :", "com # c"], 4, 4, 0]
