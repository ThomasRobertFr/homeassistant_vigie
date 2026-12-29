"""The configuration as a document: the data the settings editor saves (Vigie's Store) and its YAML text.

The document is the configuration's raw mapping, in the layout of core/schema.py, with each
`!secret <key>` kept as a reference ({"!secret": key}): a save never puts a new secret's value in the store.
`resolve()` puts the values in just before parse_config(). Pure Python and PyYAML, no Home Assistant.

- load(text): YAML -> document (the whole configuration edited as text, one value).
- render(document): the whole configuration as YAML, every key with its help as a comment; a commented-out key
  shows its default, a commented-out section is off. load(render(d)) == d.
- current(document): an older document in the current shape, short forms written out: every document from outside (the
  Store, its history, a pasted YAML) goes through it once, before it is shown, saved or parsed.
- expand(document): the short forms written out (notify: [...], frigate: true…), so the form and the YAML show them.
- render_part(document, path), with_part(document, path, text): one section, one zone or a part of it as YAML, its key
  first, as in the whole text; and the document with that text in its place.
- dump(value): one value as YAML (a value edited in a YAML box).
- new_literal(old, new): where a new document writes a vision model's key instead of a reference (a save refuses it).
- with_changes(document, {path: value}): a new document, a None value removing the key, OFF setting it to null
  (a nullable section: off)."""

from __future__ import annotations

import copy
import json
import re
import textwrap
from typing import Any, Callable, Iterator, Optional

import yaml

from . import durations
from .config import ConfigError
from .convert import settle
from .messages import MessageError, migrate
from .schema import SCHEMA, Node, choices_text, entry_of, node_at, written

__all__ = ["SECRET", "OFF", "secret", "secret_key", "load", "current", "expand", "resolve", "dump", "render", "part_paths", "render_part", "with_part", "get", "with_changes",
           "changed_paths", "same", "secret_keys", "new_literal", "form_value", "from_form"]

SECRET = "!secret"


def secret(key: str) -> dict:
    return {SECRET: key}


def secret_key(v: Any) -> Optional[str]:
    """The secrets.yaml key of a reference, else None."""
    if isinstance(v, dict) and len(v) == 1 and SECRET in v and isinstance(v[SECRET], str):
        return v[SECRET]
    return None


# --------------------------------------------------------------------------- YAML

class _Loader(yaml.SafeLoader):
    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        """A key written twice in a mapping is refused: the last one would win, silently. Checked on the text as
        written, before `<<` merges are applied (a merged key may be written again: that overrides it)."""
        node = super().compose_mapping_node(anchor)
        lines: dict[str, int] = {}
        for k, _ in node.value:
            if not isinstance(k, yaml.ScalarNode) or k.tag == "tag:yaml.org,2002:merge":
                continue
            line = k.start_mark.line + 1
            if k.value in lines:  # the lines, not their text: it may hold a code
                raise ConfigError(f"{k.value.split(':')[0]}: written twice in the same section (lines {lines[k.value]} and {line})")
            lines[k.value] = line
        return node


def _secret_node(loader: yaml.SafeLoader, node: yaml.Node) -> dict:
    key = loader.construct_scalar(node)  # type: ignore[arg-type]
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_]+", key):
        # not what was written: the secret itself, maybe
        raise yaml.constructor.ConstructorError(None, None, "!secret takes a secrets.yaml key (letters, digits, _)",
                                                node.start_mark)
    return secret(key)


_Loader.add_constructor(SECRET, _secret_node)


def _yaml_error(err: yaml.YAMLError) -> str:
    """What is wrong and where, without the text around it, which PyYAML quotes: it may hold a secret."""
    if not isinstance(err, yaml.MarkedYAMLError):
        return str(err)
    mark = err.problem_mark or err.context_mark
    what = ", ".join(re.sub(r"\b(alias|anchor|tag|handle) .*", r"\1", x)  # it names the one written
                     for x in (err.context, err.problem) if x)
    return what + (f", line {mark.line + 1}, column {mark.column + 1}" if mark else "")


def load(text: str, where: str = "the YAML") -> Any:
    """YAML text -> its value, `!secret key` as a reference. Raises ConfigError on bad YAML."""
    try:
        return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader with !secret only
    except yaml.YAMLError as err:
        raise ConfigError(f"{where}: not valid YAML ({_yaml_error(err)})") from None


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:  # lists indented under keys
        super().increase_indent(flow, False)


def _dict(dumper: yaml.SafeDumper, d: dict) -> yaml.Node:
    key = secret_key(d)
    if key is not None:
        return dumper.represent_scalar(SECRET, key)
    return dumper.represent_dict(d.items())


def _str(dumper: yaml.SafeDumper, s: str) -> yaml.Node:
    style = "|" if "\n" in s else None  # prompts and long messages: a block, as written
    return dumper.represent_scalar("tag:yaml.org,2002:str", s, style=style)


_Dumper.add_representer(dict, _dict)
_Dumper.add_representer(str, _str)
_Dumper.add_representer(tuple, lambda d, t: d.represent_list(list(t)))


def dump(value: Any) -> str:
    """A value as YAML (no trailing newline); ambiguous texts (04:10, off, yes) are quoted."""
    out = yaml.dump(value, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False,
                    width=110)
    out = re.sub(r"!secret '([A-Za-z0-9_]+)'", r"!secret \1", out)  # a tagged scalar is quoted: a key needs none
    return out.removesuffix("\n").removesuffix("...").removesuffix("\n")


def resolve(doc: Any, lookup: Callable[[str], Any]) -> Any:
    """The document with every reference replaced by its secret's value (lookup(key); a KeyError: a ConfigError). Google's
    code missing from secrets.yaml is "" instead: parse_config refuses it in a save, and starts without it (config.Access)."""
    if isinstance(doc, dict):
        if isinstance(doc.get("access"), list):
            def there(a: Any) -> Any:
                key = secret_key(a.get("code")) if isinstance(a, dict) and a.get("type") == "google" else None
                if key is not None:
                    try:
                        lookup(key)
                    except Exception:  # noqa: BLE001 - not there, or secrets.yaml can't be read: the alarm runs all the same
                        return {**a, "code": ""}
                return a
            doc = {**doc, "access": [there(a) for a in doc["access"]]}
        key = secret_key(doc)
        if key is not None:
            try:
                return lookup(key)
            except KeyError:
                raise ConfigError(f"!secret {key}: not in secrets.yaml") from None
        return {k: resolve(v, lookup) for k, v in doc.items()}
    if isinstance(doc, list):
        return [resolve(v, lookup) for v in doc]
    return doc


def current(doc: Any, older: bool = False) -> Any:
    """A copy of the document in the shape parse_config takes: an older one converted (core/messages.py's migrate), then
    its short forms written out (expand). `older`: from a Store whose document counted on older defaults, written out too
    (core/convert.py's settle). Raises ConfigError when an old key can't be converted."""
    try:
        out = expand(migrate(doc)[0])
        if older:
            settle(out)
        return out
    except MessageError as err:
        raise ConfigError(str(err)) from None
    except (TypeError, ValueError, AttributeError, IndexError, KeyError) as err:  # as parse_config: still a clear refusal
        raise ConfigError(f"the configuration: bad value ({type(err).__name__})") from None


def expand(doc: Any) -> Any:
    """A copy of the document with the short forms parse_config takes written out, the meaning unchanged: the editor has
    one shape to show, field by field. For a document already in the current shape (`current` does both).

    - notify: a list -> {targets: it}; in access, a presence alone (person.x) -> [it];
    - any other section set to null -> removed (off, or its defaults), but a nullable one's (off, unlike absent);
    - a zone sensor's offline: a mode alone (record) -> {mode: it}, null -> removed;
    - in a zone: camera null, and contacts, sensors, sirens or speakers empty -> removed; in its camera: frigate true
      -> {}, null or false -> removed (none), privacy true and timeouts null -> removed (the defaults).

    What parse_config refuses is left as written, for its error to name it; so is a privacy set to null (never
    private, in an older document: core/messages.py's migrate converts it, which is why it goes first) or false."""
    if not isinstance(doc, dict):
        return doc
    out = copy.deepcopy(doc)
    if isinstance(out.get("notify"), list):
        out["notify"] = {"targets": out["notify"]}
    for a in out["access"] if isinstance(out.get("access"), list) else ():
        if isinstance(a, dict) and isinstance(a.get("presence"), str):
            a["presence"] = [a["presence"]] if a["presence"] else []

    def nulls(nodes: tuple, d: dict) -> None:
        for n in nodes:
            if n.kind != "section" or n.key not in d:
                continue
            if d[n.key] is None and not n.nullable and not n.required:
                del d[n.key]
            elif isinstance(d[n.key], dict):
                nulls(n.children, d[n.key])

    nulls(SCHEMA, out)
    zones = out.get("zones")
    for z in zones.values() if isinstance(zones, dict) else ():
        if not isinstance(z, dict):
            continue
        for key in ("contacts", "sensors", "sirens", "speakers"):
            if key in z and not z[key] and not isinstance(z[key], list):
                del z[key]
        for x in z["sensors"] if isinstance(z.get("sensors"), list) else ():
            if isinstance(x, dict) and "offline" in x and not isinstance(x["offline"], dict):
                if x["offline"] in (None, ""):
                    del x["offline"]
                else:  # a mode alone
                    x["offline"] = {"mode": x["offline"]}
        cam = z.get("camera")
        if cam is None:
            z.pop("camera", None)
        if not isinstance(cam, dict):
            continue
        if cam.get("frigate") is True:
            cam["frigate"] = {}
        for key, unset in (("frigate", (None, False)), ("privacy", (True,)), ("timeouts", (None,))):
            if key in cam and any(cam[key] is v for v in unset):
                del cam[key]
    return out


def secret_keys(doc: Any) -> set[str]:
    if isinstance(doc, dict):
        key = secret_key(doc)
        return {key} if key is not None else set().union(*(secret_keys(v) for v in doc.values()))
    if isinstance(doc, list):
        return set().union(*(secret_keys(v) for v in doc))
    return set()


def _literals(n: Node, v: Any, where: str) -> Iterator[tuple[str, str, Any]]:
    """The secret settings of `v` written as a value: (the setting's path, where it is, the value). `v` isn't checked
    yet: a shape the layout doesn't have is left to parse_config."""
    if n.info.get("secret"):
        if v is not None and v != "" and secret_key(v) is None:
            yield n.path, where, v
    elif isinstance(v, dict) and secret_key(v) is None:
        if n.item is not None:
            for k, x in v.items():
                yield from _literals(n.item, x, f"{where}.{k}")
        for c in n.children:
            yield from _literals(c, v.get(c.key), f"{where}.{c.key}")
    elif isinstance(v, list) and n.item is not None:
        for i, x in enumerate(v):
            yield from _literals(n.item, x, f"{where}[{i}]")


def _reference_only(path: str) -> bool:
    node = node_at(path)
    return node is not None and bool(node.info.get("reference"))


def new_literal(old: Any, new: Any) -> Optional[str]:
    """Where `new` writes a secret's value instead of a reference (gemini.api_key), None if nowhere. Only the
    settings marked `reference`: the others may be values. One `old`
    already has in that setting is allowed, wherever its list has it now: a configuration saved with a value can
    still be edited."""
    def every(doc: Any) -> list[tuple[str, str, Any]]:
        return [x for n in SCHEMA for x in _literals(n, get(doc, n.key), n.key)]

    kept = every(old)
    return next((where for path, where, v in every(new)
                 if _reference_only(path) and not any(path == p and same(v, x) for p, _, x in kept)), None)


# --------------------------------------------------------------------------- paths

_MISSING = object()
OFF = object()  # with_changes: set the key to null (a nullable section turned off)


def get(doc: Any, path: str, default: Any = None) -> Any:
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or secret_key(cur) is not None or part not in cur:
            return default
        cur = cur[part]
    return cur


def in_order_of(old: Any, new: Any) -> Any:
    """`new` with its keys in `old`'s order where they were there (recursively; a list's items by position),
    the new keys after: a save made from the form moves nothing it didn't change."""
    if isinstance(old, dict) and isinstance(new, dict) and secret_key(new) is None:
        keys = [k for k in old if k in new] + [k for k in new if k not in old]
        return {k: in_order_of(old.get(k), new[k]) for k in keys}
    if isinstance(old, list) and isinstance(new, list):
        return [in_order_of(old[i] if i < len(old) else None, x) for i, x in enumerate(new)]
    return new


def _as_written(n: Optional[Node], old: Any, new: Any) -> Any:
    """`new` with each duration that is still `old`'s written as it was there (1200 or "20 min"): the form shows and gives back
    both the same way."""
    if n is None or old is None:
        return new
    if n.kind == "duration":
        return old if durations.plain(old, n.unit) == durations.plain(new, n.unit) else new
    if isinstance(old, dict) and isinstance(new, dict):
        kids = {c.key: c for c in n.children}
        return {k: _as_written(kids.get(k) if kids else n.item, old.get(k), v) for k, v in new.items()}
    if isinstance(old, list) and isinstance(new, list) and n.item is not None:
        return [_as_written(n.item, a, b) for a, b in zip(old, new)] + new[len(old):]
    if isinstance(new, dict) != isinstance(old, dict) or not n.children:
        return new
    return _as_written(next((c for c in n.children if c.key == n.info.get("short")), None), old, new)


def with_changes(doc: dict, changes: dict[str, Any]) -> dict:
    """A copy of `doc` with each path set to its value (None: removed; a section emptied by it goes too,
    unless it is an optional one, whose presence turns its feature on). Raises ConfigError for a path
    outside the configuration's layout."""
    out = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    for path, value in changes.items():
        if node_at(path) is None:
            raise ConfigError(f"{path}: not a setting")
        entry = entry_of(path)
        if entry is not None and get(out, entry, _MISSING) is _MISSING:  # a zone: changed, never created here
            raise ConfigError(f"{path}: no {entry.rsplit('.', 1)[0]} entry '{entry.rsplit('.', 1)[1]}' "
                              "(add it with the YAML)")
        parts = path.split(".")
        cur = out
        for i, part in enumerate(parts[:-1]):
            nxt = cur.get(part)
            if not isinstance(nxt, dict) or secret_key(nxt) is not None:
                if value is None:
                    break
                nxt = cur[part] = {}
            cur = nxt
        else:
            if value is None:
                cur.pop(parts[-1], None)
            elif value is OFF:
                cur[parts[-1]] = None
            else:
                old = cur.get(parts[-1])
                cur[parts[-1]] = in_order_of(old, _as_written(node_at(path), old, copy.deepcopy(value)))
        if value is None:
            for i in range(len(parts) - 1, 0, -1):  # sections emptied
                section = ".".join(parts[:i])
                sec = get(out, section)
                node = node_at(section)
                if sec == {} and section != entry and not (node is not None and node.optional):  # an entry stays
                    parent = get(out, ".".join(parts[:i - 1])) if i > 1 else out
                    parent.pop(parts[i - 1], None)
    return out


def same(a: Any, b: Any) -> bool:
    """The same document (or part of one), whatever the order of its keys. Stricter than ==: true isn't 1."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(v, b[k]) for k, v in a.items())
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same, a, b))
    return type(a) is type(b) and a == b


def changed_paths(old: Any, new: Any) -> set[str]:
    """The settings whose value differs: leaf paths of the layout, an optional or nullable section's path when
    it is turned on or off, and a top-level key unknown to the layout. A difference the layout has no path for (a
    section in its short form, a key it doesn't know) is its section's path: empty only when nothing changed.
    The order counts for a collection by key (the zones: the panel's order)."""
    out: set[str] = set()

    def walk(nodes: tuple) -> None:
        for n in nodes:
            a, b = get(old, n.path, _MISSING), get(new, n.path, _MISSING)
            if n.kind == "section":
                if (n.optional and (a is _MISSING) != (b is _MISSING)) or (n.nullable and (a is None) != (b is None)):
                    out.add(n.path)
                before = len(out)
                walk(n.children)
                if len(out) == before and n.path not in out and not same(a, b):
                    out.add(n.path)
            elif not same(a, b) or (n.widget == "keyed" and isinstance(a, dict) and list(a) != list(b)):
                out.add(n.path)

    walk(SCHEMA)
    known = {n.key for n in SCHEMA}
    for key in set(old or {}) | set(new or {}):
        if key not in known and not same((old or {}).get(key, _MISSING), (new or {}).get(key, _MISSING)):
            out.add(str(key))
    return out


# --------------------------------------------------------------------------- the form's values

def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool)) or secret_key(v) is not None


SHORT = "~short"  # in a record's form value: it was written as its `short` key's value alone


def node_child(n: Node, key: str) -> Node:
    return next(c for c in n.children if c.key == key)


class _Unfit(Exception):
    """A value the item's fields can't show: its node stays a YAML box."""


def _one_line(v: Any) -> Any:
    """A scalar as its one-line YAML box shows it, read back (from_form) with its type: a text YAML would read as
    something else is quoted ("1.10", "true", ""), a decimal is a text (1.0 is 1 in the browser)."""
    if isinstance(v, float):
        return dump(v)
    if not isinstance(v, str):
        return v
    try:
        plain = load(v) == v
    except ConfigError:
        plain = False
    return v if plain and "\n" not in v else json.dumps(v, ensure_ascii=False)


def _bool_key(v: Any) -> str:
    return ("true" if v else "false") if isinstance(v, bool) else str(v)


def _form(n: Node, v: Any) -> Any:
    """A document's value as the panel's fields show it, recursively (raises _Unfit)."""
    if n.kind == "section":
        short = n.info.get("short")
        if short and v is not None and _scalar(v):  # written bare: shown as a record, marked to be written back so
            return {short: _form(node_child(n, short), v), SHORT: True}
        if not isinstance(v, dict) or not set(map(str, v)) <= {c.key for c in n.children}:
            raise _Unfit
        return {c.key: _form(c, v[c.key]) for c in n.children if c.key in v}
    if n.item is not None and n.widget == "keyed":
        if not isinstance(v, dict):
            raise _Unfit
        return {str(k): _form(n.item, {} if x is None else x) for k, x in v.items()}
    if n.item is not None and n.widget == "dict":
        if not isinstance(v, dict):
            raise _Unfit
        return {str(k): _form(n.item, x) for k, x in v.items()}
    if n.item is not None:
        if not isinstance(v, list):
            raise _Unfit
        return [_form(n.item, x) for x in v]
    key = secret_key(v)
    if key is not None:
        return f"{SECRET} {key}"
    if n.kind == "yaml":
        return _one_line(v) if n.widget == "scalar" and _scalar(v) else dump(v)
    if not _scalar(v):
        raise _Unfit
    if n.kind == "duration":  # as a text with its unit, whatever is written
        return durations.text(durations.plain(v, n.unit), n.unit)
    show = n.info.get("show") or {}
    return show.get(_bool_key(v), v) if show else v


def form_value(n: Node, v: Any) -> Any:
    """A document's value as the panel's field shows it: a list's items or a keyed collection's (each as its
    item's fields show it) when they fit, YAML text for any other yaml node, `!secret key` for a reference in a
    text field, else the value (a choice's `show` applied)."""
    try:
        return _form(n, v)
    except _Unfit:  # e.g. a refused configuration's mapping where a text goes: as it is, the editor still opens
        return dump(v) if n.item is not None else v


def from_form(n: Node, v: Any) -> Any:
    """The panel's field value -> the document's (None or "": unset). Raises ConfigError (bad YAML).

    A list edited item by item comes as a list, a keyed collection as a mapping, a record as a mapping: each
    value read as its field (a record's unset keys left out, an empty item dropped); an empty list is unset
    when the default is the empty list."""
    if n.kind == "section":
        if v is None:
            return None
        short = n.info.get("short")
        if short and not isinstance(v, dict):  # written as its `short` key's value alone ({kind: text})
            child = next(c for c in n.children if c.key == short)
            return from_form(child, v)
        if not isinstance(v, dict):
            raise ConfigError(f"{n.path}: a mapping")
        rec = {}
        for c in n.children:
            x = from_form(c, v.get(c.key))
            if x is not None:
                rec[c.key] = x
        if v.get(SHORT) and set(rec) == {n.info.get("short")}:
            return rec[n.info["short"]]
        return rec if rec or n.optional else None
    if n.item is not None and n.widget == "keyed" and isinstance(v, dict):
        return {str(k): from_form(n.item, x) or {} for k, x in v.items()}
    if n.item is not None and n.widget == "dict" and isinstance(v, dict):
        out = {str(k): x for k, x in ((k, from_form(n.item, x)) for k, x in v.items() if str(k).strip()) if x is not None}
        return out or None
    if n.item is not None and isinstance(v, list):
        out = [x for x in (from_form(n.item, x) for x in v) if x is not None]
        return None if not out and n.default == [] else out
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if n.kind == "yaml":
        return load(str(v), n.path)
    keep = n.info.get("keep") or {}
    if isinstance(v, str) and v in keep:
        return keep[v]
    if isinstance(v, str):
        m = re.fullmatch(r"!secret\s+(\S+)", v.strip())
        if m:
            return load(f"{SECRET} {m.group(1)}", n.path)
        if n.kind in ("int", "float", "decimal", "duration"):
            return load(v, n.path)  # "12" -> 12; a word stays a text and parse_config refuses it
    return v


# --------------------------------------------------------------------------- the whole text

_HEADER = """\
# Vigie's configuration (Vigie tools › Settings › YAML). Every key, with a few words; a commented-out key shows its
# default, a commented-out section takes its defaults or, marked "off", is off (uncomment it, then fill its
# keys). A duration is written with its unit: 30 s, 20 min, 2 h, 45 d. Without one, it is in seconds (a few settings: in
# days or hours, as they say). "Empty": the key left out. "On" and "off": true and false. More: docs/configuration.md.
# The vision model's key: !secret <key>, the value in secrets.yaml (any other setting may be written so too). Saving checks the whole configuration:
# nothing is saved if Vigie refuses it. What is saved is used once applied (or after the next restart)."""


def _note(n: Node) -> str:
    bits = []
    lo, hi, gt = n.info.get("lo"), n.info.get("hi"), n.info.get("gt")
    lo, hi, gt = (f"{x:g}" if isinstance(x, (int, float)) else x for x in (lo, hi, gt))  # a duration's: a text
    if lo is not None and hi is not None:
        bits.append(f"{lo} to {hi}")
    elif lo is not None:
        bits.append(f"at least {lo}")
    elif gt is not None:
        bits.append(f"more than {gt}")
    if n.info.get("choices"):
        bits.append(choices_text(n))
    if text := written(n):
        bits.append(text)
    if n.nullable:
        bits.append("null: off")
    if n.info.get("domain"):
        bits.append(f"a {n.info['domain']}.* entity")
    if n.unit and n.unit != "s":
        bits.append(f"a plain number: in {'hours' if n.unit == 'h' else n.unit}" if n.kind == "duration" else n.unit)
    if n.required:
        bits.append("required")
    return f" ({'; '.join(bits)})" if bits else ""


def _comment(text: str, indent: str) -> list[str]:
    out = []
    for para in text.split("\n"):
        sub = "  " if para.startswith("- ") else ""
        out += textwrap.wrap(para, 112 - len(indent), initial_indent=f"{indent}# ",
                             subsequent_indent=f"{indent}# {sub}", break_long_words=False) or [f"{indent}#"]
    return out


def _kv(key: str, value: Any, indent: str, commented: bool = False) -> list[str]:
    text = dump({key: value})
    pre = f"{indent}# " if commented else indent
    return [pre + ln for ln in text.split("\n")]


def _render(nodes: tuple, doc: Any, indent: str, commented: bool) -> list[str]:
    out: list[str] = []
    for n in nodes:
        here = get(doc, n.path, _MISSING)
        out += _comment(n.comment + _note(n), indent)
        if n.kind == "section" and not commented and here is None:  # set to null
            out.append(f"{indent}{n.key}: null" + ("   # off" if n.nullable else ""))
            out += _render(n.children, doc, indent + "#   ", True)
        elif n.kind == "section" and not commented and here is not _MISSING and (
                not isinstance(here, dict) or secret_key(here) is not None):  # a shape its keys can't show: as it is
            out += _kv(n.key, here, indent)
        elif n.kind == "section" and not commented and here == {}:  # present, every key its default
            out.append(f"{indent}{n.key}: {{}}   # every key its default (replace {{}} to set some)")
            out += _render(n.children, doc, indent + "#   ", True)
        elif n.kind == "section":
            off = commented or here is _MISSING
            out.append(f"{indent}{'# ' if off and not commented else ''}{n.key}:"
                       + ("   # off" if off and not commented and n.optional else ""))
            out += _render(n.children, doc, (indent + "#   ") if off and not commented else indent + "  ", off)
            out += _unknown(n, here, indent + "  ")
        elif here is not _MISSING and not commented:
            out += _kv(n.key, here, indent)
        elif n.default is not None and n.default != {} and n.default != []:
            text = dump({n.key: n.default})
            if "\n" in text or len(text) > 100:
                out.append(f"{indent}{'' if commented else '# '}{n.key}:   # default: built in (empty: the default)")
            else:
                out += _kv(n.key, n.default, indent, commented=not commented)
        else:
            out.append(f"{indent}{'' if commented else '# '}{n.key}:")
    return out


def _unknown(n: Node, here: Any, indent: str) -> list[str]:
    """Keys of a section the layout doesn't know (Vigie refuses them; kept so the text says what is there)."""
    if not isinstance(here, dict):
        return []
    known = {c.key for c in n.children}
    return [ln for k, v in here.items() if k not in known for ln in _kv(str(k), v, indent)]


def render(doc: Any) -> str:
    lines = [_HEADER]
    for n in SCHEMA:
        lines.append("")
        lines += _render((n,), doc, "", False)
    known = {n.key for n in SCHEMA}
    for k, v in (doc or {}).items():
        if k not in known:
            lines += ["", *_kv(str(k), v, "")]
    return "\n".join(lines) + "\n"


def part_paths(doc: Any) -> list[str]:
    """Every part the form can show as YAML: the sections, the settings written in YAML, each zone and hazard, and their
    own sections."""
    def inside(nodes: tuple, path: str) -> Iterator[str]:
        for n in nodes:
            if n.kind == "section":
                yield f"{path}.{n.key}"
                yield from inside(n.children, f"{path}.{n.key}")

    out = [n.path for n in SCHEMA if n.kind in ("section", "yaml")]
    for n in SCHEMA:
        if n.kind == "section":
            out += inside(n.children, n.path)
        elif n.widget == "keyed" and n.item is not None:
            for key in get(doc, n.path) or {}:
                out += [f"{n.path}.{key}", *inside(n.item.children, f"{n.path}.{key}")]
    return out


def render_part(doc: Any, path: str) -> str:
    """One part of the configuration as YAML, its key first ("exit:"…): a section or a top-level setting as the whole
    text writes it, comments included; a zone, a hazard or a part of one, its value alone. Raises ConfigError."""
    node = node_at(path)
    if node is None:
        raise ConfigError(f"{path}: not a setting")
    if entry_of(path) is None:
        return "\n".join(_render((node,), doc, "", False)) + "\n"
    key, here = path.rsplit(".", 1)[1], get(doc, path, _MISSING)
    return ("\n".join(_comment(node.comment, "") + [f"# {key}:"]) if here is _MISSING else dump({key: here})) + "\n"


def with_part(doc: dict, path: str, text: str) -> dict:
    """A copy of `doc` with the part at `path` replaced by its YAML (render_part's, edited): its key and nothing else.
    Its key left out or commented out: removed (its defaults, or off), but for a zone or a hazard, which is never
    removed here. As written, order included: what the whole text would give. Raises ConfigError."""
    key, whole_entry = path.rsplit(".", 1)[-1], entry_of(path) == path
    new = load(text, path)
    if new is None:
        new = {}
    if not isinstance(new, dict) or secret_key(new) is not None:
        raise ConfigError(f"{path}: expected its key first: {key}:")
    other = next((str(k) for k in new if k != key), None)
    if other is not None:
        raise ConfigError(f"{path}: only {key}: goes here, at the start of its line (not {other}:)")
    if key not in new:
        if whole_entry:
            raise ConfigError(f"{path}: its key {key}: is missing (remove it with its button in the form)")
        return with_changes(doc, {path: None})
    out = with_changes(doc, {path: {}})  # checks the path and makes the sections around it
    parent = get(out, path.rsplit(".", 1)[0]) if "." in path else out
    parent[key] = {} if whole_entry and new[key] is None else new[key]
    return out
