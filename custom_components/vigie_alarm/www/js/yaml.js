// ---- A YAML text box with its syntax coloured and its lines numbered (Settings: the whole configuration, or one
// part of it). A textarea with a transparent text over a <pre> holding the same text coloured: both take their size
// from the <pre> and their box scrolls, so they can't drift apart. Colours only: a bold would shift the letters.

// YAML text -> HTML, the same characters. Line by line, keeping what goes over lines: a | or > block (by its key's
// column), an open quote, an open {…} or […]. For colours, not a parser: Vigie checks the text.
function yamlHtml(text) {
  let block = -1, quote = "", depth = 0;  // block: the column its lines must go past; -1: none
  const span = (cls, s) => s ? `<span class="y-${cls}">${esc(s)}</span>` : "";
  const quoteEnd = (s, q, from) => {  // the index after the closing quote, -1 when it is on another line
    for (let i = from; i < s.length; i++) {
      if (q === '"' && s[i] === "\\") i++;
      else if (s[i] === q) { if (q === "'" && s[i + 1] === "'") i++; else return i + 1; }
    }
    return -1;
  };
  const scalar = (s) => /^(true|false|null|yes|no|on|off|~)$/i.test(s) ? span("const", s)
    : /^[-+]?(\d[\d_]*\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(s) ? span("num", s) : esc(s);
  return String(text).split("\n").map((line) => {
    const indent = line.search(/\S/);
    if (block >= 0) {
      if (indent < 0 || indent > block) return span("str", line);
      block = -1;
    }
    let out = "", i = 0, col = Math.max(indent, 0), start = true;
    if (quote) {
      const end = quoteEnd(line, quote, 0);
      if (end < 0) return span("str", line);
      out = span("str", line.slice(0, end));
      i = end;
      quote = "";
      start = false;
    }
    while (i < line.length) {
      const rest = line.slice(i), c = rest[0];
      let m = rest.match(/^\s+/);
      if (m) { out += m[0]; i += m[0].length; continue; }
      if (c === "#" && (i === 0 || /\s/.test(line[i - 1]))) { out += span("com", rest); break; }
      if (start && (m = rest.match(/^-(?=\s|$)/))) { out += span("punc", "-"); col = i; i++; continue; }
      if ((start || depth) && (m = rest.match(/^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#[\]{},!|>&*%@`](?:[^:#[\]{},]|:(?!\s|$)|(?<!\s)#)*?)(\s*):(?=\s|$)/))) {
        out += span("key", m[1]) + m[2] + span("punc", ":");
        if (!depth) col = i;
        i += m[0].length;
        start = false;
        if (!depth && (m = line.slice(i).match(/^(\s+)([|>][-+\d]*)(?=\s|$)/))) { out += m[1] + span("punc", m[2]); i += m[0].length; block = col; }
        continue;
      }
      if (start && !depth && (m = rest.match(/^[|>][-+\d]*(?=\s|$)/))) { out += span("punc", m[0]); i += m[0].length; block = col; start = false; continue; }
      start = false;
      if (c === '"' || c === "'") {
        const end = quoteEnd(rest, c, 1);
        out += span("str", end < 0 ? rest : rest.slice(0, end));
        if (end < 0) { quote = c; break; }
        i += end;
        continue;
      }
      if ((m = rest.match(/^(!\S*)(\s*)([\w-]*)/))) { out += span("tag", m[1]) + m[2] + span("tag", m[3]); i += m[0].length; continue; }
      if (/[[{]/.test(c)) { depth++; out += span("punc", c); i++; continue; }
      if (depth && /[\]},]/.test(c)) { if (c !== ",") depth--; out += span("punc", c); i++; continue; }
      m = rest.match(depth ? /^(?:[^\s,[\]{}]|\s+(?![\s#]|$))+/ : /^(?:\S|\s+(?![\s#]|$))+/);
      out += scalar(m[0]);
      i += m[0].length;
    }
    return out;
  }).join("\n");
}

const yamlBox = (id, text, label) => `<div class="ye"><div class="ye-nums" aria-hidden="true"></div><div class="ye-code">`
  + `<pre aria-hidden="true"></pre><textarea class="ye-ta"${id ? ` id="${id}"` : ""} aria-label="${esc(label)}" spellcheck="false"`
  + ` autocapitalize="off" autocomplete="off" wrap="off">${esc("\n" + text)}</textarea></div></div>`;  // HTML drops a textarea's first line break
function yamlPaint(ta) {
  const pre = ta.previousElementSibling, nums = ta.closest(".ye").querySelector(".ye-nums"), n = ta.value.split("\n").length;
  pre.innerHTML = yamlHtml(ta.value) + "\n";
  if (nums.childElementCount !== n) nums.innerHTML = Array.from({ length: n }, (_, i) => `<div>${i + 1}</div>`).join("");
  nums.querySelector(".bad")?.classList.remove("bad");
}
function yamlMark(ta, line) {  // a line at fault: its number in red, in sight
  const box = ta.closest(".ye"), num = box.querySelector(".ye-nums").children[line - 1];
  if (!num) return;
  num.classList.add("bad");
  box.scrollTop = Math.max(0, num.offsetTop - box.clientHeight / 3);
}
// The line of a setting ("exit.away") in a YAML text, or of the deepest part of its path that is written; 0: none.
function yamlLine(text, path) {
  const want = path.replace(/\[\d+\]/g, "").split("."), open = [];  // open: [column, key] of the keys around the line
  let best = 0, deep = 0;
  text.split("\n").forEach((line, i) => {
    const m = line.match(/^(\s*)(["']?)([^\s"'#:{}[\]-][^"':]*)\2:(\s|$)/);
    if (!m) return;
    while (open.length && open[open.length - 1][0] >= m[1].length) open.pop();
    open.push([m[1].length, m[3]]);
    if (open.length > deep && open.length <= want.length && open.every(([, k], j) => k === want[j])) { best = i + 1; deep = open.length; }
  });
  return best;
}
function yamlType(ta, text) {  // as typed: one step of the browser's own undo, and an input event
  if (!document.execCommand("insertText", false, text)) {
    ta.setRangeText(text, ta.selectionStart, ta.selectionEnd, "end");
    ta.dispatchEvent(new Event("input", { bubbles: true }));
  }
}
document.addEventListener("input", (ev) => { if (ev.target.matches?.(".ye-ta")) yamlPaint(ev.target); }, true);
document.addEventListener("keydown", (ev) => {
  const ta = ev.target;
  if (!ta.matches?.(".ye-ta") || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
  if (ev.key === "Tab") {  // indents (2 spaces); Shift+Tab leaves the box
    ev.preventDefault();
    yamlType(ta, "  ");
  } else if (ev.key === "Enter") {  // keeps the indentation, one step further after "key:"
    ev.preventDefault();
    const line = ta.value.slice(ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1, ta.selectionStart);
    yamlType(ta, "\n" + line.match(/^\s*/)[0] + (/^[^#]*:\s*$/.test(line) ? "  " : ""));
  }
});
