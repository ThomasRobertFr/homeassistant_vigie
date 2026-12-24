"""The keypad's typed code and the panel's reading of the alarm, run by node on the real files (skipped without node)."""

import json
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
  setInterval: (f) => (ctx.tick = f, 1), clearInterval() {}, Date: class extends Date { static now() { return now; } },
  document: { body: { classList: { add() {} } }, createElement: () => ({}) }, ic: (x) => x, esc: (x) => x,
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
type("12"); c.disconnectedCallback(); out.gone = c._code;
console.log(JSON.stringify(out));
""")
    assert out == {"soon": "99", "typing": "991", "left": "", "asleep": "1234", "countdown": "1234", "disarmed": "", "gone": ""}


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
