// ---- The messages and notifications editor (Settings › messages, notifications): every kind of Vigie's catalogue
// (core/messages.py, sent by vigie_alarm/config in the node's info.keys: groups, kinds, and the spoken defaults) as one
// table, by group: on or off, what is said (Vigie's default in grey, yours in the text colour,
// marked), where or to whom, the level, the times. A row opens in place to edit it.
//
// Its value is the dictionary editor's (core/document.py form_value / from_form): {kind: {enabled, text, speakers,
// volume, before} or {enabled, title, message, targets, level, before}}, a `before` item {before, text?} (bare in
// the YAML: marked ~short). Only what differs from the default is kept: a key set back to its default is removed,
// a kind left with nothing is removed (so is the whole section, all defaults). It sits on the root part
// (.cf-kinds, data-v) that cfgRead returns; each change is an input event on it, recorded as typing is.
const MG_UI = {};  // path -> {filter, open}: what is shown, kept across redraws
const mgInfo = (n) => n.info.keys;
const mgSpoken = (n) => n.path === "messages";
const mgLang = () => CFG.values.language || "en";
const mgVal = (root) => JSON.parse(root.dataset.v || "{}");
const mgSaved = (path) => { const v = CFG.values[path]; return v && typeof v === "object" ? v : {}; };
const mgSame = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const mgTime = (x) => cfgSecs(x) ?? 0;  // a `before`, as written ("1 min"): in seconds
const mgTimes = (list) => list.map((x) => typeof x === "number" ? `${x} s` : x).join(", ");
const mgBefore = (o) => (o.before || []).map((b) => (typeof b === "object" ? b : { before: b }));  // form items
const mgOn = (k, o) => o.enabled ?? k.enabled;

// Where a spoken kind is said, and to whom a notification goes: the zones with speakers (and the garden warning's),
// the notify targets, named as the panel names them.
function mgZones() {
  const zs = CFG.values.zones && typeof CFG.values.zones === "object" ? CFG.values.zones : {};
  // with a garden watch, "garden" in a `speakers` list is the garden warning's speakers (Config.speaker_key), not a zone so named
  const watch = CFG.present.includes("garden");
  const out = Object.entries(zs).filter(([k]) => k !== "garden" || !watch)
    .map(([k, z]) => [k, z?.name || cfgAreaName(z?.area || k), (z?.speakers || []).length > 0]);
  if (watch) out.push(["garden", $t("Garden warning"), true]);
  return out;
}
const mgZoneName = (z) => mgZones().find((x) => x[0] === z)?.[1] || z;
function mgDefaultTo(k) {
  const entry = CFG.values["entry.zone"] || CFG.auto?.["entry.zone"], night = CFG.values["night.zone"];
  const nz = night ? mgZoneName(night) : $t("no night zone");
  return { entry: entry ? mgZoneName(entry) : $t("the entry zone"), night: nz, all: $t("Every zone"), garden: $t("Garden warning"),
    entry_night: entry && entry === night ? mgZoneName(entry) : $t`${entry ? mgZoneName(entry) : $t("Entry")}, ${nz} at night`,
    all_night: $t`Every zone, ${nz} at night`,
    picked: $t("Picked in Tests") }[k.to] || k.to;
}
const mgTargets = () => (Array.isArray(CFG.values["notify.targets"]) ? CFG.values["notify.targets"] : []);
const mgTargetName = (t) => cfgStates()[t]?.attributes?.friendly_name
  || t.replace(/^notify\.(mobile_app_)?/, "").replace(/_/g, " ");

// ---- drawing
const mgTag = (text, cls = "", tip = "") => `<span class="mg-tag ${cls}"${tip ? ` data-tip="${esc(tip)}"` : ""}>${esc(text)}</span>`;
function mgRow(n, key, o, saved) {
  const k = mgInfo(n).kinds[key], on = mgOn(k, o), ui = MG_UI[n.path];
  const sw = `<input type="checkbox" class="switch" data-mg-on="1"${on ? " checked" : ""} aria-label="${esc(key)}">`;
  let txt, tags = [];
  if (mgSpoken(n)) {
    const def = mgInfo(n).defaults?.[mgLang()]?.[key] || "";
    txt = o.text ? `<span class="mg-own">${esc(o.text)}</span>` : `<span class="mg-def">${esc(def)}</span>`;
  } else {
    const own = [o.title, o.message].filter(Boolean).join(" · ");
    txt = own ? `<span class="mg-own">${esc(own)}</span>` : `<span class="mg-def">${esc(k.help)}</span>`;
    const lvl = o.level || k.level;
    tags.push(mgTag($t(lvl), o.level ? "own" : ["alarm", "important"].includes(lvl) ? lvl : "", o.level ? $t("Yours") : $t("Vigie's level")));
  }
  if (k.timed && (o.before || k.before.length)) {
    tags.push(mgTag($t`${mgTimes(o.before ? mgBefore(o).map((b) => b.before) : k.before)} before`, o.before ? "own" : ""));
  }
  if (mgSpoken(n)) {
    if (o.volume != null) tags.push(mgTag($t`volume ${o.volume}`, "own"));
    tags.push(...(o.speakers?.length ? o.speakers.map((z) => mgTag(mgZoneName(z), "own")) : [mgTag(mgDefaultTo(k), "", $t("Where it is said by default"))]));
  } else {
    tags.push(...(o.targets?.length ? o.targets.map((t) => mgTag(mgTargetName(t), "own")) : [mgTag($t("Everyone"), "", "notify.targets")]));
  }
  const open = ui.open === key, dirty = !mgSame(o, saved || {});
  return `<div class="mg-row${on ? "" : " off"}${open ? " open" : ""}${dirty ? " dirty" : ""}" data-mg="${esc(key)}">${sw}`
    + `<code>${esc(key)}</code><div class="mg-txt">${txt}</div><div class="mg-tags">${tags.join("")}</div>`
    + `<span class="mg-chev">${ic("chevron-right")}</span></div>`;
}
const mgPh = (k, field) => k.placeholders.length
  ? `${$t("Insert:")} ${k.placeholders.map((p) => `<button class="mg-ph" data-mg-ins="${field}" data-p="{${p}}">{${p}}</button>`).join("")}`
  : $t("No placeholders.");
const mgChip = (attr, val, on, label, extra = "") => `<button class="mg-chip${extra}" data-${attr}="${esc(val)}" aria-pressed="${on}">${esc(label)}</button>`;
function mgEdit(n, key, o) {
  const k = mgInfo(n).kinds[key], spoken = mgSpoken(n), f = [];
  f.push(`<div class="mg-help">${esc(k.help)}${!k.enabled ? ` ${$t("Off by default.")}` : ""}</div>`);
  if (spoken) {
    const def = mgInfo(n).defaults?.[mgLang()]?.[key] || "";
    f.push(`<label class="mg-f"><span>${$t("Text")}</span><div><textarea data-mg-f="text" rows="2" placeholder="${esc(def)}">${esc(o.text || "")}</textarea>`
      + `<div class="mg-under"><span>${o.text ? $t("Yours.") : `${$t("Empty: the default, in grey.")} <a href="#" data-mg-copy="1">${$t("Start from it")}</a>.`}</span>`
      + ` ${mgPh(k, "text")}</div></div></label>`);
    const spk = o.speakers?.length ? o.speakers : null;
    f.push(`<div class="mg-f"><span>${$t("Speakers")}</span><div><div class="mg-chips">`
      + mgChip("mg-spk", "", !spk, $t`Default: ${mgDefaultTo(k)}`, " dflt")
      + mgZones().map(([z, name, has]) => `<button class="mg-chip" data-mg-spk="${esc(z)}" aria-pressed="${!!spk?.includes(z)}"`
        + `${has ? "" : ` disabled data-tip="${$t("No speakers in this zone")}"`}>${esc(name)}</button>`).join("")
      + `</div><div class="mg-under">${$t("Pick zones to say it there instead.")}</div></div></div>`);
    f.push(`<label class="mg-f"><span>${$t("Volume")}</span><div><input type="number" data-mg-f="volume" step="0.05" min="0" max="1" value="${o.volume ?? ""}"`
      + ` placeholder="${$t("each speaker's")}"> <span class="mg-help">${$t("0 to 1; empty: each speaker's own volume")}</span></div></label>`);
  } else {
    f.push(`<label class="mg-f"><span>${$t("Title")}</span><div><input type="text" data-mg-f="title" value="${esc(o.title || "")}" placeholder="${$t("Vigie's title")}" spellcheck="false"></div></label>`);
    f.push(`<label class="mg-f"><span>${$t("Message")}</span><div><textarea data-mg-f="message" rows="2" placeholder="${$t("Vigie's text")}">${esc(o.message || "")}</textarea>`
      + `<div class="mg-under">${$t("Empty: Vigie's wording.")} ${mgPh(k, "message")}</div></div></label>`);
    f.push(`<div class="mg-f"><span>${$t("Level")}</span><div class="mg-chips">${["alarm", "important", "info", "low"].map((l) =>
      mgChip("mg-lvl", l === k.level ? "" : l, (o.level || k.level) === l, l === k.level ? $t`${$t(l)} (default)` : $t(l), l === k.level ? " dflt" : "")).join("")}</div></div>`);
    const tg = o.targets?.length ? o.targets : null, all = [...new Set([...mgTargets(), ...(tg || [])])];
    f.push(`<div class="mg-f"><span>${$t("To")}</span><div><div class="mg-chips">${mgChip("mg-tgt", "", !tg, $t("Default: everyone"), " dflt")}`
      + all.map((t) => mgChip("mg-tgt", t, !!tg?.includes(t), mgTargetName(t))).join("")
      + `</div><div class="mg-under">${$t("Pick some to send it only to them (notify.targets: everyone).")}</div></div></div>`);
  }
  if (k.timed) {
    const b = o.before ? mgBefore(o) : k.before.map((s) => ({ before: s })), last = b.length === 1;
    f.push(`<div class="mg-f"><span>${$t("Before the end")}</span><div><div class="mg-chips">`
      + b.map((x) => `<span class="mg-sec"${x.text ? ` data-tip="${esc($t`Its own text: ${x.text}`)}"` : ""}>${esc(mgTimes([x.before]))}${x.text ? " ✎" : ""}`
        + `<button data-mg-bdel="${esc(x.before)}" ${last ? `disabled data-tip="${$t("The last one: turn the message off instead")}"` : `data-tip="${$t("Remove")}"`} aria-label="${$t("Remove")}">${ic("close")}</button></span>`).join("")
      + `<input type="text" placeholder="${$t("90 s, 5 min…")}" data-mg-badd="1" spellcheck="false"><button class="mg-chip" data-mg-baddgo="1">${ic("plus")} ${$t("Add")}</button></div>`
      + `<div class="mg-under"><span>${o.before ? `${$t`Yours. Default: ${k.before.length ? mgTimes(k.before) : $t("none")}.`} <a href="#" data-mg-breset="1">${$t("Back to the default")}</a>.` : $t("The default.")}`
      + ` ${spoken ? $t("Each one says the text with the time left.") : $t("Each one sends the text with the time left.")}</span></div></div></div>`);
  }
  const yaml = Object.keys(o).length ? `${n.path}.${key}: ${JSON.stringify(mgClean(o)).replace(/"(\w+)":/g, "$1: ")}` : $t("nothing: every setting is the default");
  const hear = spoken && (S?.tests?.messages || {})[key] !== undefined;
  f.push(`<div class="mg-foot"><span>${$t("Saved as")} <code>${esc(yaml)}</code></span><span style="flex:1"></span>`
    + (Object.keys(o).length ? `<button data-mg-reset="1">${ic("restart")} ${$t("All back to default")}</button>` : "")
    + (hear ? `<button data-mg-hear="1" data-tip="${$t("Says the saved text on its first speaker")}">${ic("volume-high")} ${$t("Hear it")}</button>` : "") + `</div>`);
  return `<div class="mg-edit" data-mg="${esc(key)}">${f.join("")}</div>`;
}
// What the YAML gets for a kind (the ~short marks dropped: shown as written).
const mgClean = (o) => JSON.parse(JSON.stringify(o, (k, x) => (k === CFG_SHORT ? undefined : x)));
function mgBody(n, v) {
  const info = mgInfo(n), ui = MG_UI[n.path] ||= { filter: "all", open: null }, saved = mgSaved(n.path);
  const keys = Object.keys(info.kinds), on = keys.filter((k) => mgOn(info.kinds[k], v[k] || {})).length;
  const mine = keys.filter((k) => v[k] && Object.keys(mgClean(v[k])).length).length;
  const keep = (k) => ui.filter === "all" || (ui.filter === "on") === mgOn(info.kinds[k], v[k] || {}) && ui.filter !== "mine"
    || (ui.filter === "mine" && v[k]);
  const bar = `<div class="mg-bar"><span class="seg">${[["all", $t`All ${keys.length}`], ["on", $t`On ${on}`], ["off", $t`Off ${keys.length - on}`], ["mine", $t`Yours ${mine}`]]
    .map(([f, l]) => `<button data-mg-filter="${f}" aria-pressed="${ui.filter === f}">${l}</button>`).join("")}</span>`
    + `<span class="muted small"><span class="mg-def">${$t("Grey: Vigie's default")}</span> · <span class="mg-own">${$t("yours")}</span></span></div>`;
  const rows = info.groups.map(([title, ks]) => {
    const shown = ks.filter(keep);
    return shown.length ? `<div class="mg-grp">${esc($t(title))}</div>` + shown.map((k) => mgRow(n, k, v[k] || {}, saved[k])
      + (ui.open === k ? mgEdit(n, k, v[k] || {}) : "")).join("") : "";
  }).join("");
  return bar + (rows || `<div class="muted small mg-none">${$t("None.")}</div>`);
}
const mgEditor = {
  html: (n, v, id) => typeof v === "string" ? cfgArea("mono").html(n, v, id)
    : `<div class="cf-part cf-kinds" id="${id}" data-key="" data-path="${esc(n.path)}" data-v="${esc(JSON.stringify(v || {}))}">${mgBody(n, v || {})}</div>`,
  read: (el) => cfgArea("mono").read(el),
};
CFG_EDITORS.messages = mgEditor;
CFG_EDITORS.notifications = mgEditor;

// ---- editing
const mgRoot = (el) => el.closest?.(".cf-kinds");
function mgSet(root, key, field, value) {  // one setting of a kind; its default (null) removes it
  const n = cfgNode(root.dataset.path), k = mgInfo(n).kinds[key], v = mgVal(root), o = { ...(v[key] || {}) };
  const dflt = value === null || value === "" || (Array.isArray(value) && !value.length)
    || (field === "enabled" && value === k.enabled) || (field === "level" && value === k.level);
  if (dflt) delete o[field]; else o[field] = value;
  if (field === "text" && !dflt) delete o[CFG_SHORT];
  if (Object.keys(mgClean(o)).length) v[key] = o; else delete v[key];
  root.dataset.v = JSON.stringify(v);
}
function mgDraw(root) {
  const n = cfgNode(root.dataset.path), y = scrollY;
  root.innerHTML = mgBody(n, mgVal(root));
  scrollTo(scrollX, y);
}
function mgRedrawRow(root, key) {  // while typing: the row's summary only, the box keeps the focus
  const n = cfgNode(root.dataset.path), row = root.querySelector(`.mg-row[data-mg="${CSS.escape(key)}"]`);
  if (row) row.outerHTML = mgRow(n, key, mgVal(root)[key] || {}, mgSaved(n.path)[key]);
}
// An error's path below the section ("visit_ending.text"): its row, opened and marked (config.js cfgMark).
function mgMark(root, rel) {
  const key = rel.split(/[.[]/)[0], n = cfgNode(root.dataset.path);
  if (!mgInfo(n).kinds[key]) return null;
  MG_UI[n.path].open = key;
  mgDraw(root);
  const row = root.querySelector(`.mg-row[data-mg="${CSS.escape(key)}"]`);
  row?.classList.add("bad");
  return row;
}
document.addEventListener("click", async (ev) => {
  const t = ev.target, root = mgRoot(t);
  if (!root) return;
  const n = cfgNode(root.dataset.path), ui = MG_UI[n.path];
  const btn = t.closest("button, a"), d = btn?.dataset || {};
  if (d.mgFilter) { ui.filter = d.mgFilter; mgDraw(root); return; }
  const row = t.closest(".mg-row");
  if (row && !t.closest("input")) { ui.open = ui.open === row.dataset.mg ? null : row.dataset.mg; mgDraw(root); return; }
  const box = t.closest(".mg-edit");
  if (!box || !btn) return;
  ev.preventDefault();
  const key = box.dataset.mg, k = mgInfo(n).kinds[key], o = mgVal(root)[key] || {};
  const toggle = (list, x) => (list.includes(x) ? list.filter((y) => y !== x) : [...list, x]);
  if (d.mgIns) {
    const ta = box.querySelector(`[data-mg-f="${d.mgIns}"]`), at = ta.selectionStart ?? ta.value.length;
    ta.setRangeText(d.p, at, ta.selectionEnd ?? at, "end");
    mgSet(root, key, d.mgIns, ta.value.trim());
    mgRedrawRow(root, key);
    ta.focus();
  } else if (d.mgCopy) {
    const ta = box.querySelector('[data-mg-f="text"]');
    ta.value = ta.placeholder;
    mgSet(root, key, "text", ta.value);
    mgDraw(root);
    root.querySelector('.mg-edit [data-mg-f="text"]')?.focus();
  } else if (d.mgSpk !== undefined) {
    mgSet(root, key, "speakers", d.mgSpk ? toggle(o.speakers || [], d.mgSpk) : null);
    mgDraw(root);
  } else if (d.mgTgt !== undefined) {
    mgSet(root, key, "targets", d.mgTgt ? toggle(o.targets || [], d.mgTgt) : null);
    mgDraw(root);
  } else if (d.mgLvl !== undefined) {
    mgSet(root, key, "level", d.mgLvl || null);
    mgDraw(root);
  } else if (d.mgBdel || d.mgBaddgo) {
    const cur = o.before ? mgBefore(o) : k.before.map((s) => ({ before: s }));
    let next;
    if (d.mgBdel) next = cur.filter((x) => String(x.before) !== d.mgBdel);
    else {
      const typed = box.querySelector("[data-mg-badd]").value.trim(), s = cfgSecs(typed);
      if (!(s >= 1 && s <= 86400 && Number.isInteger(s))) { toast($t("A time from 1 s to 24 h: 90 s, 5 min…")); return; }
      if (cur.some((x) => mgTime(x.before) === s)) { toast($t`${typed} is already there`); return; }
      next = [...cur, { before: /[a-z]$/.test(typed) ? typed.replace(/\s*([a-z]+)$/, " $1") : `${typed} s` }];
    }
    next.sort((a, b) => mgTime(b.before) - mgTime(a.before));
    const same = mgSame(next.map((x) => mgTime(x.before)), k.before.map(mgTime)) && !next.some((x) => x.text);
    mgSet(root, key, "before", same ? null : next.map((x) => (x.text ? x : { before: x.before, [CFG_SHORT]: true })));
    mgDraw(root);
  } else if (d.mgBreset) {
    mgSet(root, key, "before", null);
    mgDraw(root);
  } else if (d.mgReset) {
    const v = mgVal(root);
    delete v[key];
    root.dataset.v = JSON.stringify(v);
    mgDraw(root);
  } else if (d.mgHear) {
    const spk = (S?.tests?.speakers || []), targets = o.speakers?.length ? o.speakers : [];
    const to = targets.find((z) => spk.includes(z)) || [CFG.values["entry.zone"] || CFG.auto?.["entry.zone"], ...spk].find((z) => z && spk.includes(z));
    if (!to) { toast($t("No speaker to say it on")); return; }
    if (to === "garden" && !await sure($t("Play it on the garden camera? It is heard OUTDOORS (neighbours, street)."), $t("Play it"))) return;
    run($t`${key} on ${mgZoneName(to)}`, () => svc("test_message", { message: key, speaker: to, ...(o.volume != null ? { volume: o.volume } : {}) }));
    return;
  } else return;
  cfgChanged(root);
});
// Typing and the switches: run before config.js's own listener (capture), so it records the new value.
document.addEventListener("input", (ev) => {
  const t = ev.target, root = mgRoot(t);
  if (!root || t === root) return;
  if (!t.dataset.mgF || t.type === "number") { ev.stopPropagation(); return; }  // recorded at its change
  const key = t.closest(".mg-edit").dataset.mg;
  mgSet(root, key, t.dataset.mgF, t.value.trim());
  mgRedrawRow(root, key);
}, true);
document.addEventListener("change", (ev) => {
  const t = ev.target, root = mgRoot(t);
  if (!root) return;
  if (t.dataset.mgOn) {
    mgSet(root, t.closest(".mg-row").dataset.mg, "enabled", t.checked);
    mgDraw(root);
    cfgChanged(root);
  } else if (t.dataset.mgF === "volume") {
    const x = t.value === "" ? null : Math.min(1, Math.max(0, Math.round(+t.value * 100) / 100));
    mgSet(root, t.closest(".mg-edit").dataset.mg, "volume", x);
    mgDraw(root);
    cfgChanged(root);
  }
}, true);
document.addEventListener("keydown", (ev) => {  // Enter in the time's box adds it
  if (ev.key === "Enter" && ev.target.dataset?.mgBadd) { ev.preventDefault(); ev.target.nextElementSibling?.click(); }
});
