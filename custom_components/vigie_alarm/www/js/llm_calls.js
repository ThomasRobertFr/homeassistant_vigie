// ---- LLM calls: prompt, images, answer
// The activity card's "AI requests" (activity.js) loads by itself when the tab shows: one vigie_alarm/llm_calls call, no image. A call's images
// are signed and fetched only when its row is opened (60 calls of a few frames each would be hundreds of
// requests). The "calls of this event" dialog opens every row it shows, so it fetches them straight away.
const KINDS = { person: $t("person check"), check: $t("alarm check"), garden: $t("garden check") };
// One call as a row of the activity feed (activity.js) and of the "calls of this event" dialog: what was asked and the
// answer in words; open: what the model saw and said, then the prompt and the raw answer, folded.
function callRow(c, prompts, time = hm) {
  const a = c.answer || {}, where = c.room ? ` · ${esc(roomName(c.room))}` : "";
  const what = c.kind === "summary" ? $t("Incident summary") : (KINDS[c.kind] || c.kind).replace(/^./, (x) => x.toUpperCase());
  const [cls, said] = c.error ? ["warn", $t`failed (${esc(c.error)})`] : !c.answer ? ["", $t("running…")]
    : c.kind === "summary" ? ["", a.burglary_likelihood != null ? $t`break-in ${pctOf(a.burglary_likelihood)} likely` : $t("written")]
    : a.human_detected ? ["bad", `${$t("someone is there")}${a.human_confidence != null ? $t`, ${pctOf(a.human_confidence)} sure` : ""}`]
    : ["", `${$t("nobody there")}${a.pet_detected ? `, ${$t("only a pet")}` : ""}`];
  const n = (c.images || []).length, note = a.description || a.summary || a.text || "";
  return `<details class="call act" data-imgs="${esc(JSON.stringify(c.images || []))}"><summary class="with-code"><span class="act-t">${time(c.t)}</span><span class="act-ic ${a.burglary_signs ? "bad" : cls}">${ic(c.kind === "summary" ? "brain" : "robot-outline")}</span>`
    + `<span><b>${esc(what)}</b>${where}: ${said}${a.burglary_signs ? ` · <span class="bad-text">${$t("signs of a break-in")}</span>` : ""}</span><span class="muted small">${esc(c.model)}${c.duration != null ? ` · ${c.duration} s` : ""}</span></summary>`
    + `${note ? `<div class="act-note">${esc(note)}</div>` : ""}${n ? `<div class="muted small">${$n(n, "# picture, in the order sent", "# pictures, in the order sent")}</div>` : ""}<div class="imgs"></div>`
    + `<details class="small"><summary class="muted">${$t("Prompt")}</summary><pre>${esc(prompts[c.prompt] || $t("(prompt no longer kept)"))}</pre></details>`
    + `<details class="small"><summary class="muted">${$t("Whole answer")}${c.usage ? ` · ${$t`${c.usage.in.toLocaleString(LOC)} tokens in, ${(c.usage.out + (c.usage.thoughts || 0)).toLocaleString(LOC)} out`}` : ""}</summary><pre>${esc(c.answer ? JSON.stringify(c.answer, null, 2) : c.error || "—")}</pre></details></details>`;
}
const callsHtml = (res) => [...res.calls].reverse().map((c) => callRow(c, res.prompts, when)).join("") || `<span class="muted small">${$t("no call kept")}</span>`;
// A row's images, signed and drawn the first time it opens.
async function callImages(d) {
  if (!d.open || d.dataset.loaded || !d.dataset.imgs) return;  // an event without pictures (activity.js)
  d.dataset.loaded = "1";
  const box = d.querySelector(".imgs");
  try {
    const urls = await Promise.all(JSON.parse(d.dataset.imgs || "[]").map(mediaUrl));
    box.innerHTML = urls.map((u, i) => `<img src="${esc(u)}" alt="image ${i + 1}" data-cap="${$t`Picture ${i + 1}`}" onerror="this.alt='${$t`image ${i + 1}: deleted`}'">`).join("");
  } catch (e) { delete d.dataset.loaded; box.innerHTML = `<span class="err">${esc(errText(e))}</span>`; }
}
// toggle doesn't bubble: listen in the capture phase, once per container.
for (const id of ["vevents", "calls-dlg-body"]) $(id).addEventListener("toggle", (ev) => { if (ev.target.matches?.("details.call")) callImages(ev.target); }, true);
async function showCalls(ids) {
  $("calls-dlg-title").textContent = $n(ids.length, "LLM: # call of this event", "LLM: # calls of this event");
  $("calls-dlg-body").innerHTML = `<span class="muted small">${$t("Loading…")}</span>`;
  $("calls-dlg").showModal();
  try {
    $("calls-dlg-body").innerHTML = callsHtml(await ws({ type: "vigie_alarm/llm_calls", ids }));
    $("calls-dlg-body").querySelectorAll("details").forEach((d) => { d.open = true; callImages(d); });
  } catch (e) { $("calls-dlg-body").innerHTML = `<span class="err">${esc(errText(e))}</span>`; }
}

$("calls-dlg-close").onclick = () => $("calls-dlg").close();
$("calls-dlg").addEventListener("click", (ev) => { if (ev.target === $("calls-dlg")) $("calls-dlg").close(); });

