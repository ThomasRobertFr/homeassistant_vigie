"""The panel's French (www/js/fr.js): every text the page writes has one, with the same values, and none is left over."""

import ast
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm"
JS = ROOT / "www" / "js"
# Shown as they are: names, units, symbols.
SAME = {"HD", "LLM", "WhatsApp", "Google Drive", "YAML", "Vigie", "~$0.25", "×1", "0:00 / 0:00", "1 h", "2 h", "3 h", "…", "+", "−",
        "10 %", "20 %", "30 %", "50 %"}


def _string(src: str, i: int) -> tuple[str, int]:
    """The double-quoted literal at `i`: (its text, the index after it)."""
    m = re.compile(r'"(?:[^"\\]|\\.)*"').match(src, i)
    assert m, src[i:i + 60]
    return json.loads(m[0]), m.end()


def _template(src: str, i: int) -> tuple[str, int]:
    """The template at `i` (a backtick) as $t's key: its values as {0}, {1}…"""
    out, n, i = "", 0, i + 1
    while src[i] != "`":
        if src[i] == "\\":
            out, i = out + src[i + 1], i + 2
        elif src.startswith("${", i):
            out, n, i, depth = out + f"{{{n}}}", n + 1, i + 2, 1
            while depth:
                if src[i] == "`":
                    i = _template(src, i)[1]
                    continue
                if src[i] == '"':
                    i = _string(src, i)[1]
                    continue
                depth += {"{": 1, "}": -1}.get(src[i], 0)
                i += 1
        else:
            out, i = out + src[i], i + 1
    return out, i + 1


def used() -> dict[str, str]:
    """Every text of the scripts: key -> the file."""
    out = {}
    for f in sorted(JS.glob("*.js")):
        if f.name == "fr.js":
            continue
        src = re.sub(r"(?m)(^|\s)// .*$", "", f.read_text())
        for m in re.finditer(r'\$t(\(\s*(?=")|(?=`))', src):
            out[(_string if m[1] else _template)(src, m.end())[0]] = f.name
        for m in re.finditer(r"\$n\(", src):
            if m := re.compile(r'(?:[^"()]|\([^()]*\))*?("(?:[^"\\]|\\.)*"), ("(?:[^"\\]|\\.)*")\)').match(src, m.end()):
                out[json.loads(m[2])] = f.name
    return out


class _Html(HTMLParser):
    ATTRS = ("data-tip", "aria-label", "title", "placeholder", "data-confirm", "data-yes", "data-label")

    def __init__(self):
        super().__init__()
        self.texts, self.skip = set(), 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("style", "script")
        self.texts |= {v for k, v in attrs if k in self.ATTRS and v}

    def handle_endtag(self, tag):
        self.skip -= tag in ("style", "script")

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.texts.add(" ".join(data.split()))


def page_texts() -> set[str]:
    p = _Html()
    p.feed((ROOT / "www" / "panel.html").read_text())
    return p.texts - SAME


@pytest.fixture(scope="module")
def fr() -> dict:
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    res = subprocess.run(["node", "-e", (JS / "fr.js").read_text() + ";console.log(JSON.stringify(FR))"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_every_text_has_its_french(fr):
    missing = {k: f for k, f in {**used(), **dict.fromkeys(page_texts(), "panel.html")}.items() if k not in fr}
    assert not missing, json.dumps(missing, ensure_ascii=False, indent=1)


def settings_texts() -> set[str]:
    """The settings' names, hints and choices, and the names and help of the kinds of messages and notifications."""
    from vigie_core.schema import SCHEMA

    def walk(n):
        yield from (n.name, n.hint, *n.info.get("labels", {}).values())
        yield from (k[w] for k in n.info.get("keys", {}).get("kinds", {}).values() for w in ("name", "help"))
        for c in (*n.children, *([n.item] if n.item else ())):
            yield from walk(c)
    return {t for n in SCHEMA for t in walk(n)} - {""}


def test_every_setting_has_a_name_and_its_french(fr):
    from vigie_core.schema import SCHEMA
    from vigie_core.setting_names import HINTS, ITEM_HINTS, NAMES, NOTES, _keys

    def walk(n):
        yield n
        for c in n.children:
            yield from walk(c)
        yield from (x for c in (n.item.children if n.item else ()) for x in walk(c))
    nodes = [n for s in SCHEMA for n in walk(s)]
    assert [n.path for n in nodes if not n.name] == []
    assert set(NAMES.values()) == {n.name for n in nodes}  # none left over
    assert set(HINTS) | set(ITEM_HINTS) | set(NOTES) <= {".".join(_keys(n.path)) for n in nodes}
    assert [n.path for n in nodes if n.kind == "choice" and set(n.info["choices"]) != set(n.info["labels"])] == []
    missing = settings_texts() - set(fr)
    assert not missing, json.dumps(sorted(missing), ensure_ascii=False, indent=1)


def test_the_form_s_words_say_something_the_name_doesn_t(fr):
    """Short, no word only the YAML knows (a setting's path, a backtick), and never the name again."""
    from vigie_core.schema import SCHEMA

    def walk(n):
        yield n
        for c in (*n.children, *([n.item] if n.item else ())):
            yield from walk(c)
    nodes = [n for s in SCHEMA for n in walk(s) if n.hint]
    paths = {n.path for n in nodes if "." in n.path}
    for n in nodes:
        for hint, name in ((n.hint, n.name), (fr[n.hint], fr.get(n.name, ""))):
            assert len(hint) <= 175 and "`" not in hint, hint
            assert not name or hint.lower().rstrip(".") not in (name.lower(), f"the {name.lower()}"), hint
            assert not [p for p in paths if re.search(rf"\b{re.escape(p)}\b", hint)], hint


def test_no_french_is_left_over(fr):
    """A text nobody writes any more. Some come from Python: refusals, the groups of messages, an entity's state."""
    known = set(used()) | page_texts() | settings_texts()
    for f in (*ROOT.glob("*.py"), *(ROOT / "core").glob("*.py")):
        known |= {n.value for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    known |= {"open", "closed"}  # $t(ev.to): what a hazard shuts off
    assert not set(fr) - known, sorted(set(fr) - known)


def test_the_same_values(fr):
    for key, text in fr.items():
        if isinstance(text, list):
            assert len(text) == 2 and ("#" in key) == ("#" in text[1]), key
        else:
            assert set(re.findall(r"\{\w\}", key)) == set(re.findall(r"\{\w\}", text)), key
            assert key[:1].isspace() <= text[:1].isspace(), key  # what it is stuck to
            assert ('"' in text) <= ('"' in key), key  # it may be in an attribute


def test_the_words_are_chosen_by_language_and_number(fr):
    script = f"""
const vm = require("vm"), fs = require("fs");
const src = ["fr", "core"].map((f) => fs.readFileSync({json.dumps(str(JS))} + "/" + f + ".js", "utf8"));
const out = ["fr", "en-US"].map((language) => {{
  const ctx = {{ console, URLSearchParams, document: {{ getElementById: () => null, addEventListener() {{}}, querySelectorAll: () => [], documentElement: {{}} }} }};
  ctx.window = ctx; ctx.parent = {{ document: {{ querySelector: () => ({{ hass: {{ language, locale: {{ language }} }} }}) }} }};
  vm.createContext(ctx); vm.runInContext(src.join("\\n").replace(/translatePage\\(\\);/, ""), ctx);
  return vm.runInContext('[$t("Save"), $t`Changed (${{3}})`, $t("not in the list {{0}}"), $n(0, "# image", "# images"), $n(1, "# image", "# images"), $n(2, "# image", "# images"), ago(Date.now() / 1000 - 5)]', ctx);
}});
console.log(JSON.stringify(out));"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr[-800:]
    assert json.loads(res.stdout) == [
        ["Enregistrer", "Changés (3)", "not in the list {0}", "0 image", "1 image", "2 images", "il y a 5 s"],
        ["Save", "Changed (3)", "not in the list {0}", "0 images", "1 image", "2 images", "5 s ago"]]


def _untold(src: str) -> str:
    """The script without its comments and the texts of its $t and $n."""
    src = re.sub(r"(?m)(^|\s)// .*$|^const MDI = .*$", "", src)
    out, at = [], 0
    for m in re.finditer(r'\$t(\(\s*(?=")|(?=`))', src):
        end = (_string if m[1] else _template)(src, m.end())[1]
        if m.start() >= at:
            out.append(src[at:m.start()])
            at = end
    return re.sub(r'"[^"\n]*#[^"\n]*"|(\$n\([^"\n]*)"[^"\n]*", "[^"\n]*"', r"\1", "".join(out) + src[at:])


def test_no_sentence_is_written_without_its_french():
    """A heuristic: a text of several words outside $t and $n, by a capital or a word like `the`. In KEPT, what isn't one."""
    kept = {"s && a", "t0 && a", "button, a", "Google Drive", "no image", "LLM unavailable",  # code, a name, cameras.py's words
            "garden watch", "detection recorded (visitor mode)", ", a human sign", "LLM check every round"}  # cameraTrigger's: never shown
    left = []
    for f in sorted(JS.glob("*.js")):
        if f.name == "fr.js":
            continue
        for m in re.finditer(r'"([^"\\\n$<>{}=]+)"|>([^<>${}`\n=;"]+)<', _untold(f.read_text())):
            text = (m[1] or m[2]).strip()
            words = text.split() if re.fullmatch(r"[\w ',.:…?!()/&-]+", text) else []
            if len(words) > 1 and (text[0].isupper() or {"the", "is", "no", "not", "of", "to", "in", "a", "by", "and", "for", "with", "only"} & set(words)):
                left.append((f.name, text))
    assert not [x for x in left if x[1] not in kept], "\n".join(map(str, left))
