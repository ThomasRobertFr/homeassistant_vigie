"""The configuration as a document: the data the settings editor saves (Vigie's Store) and its YAML text.

The document is the configuration's raw mapping, in the layout of core/schema.py, with each
`!secret <key>` kept as a reference ({"!secret": key}): the store and the panel never hold a secret's value.
`resolve()` puts the values in just before parse_config(). Pure Python and PyYAML, no Home Assistant.

- load(text): YAML -> document (the whole configuration edited as text, one value).
- render(document): the whole configuration as YAML, every key with its help as a comment; a commented-out key
  shows its default, a commented-out section is off. load(render(d)) == d.
- dump(value): one value as YAML (a value edited in a YAML box).
- with_changes(document, {path: value}): a new document, a None value removing the key, OFF setting it to null
  (a nullable section: off)."""

from __future__ import annotations

import copy
import re
import textwrap
from typing import Any, Callable, Optional

import yaml

from .config import ConfigError
from .schema import SCHEMA, Node, entry_of, node_at

__all__ = ["SECRET", "OFF", "secret", "secret_key", "load", "resolve", "dump", "render", "get", "with_changes",
           "changed_paths", "same", "secret_keys", "form_value", "from_form"]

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
    pass


def _secret_node(loader: yaml.SafeLoader, node: yaml.Node) -> dict:
    key = loader.construct_scalar(node)  # type: ignore[arg-type]
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_]+", key):
        raise ConfigError(f"!secret {key}: a secrets.yaml key (letters, digits, _)")
    return secret(key)


_Loader.add_constructor(SECRET, _secret_node)


def load(text: str, where: str = "the YAML") -> Any:
    """YAML text -> its value, `!secret key` as a reference. Raises ConfigError on bad YAML."""
    try:
        return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader with !secret only
    except yaml.YAMLError as err:
        raise ConfigError(f"{where}: not valid YAML ({err})") from None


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
    """The document with every reference replaced by its secret's value (lookup(key); a KeyError: a ConfigError)."""
    if isinstance(doc, dict):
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


def secret_keys(doc: Any) -> set[str]:
    if isinstance(doc, dict):
        key = secret_key(doc)
        return {key} if key is not None else set().union(*(secret_keys(v) for v in doc.values()))
    if isinstance(doc, list):
        return set().union(*(secret_keys(v) for v in doc))
    return set()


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
                cur[parts[-1]] = in_order_of(cur.get(parts[-1]), copy.deepcopy(value))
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
    if n.kind == "yaml" and not (n.widget == "scalar" and _scalar(v)):
        return dump(v)
    if not _scalar(v):
        raise _Unfit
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
        if n.kind in ("int", "float", "decimal"):
            return load(v, n.path)  # "12" -> 12; a word stays a text and parse_config refuses it
    return v


# --------------------------------------------------------------------------- the whole text

_HEADER = """\
# Vigie's configuration (Vigie tools › Settings › YAML). Every key, with its help; a commented-out key shows its
# default, a commented-out section takes its defaults or, marked "off", is off (uncomment it, then fill its
# keys). Durations are in seconds.
# Secrets: !secret <key> (secrets.yaml). Saving checks the whole configuration: nothing is saved if Vigie
# refuses it. "Applies at once": without a restart; every other change applies at the next restart."""


def _note(n: Node) -> str:
    bits = []
    lo, hi, gt = n.info.get("lo"), n.info.get("hi"), n.info.get("gt")
    if lo is not None and hi is not None:
        bits.append(f"{lo:g} to {hi:g}")
    elif lo is not None:
        bits.append(f"at least {lo:g}")
    elif gt is not None:
        bits.append(f"more than {gt:g}")
    if n.info.get("choices"):
        bits.append(" | ".join(n.info["choices"]))
    if n.info.get("domain"):
        bits.append(f"a {n.info['domain']}.* entity")
    if n.unit and n.unit != "s":
        bits.append(n.unit)
    if n.required:
        bits.append("required")
    if n.apply == "live":
        bits.append("applies at once")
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
        out += _comment(n.help + _note(n), indent)
        if n.kind == "section" and not commented and n.nullable and here is None:  # set to null: off
            out.append(f"{indent}{n.key}: null   # off")
            out += _render(n.children, doc, indent + "#   ", True)
        elif n.kind == "section" and not commented and here == {}:  # present, every key its default
            out.append(f"{indent}{n.key}: {{}}   # every key its default (replace {{}} to set some)")
            out += _render(n.children, doc, indent + "#   ", True)
        elif n.kind == "section":
            off = commented or here is _MISSING or here is None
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
