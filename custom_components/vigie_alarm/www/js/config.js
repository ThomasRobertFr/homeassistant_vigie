// ---- The configuration editor (Vigie tools › Settings): Vigie's configuration, kept in its Store (config_store.py),
// as a form (one card per section, in groups: CFG_GROUPS; a field per key) or as one commented YAML text. The layout, help, defaults and
// bounds come from vigie_alarm/config (core/schema.py; the names and hints: core/setting_names.py); every save is checked by Vigie as a start would be, and nothing
// is saved if it refuses it. Drawn on load and after a save only, never by the 3 s poll, so what is typed stays.
//
// A field's editor is chosen by its node's info.editor (messages, notifications: messages.js), else its `widget`
// (a dedicated editor: list, keyed, dict… in CFG_EDITORS), else its `kind`. A leaf's editor is
// { html(node, value, id, ctx) -> string, read(el) -> value }:
// `value` as vigie_alarm/config sends it (YAML text for a yaml node, "!secret key" for a reference), `read` gives it
// back from its input ("" or null: unset, the default applies). A list, a keyed collection (zones) and their
// records are drawn by cfgTree as nested parts (.cf-part, data-key: its key in its parent, data-path: its node)
// and read back by cfgRead; `ctx` carries what a part's fields need from around it (a zone's key and area).
let CFG = null;  // the last vigie_alarm/config answer
let cfgMode = "form";  // "form" | "yaml"
let cfgEdits = {};  // form: path -> new value (null: unset; for an optional section, {}: on, null: off)
const CFG_SHORT = "~short";  // a record written as its entity alone: written back so (core/document.py)

const cfgPlaceholder = (n) => CFG?.auto?.[n.path] ? $t`automatic: ${cfgZoneName(CFG.auto[n.path])}` : n.default === undefined || n.default === null ? ""
  : typeof n.default === "object" ? "" : String(n.default);
const cfgNumber = {
  html: (n, v, id) => `<input type="number" id="${id}" step="any" value="${v ?? ""}" placeholder="${esc(cfgPlaceholder(n))}"`
    + `${n.info?.lo !== undefined ? ` min="${n.info.lo}"` : ""}${n.info?.hi !== undefined ? ` max="${n.info.hi}"` : ""}>`,
  read: (el) => el.value === "" ? null : Number(el.value),
};
const cfgText = {
  html: (n, v, id) => `<input type="text" id="${id}" value="${esc(v ?? "")}" placeholder="${esc(cfgPlaceholder(n))}"`
    + ` spellcheck="false">`,
  read: (el) => el.value.trim() === "" ? null : el.value.trim(),
};

// A duration ("20 min", or a plain number in the setting's unit) in seconds; null: not one.
const CFG_UNITS = { s: 1, min: 60, h: 3600, d: 86400 };
const cfgSecs = (v) => {
  const m = String(v ?? "").trim().match(/^(\d+(?:\.\d+)?)\s*(s|min|h|d)?$/);
  return m ? +m[1] * CFG_UNITS[m[2] || "s"] : null;
};

// ---- Home Assistant's states, areas, devices and entities (the frontend's, else the registries once).
function cfgHass() {
  try { return window.parent.document.querySelector("home-assistant").hass || {}; } catch (_) { return {}; }
}
let cfgStatesMemo = null, cfgStatesAt = 0;  // read once per drawing, not once per option
const cfgStates = () => {
  if (!cfgStatesMemo || Date.now() - cfgStatesAt > 2000) { cfgStatesMemo = cfgHass().states || {}; cfgStatesAt = Date.now(); }
  return cfgStatesMemo;
};
let cfgReg = null;  // {areas: {id: name}, area: {entity: area id}, device: {entity: device name}}
async function cfgLoadRegistries() {
  const h = cfgHass();
  if (h.areas && h.entities) {
    const area = {}, device = {};
    for (const [e, x] of Object.entries(h.entities)) {
      const dev = h.devices?.[x.device_id];
      area[e] = x.area_id || dev?.area_id || null;
      device[e] = dev ? dev.name_by_user || dev.name || null : null;
    }
    cfgReg = { areas: Object.fromEntries(Object.values(h.areas).map((a) => [a.area_id, a.name])), area, device };
    return;
  }
  try {
    const [areas, devices, ents] = await Promise.all([ws({ type: "config/area_registry/list" }),
      ws({ type: "config/device_registry/list" }), ws({ type: "config/entity_registry/list_for_display" })]);
    const dev = Object.fromEntries(devices.map((d) => [d.id, d]));
    cfgReg = { areas: Object.fromEntries(areas.map((a) => [a.area_id, a.name])),
      area: Object.fromEntries(ents.entities.map((x) => [x.ei, x.ai || dev[x.di]?.area_id || null])),
      device: Object.fromEntries(ents.entities.map((x) => [x.ei, dev[x.di] ? dev[x.di].name_by_user || dev[x.di].name : null])) };
  } catch (_) { cfgReg = { areas: {}, area: {}, device: {} }; }
}
const cfgZoneName = (k) => { const z = CFG?.values?.zones?.[k]; return z?.name || cfgAreaName(z?.area || k); };
const cfgAreaName = (a) => cfgReg?.areas?.[a] || a;

// Whether an entity fits a field's role (its info.suggest: "binary_sensor[door,window]", "switch.*_alarm", "siren").
function cfgFits(n, e) {
  const pats = n.info?.suggest;
  if (!pats) return true;
  const [dom, obj] = e.split(".");
  return pats.some((p) => {
    const m = p.match(/^(\w+)(?:\[([\w,]+)\])?(?:\.\*(\w+))?$/);
    if (!m || m[1] !== dom) return false;
    if (m[2]) return m[2].split(",").includes(cfgStates()[e]?.attributes?.device_class);
    return !m[3] || obj.endsWith(m[3]);
  });
}

// As HA's own pickers name an entity: its name (without its device's), its device, its area; then its id.
function cfgEntityLabel(e, withArea = true, withId = true) {
  const full = cfgStates()[e]?.attributes?.friendly_name || "", dev = cfgReg?.device?.[e] || "";
  const name = dev && full.startsWith(dev) && full.length > dev.length ? full.slice(dev.length).trim() : full;
  const area = withArea && cfgReg?.area?.[e] ? cfgAreaName(cfgReg.area[e]) : "";
  return [name || e, dev && dev !== name ? dev : "", area].filter(Boolean).join(" · ") + (withId ? ` (${e})` : "");
}
// The entities a field lists, grouped: in a zone (area), that area's entities that fit the role, then its others,
// then the rest of the house; elsewhere, one group.
function cfgEntityGroups(n, area) {
  const domains = [].concat(n.info?.domain || []), states = cfgStates();  // one domain or several
  const ids = Object.keys(states).filter((e) => domains.some((d) => e.startsWith(d + "."))).sort();
  if (!area || !cfgReg) return [{ title: "", ids, withArea: true }];
  const here = ids.filter((e) => cfgReg.area[e] === area), fit = here.filter((e) => cfgFits(n, e)), name = cfgAreaName(area);
  return [{ title: $t`In ${name}`, ids: fit }, { title: $t`Also in ${name}`, ids: here.filter((e) => !fit.includes(e)) },
    { title: $t("Elsewhere"), ids: ids.filter((e) => !here.includes(e)), withArea: true }];
}
// An entity: a text field showing the entity as HA names it; focused, a list of the domain's entities (grouped as
// above), filtered by what is typed (every word, in the name, device, area or id). Enter or a click picks one;
// Enter on a typed entity id keeps it as typed. A value not found (a removed entity) stays, marked.
const cfgEntity = {
  html: (n, v, id) => {
    const spec = { domain: n.info?.domain || [], suggest: n.info?.suggest || null, off: n.info?.off || null };
    return `<input type="text" id="${id}" class="cf-entity" autocomplete="off" spellcheck="false" value="${esc(cfgShownOf(v))}"`
      + ` data-value="${esc(v || "")}" data-spec="${esc(JSON.stringify(spec))}"${v ? ` data-tip="${esc(v)}"` : ""}`
      + ` placeholder="${esc(n.default ? $t`(default: ${n.default}) type to search` : $t("(none) type to search"))}">`;
  },
  read: (el) => el.dataset.value || null,
};
// What an entity field shows: the entity as HA names it (its id on hover); a value not found, its id.
const cfgShownOf = (v) => !v ? "" : v === "false" ? $t("Off") : cfgStates()[v] ? cfgEntityLabel(v, true, false) : $t`${v} (not found)`;
let cfgPopFor = null;  // the entity field whose list is open
function cfgPopShow(input) {
  const spec = JSON.parse(input.dataset.spec || "{}"), n = { info: spec };
  const words = input.dataset.typed ? input.value.trim().toLowerCase().split(/\s+/).filter(Boolean) : [];
  const match = (e) => words.every((w) => `${cfgEntityLabel(e)} ${e}`.toLowerCase().includes(w));
  const groups = cfgEntityGroups(n, cfgCtxOf(input).area).map((g) => ({ ...g, ids: g.ids.filter(match) })).filter((g) => g.ids.length);
  let pop = document.getElementById("cf-pop");
  if (!pop) { pop = document.createElement("div"); pop.id = "cf-pop"; document.body.append(pop); }
  const cur = input.dataset.value;
  pop.innerHTML = (cur ? `<div class="cf-opt cf-clear" data-v="">${$t("(none)")}</div>` : "")
    + (spec.off && !words.length ? `<div class="cf-opt${cur === "false" ? " cur" : ""}" data-v="false">${esc(spec.off)}</div>` : "")
    + groups.map((g) => (g.title ? `<div class="cf-grp">${esc(g.title)}</div>` : "")
      + g.ids.slice(0, 400).map((e) => `<div class="cf-opt${e === cur ? " cur" : ""}" data-v="${esc(e)}">`
        + `<div>${esc(cfgEntityLabel(e, g.withArea === true, false))}</div><div class="cf-oid">${esc(e)}</div></div>`).join("")).join("")
    + (groups.length ? "" : `<div class="cf-none muted small">${words.length ? $t("No match: Enter keeps what is typed if it is an entity id") : $t("No match")}</div>`);
  pop.hidden = false;
  cfgPopFor = input;
  cfgPopPlace();
}
function cfgPopPlace() {  // under its field, or over it where there is more room; again when the window changes (a phone's keyboard)
  const input = cfgPopFor, pop = document.getElementById("cf-pop"), r = input.getBoundingClientRect();
  if (r.bottom < 0 || r.top > innerHeight) return cfgPopHide();  // its field is out of sight
  const below = innerHeight - r.bottom - 12, above = r.top - 12;
  const w = Math.min(innerWidth - 12, Math.max(r.width, 460));  // wide enough for a name, its device and area
  pop.style.left = Math.max(6, Math.min(r.left, innerWidth - w - 6)) + "px";
  pop.style.width = w + "px";
  const up = below < 200 && above > below;
  pop.style.maxHeight = Math.max(Math.min(160, innerHeight - 12), up ? above : below) + "px";
  pop.style.top = up ? "" : r.bottom + 2 + "px";
  pop.style.bottom = up ? innerHeight - r.top + 2 + "px" : "";
}
let cfgResized = 0;
addEventListener("resize", () => { cfgResized = Date.now(); if (cfgPopFor) cfgPopPlace(); });
function cfgPopHide() { const pop = document.getElementById("cf-pop"); if (pop) pop.hidden = true; cfgPopFor = null; }
function cfgPick(input, v) {
  input.dataset.value = v;
  input.value = cfgShownOf(v);
  if (v) input.dataset.tip = v; else delete input.dataset.tip;
  delete input.dataset.typed;
  cfgPopHide();
  cfgPicking = true;  // the change is recorded, not taken for typing
  cfgChanged(input);
  cfgPicking = false;
}
let cfgPicking = false;
const cfgShown = (input) => cfgShownOf(input.dataset.value);
document.addEventListener("focusin", (ev) => {
  if (!ev.target.matches?.("input.cf-entity")) return;
  ev.target.select();
  cfgPopShow(ev.target);
});
document.addEventListener("input", (ev) => {
  if (!ev.target.matches?.("input.cf-entity") || cfgPicking) return;
  ev.target.dataset.typed = "1";
  cfgPopShow(ev.target);
}, true);
document.addEventListener("keydown", (ev) => {
  const input = ev.target;
  if (!input.matches?.("input.cf-entity") || cfgPopFor !== input) return;
  const pop = document.getElementById("cf-pop"), opts = [...pop.querySelectorAll(".cf-opt")];
  const i = opts.findIndex((o) => o.classList.contains("act"));
  if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
    ev.preventDefault();
    const j = Math.max(0, Math.min(opts.length - 1, i + (ev.key === "ArrowDown" ? 1 : -1)));
    opts.forEach((o, k) => o.classList.toggle("act", k === j));
    opts[j]?.scrollIntoView({ block: "nearest" });
  } else if (ev.key === "Enter") {
    ev.preventDefault();
    const typed = input.value.trim();
    if (i >= 0) cfgPick(input, opts[i].dataset.v);
    else if (input.dataset.typed && /^[a-z_]+\.[\w-]+$/.test(typed)) cfgPick(input, typed);
    else if (opts.filter((o) => o.dataset.v).length === 1) cfgPick(input, opts.find((o) => o.dataset.v).dataset.v);
  } else if (ev.key === "Escape") {
    input.value = cfgShown(input);
    delete input.dataset.typed;
    cfgPopHide();
  }
});
document.addEventListener("mousedown", (ev) => {
  const o = ev.target.closest?.("#cf-pop .cf-opt");
  if (o && cfgPopFor) { ev.preventDefault(); cfgPick(cfgPopFor, o.dataset.v); }
  else if (o === null && ev.target.closest?.("#cf-pop")) ev.preventDefault();  // its scrollbar, a group title
});
document.addEventListener("focusout", (ev) => {
  const input = ev.target;
  if (!input.matches?.("input.cf-entity")) return;
  if (input.dataset.typed && !input.value.trim()) cfgPick(input, "");  // emptied: unset
  else { input.value = cfgShown(input); delete input.dataset.typed; }
  if (cfgPopFor === input) cfgPopHide();
});
document.addEventListener("scroll", (ev) => { 
  if (!cfgPopFor || ev.target.closest?.("#cf-pop")) return;
  if (Date.now() - cfgResized < 1000) cfgPopPlace(); else cfgPopHide();  // the keyboard just opened: the browser scrolls to the field
}, true);
// An area (a zone's): HA's areas; empty, the zone's key.
const cfgAreaPick = {
  html: (n, v, id, ctx) => {
    const areas = Object.entries(cfgReg?.areas || {}).sort((a, b) => a[1].localeCompare(b[1]));
    if (!areas.length) return cfgText.html(n, v, id);
    const missing = v && !cfgReg.areas[v] ? `<option value="${esc(v)}" selected>${$t`${esc(v)} (not found)`}</option>` : "";
    const def = ctx?.key ? $t`(default: ${cfgReg.areas[ctx.key] ? cfgAreaName(ctx.key) : $t`${ctx.key}, not an area`})` : $t("(none)");
    return `<select id="${id}" class="cf-area"><option value="">${esc(def)}</option>${missing}`
      + areas.map(([a, name]) => `<option value="${esc(a)}"${a === v ? " selected" : ""}>${esc(name)}</option>`).join("") + "</select>";
  },
  read: (el) => el.value || null,
};
const cfgArea = (cls) => ({
  html: (n, v, id) => `<textarea id="${id}" class="${cls}" rows="${Math.min(14, Math.max(cls === "mono" ? 3 : 2, String(v ?? "").split("\n").length + 1))}"`
    + ` spellcheck="${cls === "mono" ? "false" : "true"}" placeholder="${esc(n.default && typeof n.default === "object"
      ? $t`default: ${JSON.stringify(n.default)}` : cfgPlaceholder(n))}">${esc(v ?? "")}</textarea>`,
  read: (el) => el.value.trim() === "" ? null : el.value,
});
// A switch: unset while at its default and not written (data-had), so a save writes only what was set.
// One whose default isn't on or off (info.auto: what it is while unset): a choice of the three.
const cfgBool = {
  html: (n, v, id) => n.info?.auto ? `<select id="${id}" class="cf-auto"><option value="">${$t`Automatic: ${esc($t(n.info.auto))}`}</option>`
    + [["1", true, $t("on")], ["0", false, $t("off")]].map(([k, x, name]) => `<option value="${k}"${v === x ? " selected" : ""}>${name}</option>`).join("") + "</select>"
    : `<input type="checkbox" class="switch" id="${id}" data-def="${n.default ? 1 : 0}"`
    + `${v === null || v === undefined ? "" : ` data-had="1"`}${(v ?? n.default) ? " checked" : ""}>`,
  read: (el) => el.matches(".cf-auto") ? (el.value === "" ? null : el.value === "1") : !el.dataset.had && el.checked === (el.dataset.def === "1") ? null : el.checked,
};
const cfgWord = (n, c) => n.info?.labels?.[c] ? $t(n.info.labels[c]) : c;  // a choice in words
const cfgChoice = {
  html: (n, v, id) => `<select id="${id}"><option value="">${esc(n.default !== undefined && n.default !== null && n.default !== "" ? $t`(default: ${cfgWord(n, n.default)})` : "—")}</option>`
    + (n.info?.choices || []).map((c) => `<option value="${esc(c)}"${c === v ? " selected" : ""}>${esc(cfgWord(n, c))}</option>`).join("") + "</select>",
  read: (el) => el.value || null,
};

// ---- The tree editor: a value of any node, recursively. A part per value: a field (a leaf: its editor), a
// record or a nested section (its fields; an optional one with its on switch), a list (its items, moved,
// removed and added), a keyed collection (an entry per key: added with a new key, removed; a key never
// changes). cfgRead gives the value back in the shape vigie_alarm/config sent it.
// A hazard's warn_… section in a few words ("Voice after 60 s, sirens at once"); "": not set, its default applies
function cfgWarnSum(v) {
  if (v === null || v === undefined) return "";
  const at = (name, s) => s ? `${name} ${cfgSecs(s.after) ? $t`after ${esc(s.after)}` : $t("at once")}` : "";
  const t = [at($t("voice"), v.voice), at($t("sirens"), v.sirens)].filter(Boolean).join(", ");
  return t ? t[0].toUpperCase() + t.slice(1) : $t("Notifications only");
}
document.addEventListener("input", (ev) => {
  const el = ev.target.closest?.(".cf-sub:has(> legend .cf-warnsum)");
  if (el) el.querySelector(":scope > legend .cf-warnsum").textContent = cfgWarnSum(cfgRead(el));
});
document.addEventListener("input", (ev) => {  // a record's type picked: its fields shown; first (capture), as what is hidden isn't read
  if (!ev.target.matches?.('.cf-part[data-key="type"] > select')) return;
  ev.target.closest(".cf-rec").querySelectorAll(":scope > [data-types]").forEach((p) => { p.hidden = !p.dataset.types.split(" ").includes(ev.target.value); });
}, true);
// The rarely used settings (the schema's `advanced`) still at their default: after a button that shows them, in their
// section or record. Hidden by the stylesheet only (.cf-more, .cf-adv): they are read and saved like the others.
const cfgIsSet = (n, v) => v !== null && v !== undefined && (n.kind === "section" && !n.optional
  ? (n.children || []).some((c) => cfgIsSet(c, v[c.key])) : JSON.stringify(v) !== JSON.stringify(n.default ?? (Array.isArray(v) ? [] : n.kind === "bool" ? false : "")));
const cfgIsSetAt = (n) => n.children && !(n.optional && CFG.present.includes(n.path)) ? n.children.some(cfgIsSetAt) : n.children ? true : cfgIsSet(n, CFG.values[n.path]);
function cfgFolded(kids) {  // [[node, its HTML, set]]
  const adv = kids.filter(([n, , set]) => n.advanced && !set);
  return kids.filter((k) => !adv.includes(k)).map(([, html]) => html).join("")
    + (adv.length ? `<button class="cf-more" data-more="1" aria-expanded="false">${ic("chevron-right")}${$t("Advanced")}</button>`
      + adv.map(([, html]) => html.replace('class="', 'class="cf-adv ')).join("") : "");
}
function cfgUnfold(el) {
  for (let a = el?.closest(".cf-adv"); a; a = a.parentElement.closest(".cf-adv")) a.parentElement.querySelector(":scope > .cf-more").setAttribute("aria-expanded", "true");
}
document.addEventListener("click", (ev) => {
  const b = ev.target.closest?.("#cfg-editor .cf-more");
  if (!b) return;
  ev.preventDefault();
  b.setAttribute("aria-expanded", b.getAttribute("aria-expanded") !== "true");
});
// A setting's readable name; on hover its code name (the YAML's, the docs' and the refusals') and its limits, after its hint
// where there is no room for it (`hint`: a zone's or a list's field, its name underlined). Name and hint: core/setting_names.py.
const cfgHint = (n) => n.hint ? $t(n.hint) : "";
const cfgCode = (n) => n.path.replace(/^.*(\*\.|\[\]\.?)/, "") || n.key;
const cfgTip = (n, hint = false) => esc([hint && cfgHint(n), [cfgCode(n), cfgBounds(n)].filter(Boolean).join(" · ")].filter(Boolean).join("\n"));
const cfgLabel = (n, tag = "span", hint = false) => `<${tag} class="cf-name${hint && n.hint ? " cf-hinted" : ""}" data-tip="${cfgTip(n, hint)}">${esc(n.name ? $t(n.name) : n.key)}</${tag}>`;
const cfgHintBox = (n) => n.hint ? `<div class="cf-help muted small">${esc(cfgHint(n))}</div>` : "";
// A setting's path in words ("Garden watch › Floodlight", "Zones › Living room").
function cfgPathName(path) {
  const [top, key, ...rest] = path.split("."), n = cfgNode(top);
  if (!n) return path;
  const at = n.widget === "keyed" ? cfgNode([top, "*", ...rest].join(".")) : cfgNode(path);
  const parts = [n, ...(n.widget === "keyed" && key ? [{ name: "", key: top === "zones" ? cfgZoneName(key) : key }] : []), ...(at && at !== n && at.name ? [at] : [])];
  return parts.map((x) => x.name ? $t(x.name) : x.key).join(" › ");
}
function cfgTree(n, v, key, ctx = {}) {
  const types = n.info?.types;  // a field for some of its record's types only (access): hidden for the others, and then unset
  const attrs = `data-key="${esc(key)}" data-path="${esc(n.path)}"${types ? ` data-types="${esc(types.join(" "))}"${types.includes(ctx.type) ? "" : " hidden"}` : ""}`;
  if (n.kind === "section") {
    const on = !n.optional || (v !== null && v !== undefined);
    const kids = cfgFolded((n.children || []).map((c) => [c, cfgTree(c, v?.[c.key] ?? null, c.key, { ...ctx, type: v?.type }), cfgIsSet(c, v?.[c.key])]));
    const rec = `<div class="cf-rec"${on ? "" : " hidden"}>${kids}</div>`;
    if (key === "") return `<div class="cf-part cf-record" ${attrs}${v?.[CFG_SHORT] ? " data-short=\"1\"" : ""}>${rec}</div>`;
    const sw = n.optional ? `<label class="small"><input type="checkbox" class="cf-on"${on ? " checked" : ""}> ${esc($t(n.info?.on || "on"))}</label>`
      + (n.info?.warn ? ` <b class="small cf-warnsum">${esc(cfgWarnSum(v))}</b>` : "") : "";
    return `<fieldset class="cf-part cf-sub${on ? "" : " off"}" ${attrs}><legend>${cfgLabel(n, "b")} ${sw}</legend>${cfgHintBox(n)}${rec}</fieldset>`;
  }
  if (n.item && n.widget === "keyed" && (v === null || (typeof v === "object" && !Array.isArray(v)))) {
    const entries = Object.entries(v || {}).map(([k, x]) => cfgEntry(n, k, x)).join("");
    return `<div class="cf-part cf-keyed" ${attrs}>${entries}<div class="cf-ladd"><input type="text" class="cf-newkey"`
      + ` placeholder="${$t("new key: lowercase, digits, _")}" spellcheck="false"><button data-keyed-add="1">${ic("plus")} ${$t("Add")}</button></div></div>`;
  }
  if (n.item && n.widget === "dict" && (v === null || (typeof v === "object" && !Array.isArray(v)))) {
    const rows = Object.entries(v || {}).map(([k, x]) => cfgKv(n, k, x, ctx)).join("");
    return `<div class="cf-part cf-dict" ${attrs}>${rows}<div class="cf-ladd"><button data-dict-add="1">${ic("plus")} ${$t("Add")}</button>`
      + `${n.item.hint ? ` <span class="muted small">${esc(cfgHint(n.item))}</span>` : ""}</div></div>`;
  }
  if (n.item && n.widget === "list" && (v === null || Array.isArray(v))) {
    const items = v ?? (Array.isArray(n.default) ? n.default : []);
    const what = n.item.hint ? ` <span class="muted small">${esc(cfgHint(n.item))}</span>` : "";
    const builtin = v == null && n.default == null ? `<div class="muted small">${$t("Unset: the built-in default.")}</div>` : "";
    const fromArea = ctx.area && cfgListEntity(n.item) ? `<button data-list-area="1" data-tip="${$t("Add what fits this list in the zone's area")}">${ic("plus")} ${$t("From the area")}</button>` : "";
    const head = key && key !== n.path ? `<div class="cf-lhead">${cfgLabel(n, "b")}${cfgHintBox(n)}</div>` : "";
    return `<div class="cf-part cf-list" ${attrs}>${head}${builtin}${items.map((x) => cfgItem(n.item, x, ctx)).join("")}`
      + `<div class="cf-ladd"><button data-list-add="1">${ic("plus")} ${$t("Add")}</button>${fromArea}${what}</div></div>`;
  }
  // a leaf (or a value its fields can't show: a YAML box)
  const ed = n.item ? cfgArea("mono") : cfgEditor(n);
  const label = key === "" ? "" : `<span class="small">${cfgLabel(n, "span", true)}${n.required ? " *" : ""}</span>`;
  return `<label class="cf-part cf-ifield" ${attrs} data-kind="${esc(n.kind)}">${label}${ed.html(n, v, "", ctx)}</label>`;
}
// A dictionary's row: its key (picked as info.keys says: a choice, an entity, a text), its value, remove.
const cfgDictDefault = (n, k) => (k && n.info?.keys?.defaults?.[CFG?.values?.language || "en"]?.[k]) || "";
function cfgKv(n, k, x, ctx) {
  const ks = n.info.keys, kn = { path: `${n.path}{}`, kind: ks.kind, info: ks };
  const key = ks.kind === "choice"
    ? `<select class="cf-key"><option value="">${$t("(pick one)")}</option>${ks.choices.map((c) => `<option${c === k ? " selected" : ""}>${esc(c)}</option>`).join("")}`
      + `${k && !ks.choices.includes(k) ? `<option selected>${esc(k)}</option>` : ""}</select>`
    : ks.kind === "entity" ? cfgEntity.html(kn, k || null, "", ctx).replace('class="cf-entity"', 'class="cf-entity cf-key"')
      : `<input type="text" class="cf-key" value="${esc(k || "")}" placeholder="${$t("key")}" spellcheck="false">`;
  const def = cfgDictDefault(n, k);
  return `<div class="cf-item cf-kv"><span class="cf-kkey cf-ifield">${key}</span>${cfgTree(def ? { ...n.item, default: def } : n.item, x, "", ctx)}`
    + `<span class="cf-ibtn"><button data-list-del="1" data-tip="${$t("Remove this one")}">${ic("close")}</button></span></div>`;
}
function cfgItem(it, x, ctx) {
  return `<div class="cf-item">${cfgTree(it, x, "", ctx)}<span class="cf-ibtn">`
    + `<button data-list-move="-1" data-tip="${$t("Up")}">${ic("chevron-up")}</button><button data-list-move="1" data-tip="${$t("Down")}">${ic("chevron-down")}</button>`
    + `<button data-list-del="1" data-tip="${$t("Remove this item")}">${ic("close")}</button></span></div>`;
}
const cfgZoneCtx = (k, x) => ({ key: k, area: x?.area || k });
// An entry's fields are drawn when it is first opened (a house's zones hold thousands of options); until then
// it reads back as it was given (cfgLazy).
const cfgLazy = new Map();  // lazy id -> {n, k, x}
let cfgLazyId = 0;
function cfgEntry(n, k, x, open = false) {
  const head = `<details class="cf-entry" data-entry="${esc(k)}"${open ? " open" : ""}`;
  const name = n.path === "zones" ? x?.name || cfgAreaName(x?.area || k) : x?.name || $t({ fire: "Fire", leak: "Leak" }[k] || k);
  const summary = `<summary>${ic("chevron-right")}<b class="cf-name" data-tip="${esc(k)}">${esc(name)}</b>${cfgYamlBtn()}`
    + `<button class="cf-unset" data-keyed-del="1" data-tip="${$t`Remove ${esc(k)}`}">${ic("close")}</button></summary>`;
  if (open) return `${head}>${summary}${cfgTree(n.item, x || {}, "", cfgZoneCtx(k, x))}</details>`;
  const id = String(++cfgLazyId);
  cfgLazy.set(id, { n, k, x: x || {} });
  return `${head} data-lazy="${id}">${summary}</details>`;
}
function cfgFill(entry) {
  const lazy = entry.dataset.lazy && cfgLazy.get(entry.dataset.lazy);
  if (!lazy) return;
  entry.insertAdjacentHTML("beforeend", cfgTree(lazy.n.item, lazy.x, "", cfgZoneCtx(lazy.k, lazy.x)));
  cfgLazy.delete(entry.dataset.lazy);
  delete entry.dataset.lazy;
}
document.addEventListener("toggle", (ev) => { if (ev.target.matches?.(".cf-entry[data-lazy]") && ev.target.open) cfgFill(ev.target); }, true);
// The entity field of a list's item (the item itself, or its record's first entity field), or null.
const cfgListEntity = (it) => it.kind === "entity" ? it : (it.children || []).find((c) => c.kind === "entity") || null;

// ---- One part as YAML: a section, a zone or a hazard (its button: while open). Its box comes beside the form's fields, which are only hidden: they keep what was typed
// and still read back. Its text comes from Vigie with what isn't saved yet, and once changed goes with the save
// (`parts`), over the fields'. Back to the form: the text is dropped.
const cfgYamlBtn = () => `<button class="cf-yamlbtn" data-as-yaml="1" data-tip="${$t("Edit this part as YAML")}">${ic("code-braces")}<span>YAML</span></button>`;
const cfgHost = (el) => el.closest(".cf-entry, .cfg-sec");
const cfgYamlPath = (host) => host.dataset.sec || `${host.parentElement.dataset.path}.${host.dataset.entry}`;
const cfgYamlOf = (host) => host.querySelector(":scope > .cf-yaml");
const cfgYamlChanged = (root) => [...root.querySelectorAll(".cf-yaml.changed")];
const cfgParts = (root = $("cfg-editor")) => Object.fromEntries(cfgYamlChanged(root).map((b) => [b.dataset.part, b.querySelector(".ye-ta").value]));
const cfgHasEdits = () => Object.keys(cfgEdits).length > 0 || cfgYamlChanged($("cfg-editor")).length > 0;
function cfgYamlClose(host) {
  cfgYamlOf(host).remove();
  host.classList.remove("as-yaml");
  const btn = host.querySelector(":scope > summary > .cf-yamlbtn");
  btn.innerHTML = `${ic("code-braces")}<span>YAML</span>`;
  btn.dataset.tip = $t("Edit this part as YAML");
}
async function cfgYamlToggle(host, btn) {
  const box = cfgYamlOf(host);
  if (box) {
    if (box.classList.contains("changed") && !await sure($t("Drop the YAML changes not saved?"), $t("Drop"), { danger: true })) return;
    if (!box.isConnected) return;
    cfgYamlClose(host);
    cfgDirty(cfgHasEdits());
    return;
  }
  const path = cfgYamlPath(host), parts = cfgParts();
  btn.disabled = true;
  let text;
  try {
    text = (await ws({ type: "vigie_alarm/config_yaml", path, changes: cfgEdits, parts })).yaml;
  } catch (e) { failed(`YAML: ${errText(e)}`); return; } finally { btn.disabled = false; }
  if (!host.isConnected || cfgYamlOf(host)) return;
  const inner = cfgYamlChanged(host).length > 0;  // parts of it edited as YAML: they are in its text now
  host.querySelectorAll(".as-yaml").forEach(cfgYamlClose);
  if (host.tagName === "DETAILS") host.open = true;
  host.querySelector(":scope > summary").insertAdjacentHTML("afterend",
    `<div class="cf-yaml${inner ? " changed" : ""}" data-part="${esc(path)}">${yamlBox("", text, `${path} (YAML)`)}</div>`);
  host.classList.add("as-yaml");
  btn.innerHTML = `${ic("form-textbox")}<span>${$t("Form")}</span>`;
  btn.dataset.tip = $t("Back to the form");
  const ta = cfgYamlOf(host).querySelector(".ye-ta");
  yamlPaint(ta);
  cfgYamlOf(host).orig = inner ? null : ta.value;
  cfgMarks();
}
document.addEventListener("input", (ev) => {
  const box = ev.target.closest?.("#cfg-editor .cf-yaml");
  if (!box) return;
  box.classList.toggle("changed", ev.target.value !== box.orig);
  box.classList.remove("bad");
  cfgDirty(cfgHasEdits());
});
// A setting to show: the parts around it shown as YAML go back to the form, unless one has changes. That one, or null.
function cfgReveal(el) {
  cfgUnfold(el);
  for (let host = cfgHost(el); host; host = cfgHost(host.parentElement)) {
    if (host.tagName === "DETAILS") host.open = true;
    if (!host.classList.contains("as-yaml")) continue;
    if (cfgYamlOf(host).classList.contains("changed")) return cfgYamlOf(host);
    cfgYamlClose(host);
  }
  return null;
}

let cfgAll = null;  // path -> node, items included (built once per schema)
function cfgNode(path) {
  if (!cfgAll || cfgAll.schema !== CFG.schema) {
    const all = { schema: CFG.schema };
    const walk = (n) => { all[n.path] = n; (n.children || []).forEach(walk); if (n.item) walk(n.item); };
    CFG.schema.forEach(walk);
    cfgAll = all;
  }
  return cfgAll[path];
}
const cfgKids = (el, sel) => [...el.querySelectorAll(sel)];
function cfgRead(el) {
  const n = cfgNode(el.dataset.path);
  if (el.classList.contains("cf-record") || el.classList.contains("cf-sub")) {
    if (n.optional && el.classList.contains("cf-sub") && !el.querySelector(":scope > legend .cf-on").checked) return null;
    const out = Object.fromEntries(cfgKids(el, ":scope > .cf-rec > .cf-part").map((p) => [p.dataset.key, p.dataset.types && p.hidden ? null : cfgRead(p)]));
    if (el.dataset.short) out[CFG_SHORT] = true;
    return out;
  }
  if (el.classList.contains("cf-keyed")) {
    return Object.fromEntries(cfgKids(el, ":scope > .cf-entry").map((e) => [e.dataset.entry,
      e.dataset.lazy ? cfgLazy.get(e.dataset.lazy).x : cfgRead(e.querySelector(":scope > .cf-part"))]));
  }
  if (el.classList.contains("cf-list")) return cfgKids(el, ":scope > .cf-item > .cf-part").map(cfgRead);
  if (el.classList.contains("cf-kinds")) return JSON.parse(el.dataset.v || "{}");  // messages, notifications (messages.js)
  if (el.classList.contains("cf-dict")) {
    return Object.fromEntries(cfgKids(el, ":scope > .cf-kv").map((row) => {
      const k = row.querySelector(":scope > .cf-kkey > .cf-key");
      return [((k.dataset.value ?? k.value) || "").trim(), cfgRead(row.querySelector(":scope > .cf-part"))];
    }).filter(([k]) => k));
  }
  const input = el.querySelector(":scope > input, :scope > select, :scope > textarea");
  return (n.item ? cfgArea("mono") : cfgEditor(n)).read(input);
}
// The part at a path below a root part ("living.contacts[1].entity"; a keyed collection's first step is a key).
function cfgPartAt(root, rel) {
  let el = root;
  for (const step of rel.match(/[^.[\]]+|\[\d+\]/g) || []) {
    if (!el) return null;
    if (step.startsWith("[")) el = el.querySelectorAll(":scope > .cf-item > .cf-part")[+step.slice(1, -1)];
    else if (el.classList.contains("cf-keyed")) {
      const entry = el.querySelector(`:scope > .cf-entry[data-entry="${CSS.escape(step)}"]`);
      if (entry) { cfgFill(entry); entry.open = true; }
      el = entry?.querySelector(":scope > .cf-part");
    } else el = el.querySelector(`:scope > .cf-rec > .cf-part[data-key="${CSS.escape(step)}"]`);
  }
  return el;
}

const cfgTreeEditor = {  // a list or keyed collection at the top: its tree; given YAML text, or without an item
  // schema to draw (e.g. vacation.scenarios), a YAML box (cfgTree would come back here for ever)
  html: (n, v, id) => typeof v === "string" || !n.item ? cfgArea("mono").html(n, v, id)
    : cfgTree(n, v, n.path).replace("<div ", `<div id="${id}" `),
  read: (el) => cfgArea("mono").read(el),
};
const cfgChanged = (el) => el.dispatchEvent(new Event("input", { bubbles: true }));  // recorded as typing is

const CFG_EDITORS = {  // by widget (dedicated editors), then by kind
  list: cfgTreeEditor, keyed: cfgTreeEditor, dict: cfgTreeEditor, scalar: cfgText,
  int: cfgNumber, float: cfgNumber, decimal: cfgNumber, duration: cfgText,
  text: cfgText, entity: cfgEntity, time: cfgText, area: cfgAreaPick,
  longtext: cfgArea(""), yaml: cfgArea("mono"),
  bool: cfgBool, choice: cfgChoice,
};
const cfgEditor = (n) => CFG_EDITORS[n.info?.editor] || CFG_EDITORS[n.widget] || CFG_EDITORS[n.kind] || cfgArea("mono");

const cfgId = (path) => "cf-" + path.replace(/[^a-z0-9_]/gi, "-");
const cfgNodes = (nodes, out = {}) => { for (const n of nodes) { out[n.path] = n; cfgNodes(n.children || [], out); } return out; };
const cfgBounds = (n) => {
  const i = n.info || {}, b = [];
  if (i.lo !== undefined && i.hi !== undefined) b.push($t`${i.lo} to ${i.hi}`);
  else if (i.lo !== undefined) b.push(`≥ ${i.lo}`);
  else if (i.gt !== undefined) b.push(`> ${i.gt}`);
  if (n.unit && n.kind !== "duration") b.push($t(n.unit));  // a duration is written with its own
  return b.join(" · ");
};

// A setting's row: its name and hint, then its control: beside them when it is short, under them for a list or a long text.
// Alone in its card (`alone`: zones, blinds…), the card has its name. The ✕ is a list's, whose default isn't "none": emptying any
// other control is enough.
const CFG_BESIDE = ["int", "float", "decimal", "duration", "time", "bool", "choice", "text", "entity"];
const cfgBeside = (n) => !n.item && CFG_BESIDE.includes(n.kind);
function cfgField(n, alone = false) {
  const has = Object.prototype.hasOwnProperty.call(CFG.values, n.path);
  const v = has ? CFG.values[n.path] : null;
  const unset = !alone && n.widget === "list" && n.item && !n.required;
  const meta = n.required && !has ? $t("required") : "";
  return `<div class="cf-row${cfgBeside(n) && !alone ? " beside" : ""}" data-path="${esc(n.path)}">
    <div class="cf-about">${alone && !meta ? "" : `<div class="cf-head">${alone ? "" : `<label for="${cfgId(n.path)}">${cfgLabel(n, "b")}</label>`}
      ${meta ? `<span class="muted small">${esc(meta)}</span>` : ""}
      ${unset ? `<button class="cf-unset" data-unset="${esc(n.path)}" ${has ? "" : "hidden"} data-tip="${$t("Remove: back to the default")}">${ic("close")}</button>` : ""}</div>`}
    ${alone ? "" : cfgHintBox(n)}</div>
    <div class="cf-input" data-kind="${esc(n.kind)}">${cfgEditor(n).html(n, v, cfgId(n.path))}</div>
  </div>`;
}

// The form's groups, in order: each one's title and its sections, each with its icon (core.js MDI). A section in no
// group would come last, under "Other" (test_panel_js.py checks that there is none).
const CFG_GROUPS = [
  { title: () => $t("The house"), icons: { zones: "floor-plan", garden: "tree", hazards: "fire", tamper: "shield-alert", internet: "web", sensor_health: "alert-outline" } },
  { title: () => $t("People and access"), icons: { access: "account-key", visits: "door-open", duress: "account-alert" } },
  { title: () => $t("Arming and modes"), icons: { alarm: "shield-home", arming: "home-account", entry: "timer-sand",
    night: "weather-night", vacation: "beach" } },
  { title: () => $t("When the alarm goes off"), icons: { triggered: "alarm-light", home_and_night: "bed", sounds: "volume-high", lights: "lightbulb-on-outline", blinds: "blinds" } },
  { title: () => $t("Messages and notifications"), icons: { messages: "message-text-outline", tts: "account-voice",
    notifications: "bell-ring-outline", notify: "cellphone-message", whatsapp: "whatsapp" } },
  { title: () => $t("Vision model"), icons: { person_check: "account-search-outline", offline: "web-off", gemini: "creation",
    openai: "brain", prompts: "text-box-edit-outline", summary: "clipboard-text-outline" } },
  { title: () => $t("Pictures and storage"), icons: { capture: "camera-outline", storage: "harddisk", retention: "calendar-clock", drive: "google-drive", frigate: "video-outline" } },
  { title: () => $t("General"), icons: { language: "translate", panel: "monitor-dashboard" } },
];
// Each section's part of the documentation: a page of the site and its heading, where it says what the section does (and links
// to how to set it, when that is elsewhere). test_panel_js.py checks them against docs/.
const DOCS_SITE = "https://www.thomas-robert.fr/ha/vigie/";
const CFG_DOCS = {
  zones: "configuration/#zones", garden: "how-it-works/#the-garden", hazards: "how-it-works/#fire-and-leaks", tamper: "how-it-works/#tampering",
  internet: "configuration/#internet", sensor_health: "configuration/#sensor-health",
  access: "configuration/#who-can-come-in", visits: "modes/#visits", duress: "how-it-works/#a-silent-call-for-help",
  alarm: "how-it-works/#alarm-states", arming: "how-it-works/#arming-and-disarming", entry: "how-it-works/#doors-and-windows",
  night: "configuration/#night-mode", vacation: "modes/#presence-simulation",
  triggered: "how-it-works/#the-alarm-going-off", home_and_night: "how-it-works/#the-alarm-going-off", sounds: "configuration/#sirens",
  lights: "how-it-works/#the-alarm-going-off", blinds: "how-it-works/#the-alarm-going-off",
  messages: "configuration/#spoken-messages", tts: "configuration/#spoken-messages-and-notifications", notifications: "configuration/#notifications-1",
  notify: "configuration/#notifications", whatsapp: "whatsapp/",
  person_check: "how-it-works/#the-person-check", offline: "how-it-works/#without-internet", gemini: "setup/#what-it-changes",
  openai: "setup/#an-openai-compatible-or-local-model", prompts: "how-it-works/#the-person-check", summary: "how-it-works/#sirens-and-signs",
  capture: "configuration/#disk-use", storage: "configuration/#disk-use", retention: "configuration/#disk-use", drive: "setup/#google-drive-off-site-copies",
  frigate: "frigate/#3-configure-vigie",
  language: "configuration/#other-settings", panel: "configuration/#other-settings",
};
const cfgDocBtn = (n) => {
  const what = $t`Documentation: ${n.name ? $t(n.name) : n.key}`;
  return `<a class="cf-doc" href="${DOCS_SITE}${CFG_DOCS[n.key] || "configuration/#other-settings"}" target="_blank" rel="noopener" aria-label="${esc(what)}">${ic("help-circle-outline")}</a>`;
};
const cfgSecIcon = (key) => `<span class="cf-ic">${ic(CFG_GROUPS.find((g) => g.icons[key])?.icons[key] || "cog")}</span>`;
function cfgForm() {
  const left = new Map(CFG.schema.map((n) => [n.key, n]));
  const take = (key) => { const n = left.get(key); left.delete(key); return n; };
  const groups = CFG_GROUPS.map((g) => [g.title(), Object.keys(g.icons).map(take).filter(Boolean)]);
  groups.push([$t("Other"), [...left.values()]]);
  return groups.filter(([, nodes]) => nodes.length).map(([title, nodes]) =>
    `<div class="cfg-group"><h3>${title}</h3>${nodes.map((n) => cfgSection(n, true)).join("")}</div>`).join("");
}

function cfgSection(n, top) {
  if (n.kind !== "section") {  // a top-level value (language, zones…): a card of its own
    return top ? `<details class="cfg-sec card" data-sec="${esc(n.path)}"><summary>${ic("chevron-right")}${cfgSecIcon(n.key)}${cfgLabel(n, "b")}`
      + `<span class="muted small cf-sum">${esc(cfgHint(n))}</span>${n.kind === "yaml" ? cfgYamlBtn() : ""}${cfgDocBtn(n)}</summary>${cfgHintBox(n)}${cfgField(n, true)}</details>`
      : cfgField(n);
  }
  // An optional section is on while present; a nullable one is off while null (absent: its defaults).
  const on = n.nullable ? !(CFG.off || []).includes(n.path) : !n.optional || CFG.present.includes(n.path) || !!cfgEdits[n.path];
  const body = cfgFolded((n.children || []).map((c) => [c, cfgSection(c, false), cfgIsSetAt(c)]));
  const to = n.nullable ? (on ? "off" : "default") : n.optional ? (on ? "remove" : "on") : "";
  const toggle = to ? `<button class="cf-toggle" data-section="${esc(n.path)}" data-to="${to}">${on ? $t("Turn off") : $t("Turn on")}</button>` : "";
  if (!top) {
    const line = (n.children || []).every((c) => cfgBeside(c) && !c.hint && !c.advanced);  // short ones that need no word: on one line
    return `<fieldset class="cf-sub${on ? "" : " off"}${line ? " cf-line" : ""}"><legend>${cfgLabel(n, "b")}`
      + `${on ? "" : ` <span class="pill">${$t("off")}</span>`} ${toggle}</legend>${cfgHintBox(n)}${on ? body : ""}</fieldset>`;
  }
  return `<details class="cfg-sec card${on ? "" : " off"}" data-sec="${esc(n.path)}"><summary>${ic("chevron-right")}${cfgSecIcon(n.key)}${cfgLabel(n, "b")}`
    + `<span class="muted small cf-sum">${esc(cfgHint(n))}</span>${n.optional && !on ? `<span class="pill">${$t("off")}</span>` : ""}${on ? cfgYamlBtn() : ""}${toggle}${cfgDocBtn(n)}</summary>`
    + cfgHintBox(n)
    + (on ? body : `<p class="muted small">${$t("Turn it on to fill its settings.")}</p>`) + `</details>`;
}

function cfgStatus() {
  const s = CFG.status;
  return s.pending?.length ? `<span class="pill warn" data-tip="${esc(s.pending.map(cfgPathName).join("\n"))}">${$n(s.pending.length, "# change saved, to apply", "# changes saved, to apply")}</span>`
    : s.revision ? "" : `<span class="small muted">${$t("Nothing saved yet")}</span>`;
}

function renderConfig(note = "") {
  const host = $("cfg-editor");
  if (!CFG) return;
  const err = CFG.status.startup_error;
  const banner = err ? `<div class="card cfg-error"><b>${$t("Vigie isn't running: its configuration was refused.")}</b><br><code>${esc(err)}</code>`
    + `<br><span class="small">${$t("Fix it here, then press Save and start.")}</span></div>` : "";
  const warns = CFG.status.warnings || [];  // what a later version will refuse (core/tolerance.py, messages.py's deprecated)
  const todo = warns.length ? `<div class="card cfg-warnings small"><b>${$t("To change in the configuration")}</b> ${$t("(the alarm runs with it):")}`
    + `<ul>${warns.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`
    + `${CFG.status.outdated ? `<button id="cfg-renew">${$t("Save the new forms")}</button>` : ""}</div>` : "";
  const history = CFG.status.revision ? `<details class="cfg-hist"><summary class="small muted">${$t("History")}</summary>`
    + `<div class="small">${$t`Revision ${CFG.status.revision}, saved ${when(CFG.status.saved_at)} (${esc(CFG.status.source)})`}</div>` + CFG.status.history.map((h) => `<div class="small">${$t`Revision ${h.revision}, ${when(h.saved_at)}`} (${esc(h.source)}) `
      + `<button data-restore="${h.revision}">${$t("Back to it")}</button></div>`).join("") + `</details>` : "";
  const body = cfgMode === "yaml"
    ? yamlBox("cfg-yaml", CFG.yaml, "YAML")
    : cfgForm();
  host.innerHTML = banner + todo + `<div class="cfg-bar cfg-top">
      <span class="seg"><button data-cfg-mode="form" aria-pressed="${cfgMode === "form"}">${$t("Form")}</button><button data-cfg-mode="yaml" aria-pressed="${cfgMode === "yaml"}">YAML</button></span>
      ${cfgMode === "form" ? `<input type="search" id="cfg-q" placeholder="${$t("Search settings")}" value="${esc(cfgQuery)}" spellcheck="false">` : ""}
      ${cfgMode === "form" ? `<button id="cfg-chg" aria-pressed="false" hidden data-tip="${$t("Show only the settings changed and not saved yet")}"></button>` : ""}
      <button id="cfg-save" disabled data-tip="${$t("Vigie goes on with the settings it runs")}">${$t("Save")}</button><button id="cfg-apply" class="primary" data-tip="${$t("Vigie starts again on the saved settings, in a few seconds. Home Assistant goes on")}">${CFG.running ? $t("Save and apply") : $t("Save and start")}</button><button id="cfg-undo" disabled>${$t("Undo")}</button>
      ${cfgMode === "yaml" ? `<button id="cfg-check">${$t("Check")}</button>` : ""}
      <span id="cfg-count" class="small muted"></span>${cfgStatus()}
      <div id="cfg-note" class="small">${note}</div></div>${history}
    <div class="cfg-body">${body}</div>`;
  cfgDirty(false);
  if (cfgMode === "form") {
    $("cfg-q").oninput = (ev) => { cfgQuery = ev.target.value; cfgSearch(); };
    cfgOnlyChanged = false;
    cfgMarks();
  }
  if (cfgMode === "yaml") {
    const ta = $("cfg-yaml");
    yamlPaint(ta);
    ta.oninput = () => cfgDirty(ta.value !== CFG.yaml);
  }
}

// The search box and the "changed" button: show the settings whose key (with its path), name or hint holds every word
// typed ("required" also matches the settings that must be set), and/or only those changed and not saved yet,
// opening the cards that have one (a card it opened closes
// again when the filter is off). A card holding an unsaved change carries a dot. Zones' fields (drawn when a zone
// is opened) and the keys of a section that is off are not searched: only their section's name and hint.
let cfgQuery = "", cfgOnlyChanged = false;
// What a search looks in: the setting's path, name, hint and choices, shown or in English, and those of what is inside it (a zone's).
const cfgWords = (n) => cfgWordsOf.get(n) || cfgWordsOf.set(n, [n.path, n.name, n.hint, n.name && $t(n.name), cfgHint(n),
  ...Object.keys(n.info?.labels || {}).map((c) => cfgWord(n, c)),
  ...[...(n.children || []), ...(n.item ? [n.item] : [])].map(cfgWords)].filter(Boolean).join(" ").toLowerCase()).get(n);
const cfgWordsOf = new WeakMap();
function cfgSearch() {
  const words = cfgQuery.toLowerCase().split(/\s+/).filter(Boolean), body = document.querySelector("#cfg-editor .cfg-body");
  if (!body) return;
  const filtering = words.length > 0 || cfgOnlyChanged;
  body.classList.toggle("cf-filtering", filtering);  // nothing folded
  const has = (text) => words.every((w) => text.toLowerCase().includes(w));
  body.querySelectorAll(".cf-row").forEach((r) => {
    const n = cfgNode(r.dataset.path);
    r.classList.toggle("cf-nomatch", (words.length > 0 && !has(`${cfgWords(n)}${n.required ? ` required ${$t("required")}` : ""}`))
      || (cfgOnlyChanged && !r.classList.contains("changed") && !r.querySelector(".cf-yaml.changed")));
  });
  body.querySelectorAll(".cf-entry").forEach((e) => e.classList.toggle("cf-nomatch", cfgOnlyChanged && !e.classList.contains("has-changes")));
  let shown = 0;
  body.querySelectorAll(".cf-sub").forEach((f) => f.classList.toggle("cf-nomatch", filtering
    && !f.querySelector(".cf-row:not(.cf-nomatch)") && !(cfgOnlyChanged && f.querySelector(".cf-yaml.changed")) && (cfgOnlyChanged || !has(f.querySelector("legend").textContent + (f.querySelector(":scope > .cf-help")?.textContent || "")))));
  body.querySelectorAll("details.cfg-sec").forEach((d) => {
    const hit = !filtering || !!d.querySelector(".cf-row:not(.cf-nomatch)") || (cfgOnlyChanged && !!d.querySelector(".cf-yaml.changed"))
      || (!cfgOnlyChanged && has(`${d.dataset.sec} ${d.querySelector("summary > .cf-name")?.textContent || ""} ${d.querySelector(".cf-sum")?.textContent || ""}`));
    d.classList.toggle("cf-nomatch", !hit);
    if (hit && filtering && !d.open) { d.open = true; d.dataset.byQuery = "1"; }
    if (!filtering && d.dataset.byQuery) { d.open = false; delete d.dataset.byQuery; }
    if (hit) shown++;
  });
  body.querySelectorAll(".cfg-group").forEach((g) => g.classList.toggle("cf-nomatch", !g.querySelector("details.cfg-sec:not(.cf-nomatch)")));
  $("cfg-count").textContent = filtering && !shown ? $t("No setting matches") : "";
}
// The unsaved changes made visible: a dot on each card holding one, the count on the button that filters them.
function cfgMarks() {
  const body = document.querySelector("#cfg-editor .cfg-body"), btn = $("cfg-chg");
  if (!body || !btn) return;
  body.querySelectorAll("details.cfg-sec").forEach((d) => d.classList.toggle("has-changes", !!d.querySelector(".cf-row.changed, .cf-yaml.changed")));
  body.querySelectorAll(".cf-entry").forEach((e) => e.classList.toggle("has-changes", e.classList.contains("changed") || !!e.querySelector(".changed")));
  const n = body.querySelectorAll(".cf-row.changed").length + cfgYamlChanged(body).filter((b) => !b.closest(".cf-row.changed")).length;
  if (!n) cfgOnlyChanged = false;
  btn.hidden = !n;
  btn.textContent = $t`Changed (${n})`;
  btn.setAttribute("aria-pressed", cfgOnlyChanged);
  cfgSearch();
}

function cfgDirty(on) {
  if ($("cfg-save")) {
    $("cfg-save").disabled = $("cfg-undo").disabled = !on;
    $("cfg-apply").disabled = !(on || CFG.status.pending?.length || (!CFG.running && CFG.status.revision));  // what was saved before is applied too
  }
  cfgMarks();
}

async function loadConfig(note) {
  try {
    CFG = await ws({ type: "vigie_alarm/config" });
    cfgEdits = {};
    renderConfig(note);
    if (!CFG.running && VIEW === "tools") showTab("settings");
  } catch (e) { $("cfg-editor").innerHTML = `<span class="err">${esc(errText(e))}</span>`; }
}

function cfgResult(r) {
  return r.changed?.length ? `${r.changed.map((p) => esc(cfgPathName(p))).join(", ")}.` : $t("No change.");
}

// "Save and apply" here, "Apply now" on the Overview tab: Vigie alone starts again on the saved settings (config_panel.py config_apply).
const CFG_WAIT = {  // why not now (config_panel.py REFUSALS)
  starting: () => $t("Home Assistant is still starting: try again in a minute"),
  test_alarm: () => $t("a test alarm is running: stop it first"),
  alarm: () => $t("a countdown or an alarm is going on: once it is over"),
  hazard: () => $t("a fire or a leak is going on: once it is over"),
  detection: () => $t("someone was just detected: once Vigie has checked"),
  finishing: () => $t("Vigie is still finishing something: try again in a few seconds"),
};
const CFG_ASK = {  // refused, unless you say so: what to send again then
  armed: () => [$t("The alarm is armed. Apply now? It stops for a few seconds, then comes back as it was, a visit too. What happens meanwhile isn't seen."), { armed: true }],
  uploading: () => [$t("An incident's files are still being sent to Drive. Those left won't be sent (they stay on Home Assistant's disk). Apply now?"), { force: true }],
};
async function cfgApply(agreed = {}) {
  if (applying) return;
  if ($("cfg-save") && !$("cfg-save").disabled) { toast($t("Save or undo your changes first: only what is saved is applied")); return; }
  const what = CFG?.running === false ? $t("Starting Vigie") : $t("Applying the settings");
  let ask = null;
  applying = true;
  $("cfg-editor").inert = true;  // redrawn from the answer
  toast(what + "…");
  try {
    CFG = await ws({ type: "vigie_alarm/config_apply", ...agreed });
    cfgEdits = {};
    renderConfig($t("Vigie runs the saved settings."));
    toast(what + " ✓");
  } catch (e) {
    $("toast").hidden = true;
    ask = CFG_ASK[errCode(e)]?.();
    if (!ask) failed(`${what}: ${CFG_WAIT[errCode(e)]?.() || errText(e)}`);
  } finally { applying = false; $("cfg-editor").inert = false; }
  if (ask) {
    if (await sure(ask[0], $t("Apply now"), { danger: true })) await cfgApply({ ...agreed, ...ask[1] });
    return;
  }
  load();
  loadSetup();
}

// An error's path ("zones.living.contacts[1].entity: …"): the deepest part it names below `root`, marked.
function cfgMark(root, rel) {
  if (root.classList.contains("cf-kinds")) return mgMark(root, rel);  // its kind's row (messages.js)
  const part = cfgPartAt(root, rel);
  const at = part?.closest(".cf-item") || part;
  cfgUnfold(part);
  if (at && at !== root) { at.classList.add("bad"); return at; }
  return null;
}
const cfgErrPath = (msg) => (String(msg).match(/^([\w.[\]]+):/) || [])[1] || "";

function cfgShowError(e, said = "") {
  const msg = errText(e), path = cfgErrPath(msg);  // its path, the YAML's words: in the form, its name
  const why = cfgMode === "form" && path ? cfgPathName(path) + msg.slice(path.length) : msg;
  $("cfg-note").innerHTML = `<span class="err">${said || $t`Not saved: ${esc(why)}`}</span>`;
  const parts = path.split("."), written = +(msg.match(/\bline (\d+)/) || [])[1] || 0;
  if (cfgMode === "yaml") { yamlMark($("cfg-yaml"), written || yamlLine($("cfg-yaml").value, path)); return; }
  const inYaml = cfgYamlChanged($("cfg-editor")).filter((b) => path === b.dataset.part || path.startsWith(b.dataset.part + ".") || path.startsWith(b.dataset.part + "["))
    .sort((a, b) => b.dataset.part.length - a.dataset.part.length)[0];
  if (inYaml) {
    const ta = inYaml.querySelector(".ye-ta"), above = inYaml.dataset.part.split(".").length - 1;
    for (let d = inYaml.closest("details"); d; d = d.parentElement.closest("details")) d.open = true;
    inYaml.classList.add("bad");
    inYaml.scrollIntoView({ block: "center" });
    yamlMark(ta, written || yamlLine(ta.value, parts.slice(above).join(".")));
    return;
  }  // "alarm.entry: must be…" -> its field
  let row = null;
  for (let i = parts.length; i > 0 && !row; i--) {
    row = document.querySelector(`.cf-row[data-path="${CSS.escape(parts.slice(0, i).join(".").replace(/\[\d+\]$/, ""))}"]`);
  }
  if (!row) return;
  cfgReveal(row);
  row.classList.add("bad");
  const root = row.querySelector(":scope > .cf-input > .cf-part");
  const rest = path.slice(row.dataset.path.length).replace(/^\./, "");
  const at = root && rest ? cfgMark(root, rest) : null;
  (at || row).scrollIntoView({ block: "center" });
}

async function cfgSave(extra) {
  const msg = { type: "vigie_alarm/config_save", revision: CFG.status.revision, ...extra };
  if (!extra) {
    if (cfgMode === "yaml") msg.yaml = $("cfg-yaml").value;
    else { msg.changes = cfgEdits; msg.parts = cfgParts(); }
  }
  if ($("cfg-save")) $("cfg-save").disabled = $("cfg-apply").disabled = true;
  $("cfg-editor").inert = true;  // the form is redrawn from the answer: what is typed meanwhile would be lost
  try {
    const r = await ws(msg);
    CFG = r;
    cfgEdits = {};
    renderConfig($t`Saved: ${cfgResult(r)}`);
    toast($t("Configuration saved ✓"));
    return true;
  } catch (e) {
    cfgDirty(true);
    cfgShowError(e);
    return false;
  } finally { $("cfg-editor").inert = false; }
}

document.addEventListener("input", (ev) => {
  const row = ev.target.closest?.("#cfg-editor .cf-row");
  if (!row || ev.target.matches(".ye-ta")) return;  // a zone edited as YAML: its box's own
  const n = cfgNodes(CFG.schema)[row.dataset.path];
  const root = row.querySelector(":scope > .cf-input > .cf-part");  // a list or zones: the whole tree
  cfgEdits[n.path] = root && ["cf-list", "cf-keyed", "cf-dict", "cf-kinds"].some((c) => root.classList.contains(c)) ? cfgRead(root) : cfgEditor(n).read(ev.target);
  row.classList.add("changed");
  if (root) {  // a tree (zones, a list): the field typed in is marked, not the whole row (buttons mark theirs)
    row.classList.add("tree");
    const spot = ev.target.matches(".cf-list, .cf-keyed, .cf-dict, .cf-kinds") ? null : ev.target.closest(".cf-ifield, .cf-sub");
    if (spot && row.contains(spot)) spot.classList.add("changed");
  }
  row.classList.remove("bad");
  row.querySelectorAll(".bad").forEach((i) => i.classList.remove("bad"));
  cfgDirty(true);
});
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest?.("#cfg-editor button");
  if (!t) return;
  if (t.dataset.cfgMode) {
    if (t.dataset.cfgMode === cfgMode) return;
    if (!$("cfg-save").disabled && !await sure($t("Drop the changes not saved?"), $t("Drop"), { danger: true })) return;
    cfgMode = t.dataset.cfgMode;
    cfgEdits = {};
    renderConfig();
  } else if (t.dataset.asYaml) {
    ev.preventDefault();
    cfgYamlToggle(cfgHost(t), t);
  } else if (t.dataset.unset) {
    ev.preventDefault();
    const row = t.closest(".cf-row"), n = cfgNodes(CFG.schema)[t.dataset.unset];
    cfgEdits[n.path] = null;
    row.classList.add("changed");
    row.querySelector(".cf-input").innerHTML = cfgEditor(n).html(n, null, cfgId(n.path));  // as when unset
    const tree = row.querySelector(":scope > .cf-input > .cf-part");
    if (tree) { row.classList.add("tree"); tree.classList.add("changed"); }
    cfgDirty(true);
  } else if (t.dataset.section) {  // a section off: saved at once; on: saved with its fields (Vigie refuses it without those it needs)
    ev.preventDefault();
    const path = t.dataset.section, to = t.dataset.to;
    if (to !== "on" && CFG.status.warnings?.length) {  // saved with the other changes: one more thing to fix would refuse it alone
      cfgEdits[path] = to === "off" ? false : null;
      cfgHost(t)?.querySelectorAll(".as-yaml").forEach(cfgYamlClose);
      if (cfgHost(t)?.classList.contains("as-yaml")) cfgYamlClose(cfgHost(t));  // off: not what its text says
      t.disabled = true;
      t.textContent = $t("Off once saved");
      cfgDirty(true);
      return;
    }
    if (!$("cfg-save").disabled) { toast($t("Save or undo your changes first: turning a section on or off redraws the form")); return; }
    if ((to === "remove" || to === "off") && !await sure($t`Turn ${cfgPathName(path)} off? Its settings are removed (the history keeps them).`, $t("Turn off"), { danger: true })) return;
    if (to === "on") {
      cfgEdits = { [path]: {} };  // first: its fields are set in it
      renderConfig($t`${esc(cfgPathName(path))} is on once saved: fill its required settings, then Save.`);
      const sec = document.querySelector(`#cfg-editor [data-section="${CSS.escape(path)}"]`).closest("details");
      sec.open = true;
      cfgDirty(true);
      sec.scrollIntoView({ block: "start" });
      return;
    }
    cfgSave({ changes: { [path]: to === "off" ? false : null } });
  } else if (t.dataset.restore) {
    if (await sure($t`Go back to revision ${t.dataset.restore}? It is checked and saved as a new revision.`, $t("Go back"))) cfgSave({ restore: +t.dataset.restore });
  } else if (t.id === "cfg-chg") {
    cfgOnlyChanged = !cfgOnlyChanged;
    cfgMarks();
  } else if (t.id === "cfg-save") {
    cfgSave();
  } else if (t.id === "cfg-renew") {  // nothing else to change: Vigie writes what it converted
    if (!$("cfg-save").disabled) { toast($t("Save or undo your changes first: a save writes the new forms too")); return; }
    cfgSave({ changes: {} });
  } else if (t.id === "cfg-undo") {
    loadConfig($t("Changes dropped."));
  } else if (t.id === "cfg-check") {
    try {
      const r = await ws({ type: "vigie_alarm/config_check", yaml: $("cfg-yaml").value });
      $("cfg-note").innerHTML = `<span class="ok">${$t("Vigie accepts it.")}</span> ${$t`If saved: ${esc(cfgResult(r))}`}`;
    } catch (e) { cfgShowError(e, $t`Refused: ${esc(errText(e))}`); }
  } else if (t.id === "cfg-apply") {
    if ($("cfg-save").disabled || await cfgSave()) await cfgApply();
  }
});
// The tree's buttons (Settings): items added, moved, removed; zones added and
// removed; items added from the zone's area. Each change is an input event, recorded like typing.
const cfgCtxOf = (el) => {  // the zone around a part: its key and its area (as chosen now)
  const entry = el.closest("[data-entry]");
  if (!entry) return {};
  const pick = entry.querySelector(':scope > .cf-part > .cf-rec > .cf-part[data-key="area"] > select, :scope > .cf-part > .cf-rec > .cf-part[data-key="area"] > input');
  return cfgZoneCtx(entry.dataset.entry, { area: pick?.value || null });
};
const CFG_KEY = /^(?=.*[a-z_])[a-z0-9_]+$/;  // a zone's key: it names entities and folders (not digits only)
function cfgAddFromArea(list) {
  const n = cfgNode(list.dataset.path), ctx = cfgCtxOf(list), field = cfgListEntity(n.item), states = cfgStates();
  const zone = list.closest("[data-entry]");
  const used = new Set(cfgKids(zone, ".cf-ifield > input[type=text]").map((s) => s.dataset.value ?? s.value).filter(Boolean));
  const domains = [].concat(field.info?.domain || []);
  const add = Object.keys(states).filter((e) => domains.some((d) => e.startsWith(d + ".")) && cfgReg?.area[e] === ctx.area
    && cfgFits(field, e) && !used.has(e)).sort();
  const btn = list.querySelector(":scope > .cf-ladd");
  for (const e of add) {
    const name = states[e]?.attributes?.friendly_name || e;
    const x = n.item.kind === "entity" ? e : { [field.key]: e, ...((n.item.children || []).some((c) => c.key === "name") ? { name } : {}) };
    btn.insertAdjacentHTML("beforebegin", cfgItem(n.item, x, ctx));
    btn.previousElementSibling.classList.add("changed");
  }
  toast(add.length ? $t`${add.length} added from ${cfgAreaName(ctx.area)}` : $t`Nothing more in ${cfgAreaName(ctx.area)} fits this list`);
  if (add.length) cfgChanged(list);
}
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest?.(".cf-part button");
  if (!t) return;
  const d = t.dataset;
  if (!(d.listAdd || d.listDel || d.listMove || d.listArea || d.keyedAdd || d.keyedDel || d.dictAdd)) return;
  ev.preventDefault();
  if (d.listAdd) {
    const list = t.closest(".cf-list");
    t.parentElement.insertAdjacentHTML("beforebegin", cfgItem(cfgNode(list.dataset.path).item, null, cfgCtxOf(list)));
    t.parentElement.previousElementSibling.classList.add("changed");
    cfgChanged(list);
    t.parentElement.previousElementSibling.querySelector("input, select, textarea")?.focus();
  } else if (d.dictAdd) {
    const dict = t.closest(".cf-dict");
    t.parentElement.insertAdjacentHTML("beforebegin", cfgKv(cfgNode(dict.dataset.path), "", null, cfgCtxOf(dict)));
    t.parentElement.previousElementSibling.classList.add("changed");
    cfgChanged(dict);
    t.parentElement.previousElementSibling.querySelector(".cf-key")?.focus();
  } else if (d.listArea) {
    cfgAddFromArea(t.closest(".cf-list"));
  } else if (d.listDel || d.listMove) {
    const item = t.closest(".cf-item"), list = item.parentElement;
    if (d.listDel) { item.remove(); list.classList.add("changed"); }  // gone: its list is marked
    else {
      const up = d.listMove === "-1", sib = up ? item.previousElementSibling : item.nextElementSibling;
      if (!sib?.classList.contains("cf-item")) return;
      if (up) sib.before(item); else sib.after(item);
    }
    cfgChanged(list);
  } else if (d.keyedAdd) {
    const keyed = t.closest(".cf-keyed"), input = t.previousElementSibling, k = input.value.trim();
    if (!CFG_KEY.test(k)) { toast($t("A key: lowercase letters, digits and _ (not digits only)")); input.focus(); return; }
    if (keyed.querySelector(`:scope > .cf-entry[data-entry="${CSS.escape(k)}"]`)) { toast($t`${k} already exists`); return; }
    t.parentElement.insertAdjacentHTML("beforebegin", cfgEntry(cfgNode(keyed.dataset.path), k, {}, true));
    input.value = "";
    t.parentElement.previousElementSibling.classList.add("changed");
    cfgChanged(keyed);
  } else if (d.keyedDel) {
    const entry = t.closest(".cf-entry"), keyed = entry.parentElement;
    if (!await sure($t`Remove ${entry.dataset.entry}? (The history keeps it once saved.)`, $t("Remove"), { danger: true })) return;
    entry.remove();
    keyed.classList.add("changed");  // gone: the collection is marked
    cfgChanged(keyed);
  }
});
document.addEventListener("change", (ev) => {
  const t = ev.target;
  if (t.matches?.(".cf-on")) {  // an optional section turned on or off: its fields shown or hidden
    const sub = t.closest(".cf-sub");
    sub.classList.toggle("off", !t.checked);
    sub.querySelector(":scope > .cf-rec").hidden = !t.checked;
  } else if (t.matches?.("select.cf-key")) {  // a message picked: its default shown in its box
    const row = t.closest(".cf-kv"), n = cfgNode(row.parentElement.dataset.path), box = row.querySelector(":scope > .cf-part textarea, :scope > .cf-part input");
    if (box) box.placeholder = cfgDictDefault(n, t.value) || box.placeholder;
  }
});
// Settings opened at a path: "arming" (its section), "alarm.entry" (a setting), "zones.living" (a zone, open),
// "zones.+" (the zones' new key). From the Overview tab's ⚙ buttons.
async function cfgGoto(path) {
  if (!CFG) return;
  if (cfgMode !== "form") {
    if ($("cfg-save") && !$("cfg-save").disabled && !await sure($t("Drop the YAML changes not saved?"), $t("Drop"), { danger: true })) return;
    cfgMode = "form";
    cfgEdits = {};
    renderConfig();
  }
  showTab("settings");
  const [top, ...rest] = path.split("."), sub = rest.join(".");
  const sec = document.querySelector(`#cfg-editor details[data-sec="${CSS.escape(top)}"]`);
  if (!sec) return;
  sec.open = true;
  let target = sec;
  if (top === "zones" && sub) {
    const root = sec.querySelector('.cf-row[data-path="zones"] .cf-input > .cf-keyed');
    const entry = sub !== "+" && root?.querySelector(`:scope > .cf-entry[data-entry="${CSS.escape(sub)}"]`);
    if (entry) { cfgFill(entry); entry.open = true; target = entry; }
    else if (root) target = root.querySelector(":scope > .cf-ladd");
  } else if (sub) target = sec.querySelector(`.cf-row[data-path="${CSS.escape(path)}"]`) || sec;
  target = cfgReveal(target) || target;
  requestAnimationFrame(() => {
    target.scrollIntoView({ block: "start" });
    target.classList.add("cf-flash");
    setTimeout(() => target.classList.remove("cf-flash"), 1600);
    if (path === "zones.+") target.querySelector("input")?.focus();
  });
}
if (VIEW === "tools") cfgLoadRegistries().finally(loadConfig);

