"use strict";

// The page keeps no decision state: every change goes to the server and the whole view is
// drawn again from what comes back. Everything from the server is inserted with textContent,
// never as HTML. Only the cursor, the open forms (edit, add-unit) and the show-all switch live here.
const $ = (id) => document.getElementById(id);

const view = {
  reports: [],
  index: -1,
  detail: null,
  stats: null,
  file: 0,
  cursor: null, // the unit key under the cursor
  editing: null, // the unit key whose edit form is open
  adding: false, // the add-a-missed-unit form is open
  showAll: false,
};

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value);
  }
  for (const child of children) node.append(child);
  return node;
}

async function getJson(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(path + " -> " + response.status);
  return response.json();
}

// A write: the JSON answer on success; on a refusal the server's message is thrown.
async function postJson(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok) {
    const failure = new Error((data && data.error) || "the request failed (" + response.status + ")");
    failure.pending = data && data.pending;
    throw failure;
  }
  return data;
}

// The key tells which fixed list its parts come from.
const KEY_LISTS = {
  technique: ["InterventionType"],
  period: ["Period"],
  structure: ["StructureType", "Period"],
  find: ["FindCategory", "Period"],
  modality: ["Modality"],
  outcome: ["Outcome"],
  "location.precision": ["LocationPrecision"],
};

function label(listName, value) {
  const entry = view.detail && view.detail.labels[listName] && view.detail.labels[listName][value];
  return entry ? entry.es + " / " + entry.en : null;
}

function keyText(key) {
  const [head, rest] = key.includes(":") ? [key.split(":")[0], key.split(":")[1]] : [key, null];
  const lists = KEY_LISTS[head];
  if (!lists) return key;
  const parts = (rest === null ? [] : rest.split("/")).map((part, i) => {
    const found = label(lists[Math.min(i, lists.length - 1)], part);
    return found ? part + " (" + found + ")" : part;
  });
  return rest === null ? key : head + ": " + parts.join(" / ");
}

// A new viewer for every jump: a viewer that is not ready yet ignores a new address, but a
// new one starts at "#page=N" whatever the state of the old one.
function showPage(page) {
  const frame = el("iframe", {
    id: "pdf",
    title: "Report PDF",
    src: "/pdf/" + view.index + "/" + view.file + "#page=" + page,
  });
  frame.addEventListener("load", focusPage); // a viewer that takes the focus gives it back
  $("pdf").replaceWith(frame);
  focusPage();
}

// Keys are read on the page itself: take the focus back from a checkbox, a button, a closed
// form or a viewer.
function formOpen() {
  return view.editing !== null || view.adding || placePanel.typing();
}

function focusPage() {
  if (formOpen() || !$("help").hidden) return; // never pull the focus out of an open form
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  window.focus();
}

function pageButton(page) {
  if (!page) return null;
  return el("button", { class: "page", type: "button", text: "p." + page, onclick: () => showPage(page) });
}

function fieldRow(name, value) {
  const text = typeof value === "object" && value !== null ? JSON.stringify(value) : String(value);
  return el("span", { class: "field" }, el("b", { text: name }), document.createTextNode(text));
}

function appendObject(cell, payload) {
  let page = null;
  let quote = null;
  for (const [name, value] of Object.entries(payload)) {
    if (name === "page") page = value;
    else if (name === "quote") quote = value;
    else cell.append(fieldRow(name + ": ", value));
  }
  const button = pageButton(page);
  if (button) cell.append(button);
  if (quote) cell.append(el("blockquote", { text: quote }));
}

function payloadCell(payload) {
  const cell = el("td");
  if (payload === undefined || payload === null) {
    cell.className = "empty";
    cell.textContent = "(nothing)";
    return cell;
  }
  const entries = Array.isArray(payload) ? payload : [payload];
  for (const entry of entries) {
    if (typeof entry === "object" && entry !== null && !Array.isArray(entry)) appendObject(cell, entry);
    else cell.append(fieldRow("", entry));
  }
  return cell;
}

// ------------------------------------------------------------ the units

function visibleDiffs() {
  const d = view.detail;
  return d.diffs.filter((x) => view.showAll || d.full_check || x.status !== "agree" || d.decisions[x.key]);
}

function diffOf(key) {
  return view.detail.diffs.find((x) => x.key === key);
}

function firstUndecided() {
  const open = visibleDiffs().find((x) => !view.detail.decisions[x.key]);
  const any = visibleDiffs()[0];
  return open ? open.key : any ? any.key : null;
}

function nextUndecidedAfter(key) {
  const list = visibleDiffs();
  const at = list.findIndex((x) => x.key === key);
  const after = list.slice(at + 1).find((x) => !view.detail.decisions[x.key]);
  return after ? after.key : key;
}

function moveCursor(step) {
  const list = visibleDiffs();
  if (list.length === 0) return;
  const at = list.findIndex((x) => x.key === view.cursor);
  const next = Math.min(Math.max((at < 0 ? 0 : at) + step, 0), list.length - 1);
  view.cursor = list[next].key;
  renderTable();
}

function actionButton(text, hint, task) {
  const button = el("button", { type: "button", onclick: () => enqueue(task) }, el("kbd", { text: hint }));
  button.append(document.createTextNode(text));
  return button;
}

function actionsFor(diff) {
  const agree = diff.status === "agree";
  const box = el("div", { class: "actions" });
  box.append(actionButton(agree ? "confirm" : "take A", "1", () => decide(diff.key, agree ? "confirm" : "a")));
  if (!agree) box.append(actionButton("take B", "2", () => decide(diff.key, "b")));
  box.append(actionButton("edit", "e", async () => openEdit(diff.key)));
  box.append(actionButton("drop", "x", () => decide(diff.key, "drop")));
  box.append(actionButton("undo", "u", () => decide(diff.key, "clear")));
  return box;
}

function renderTable() {
  const box = $("table");
  box.replaceChildren();
  const detail = view.detail;
  const shown = new Set(visibleDiffs().map((x) => x.key));
  for (const group of detail.groups) {
    const diffs = detail.diffs.filter((d) => d.group === group && shown.has(d.key));
    if (diffs.length === 0) continue;
    const table = el("table");
    table.append(
      el("caption", { text: group }),
      el("thead", {}, el("tr", {}, el("th", { class: "unit", text: "unit" }), el("th", { text: "A" }), el("th", { text: "B" }))),
    );
    const body = el("tbody");
    for (const diff of diffs) {
      const decision = detail.decisions[diff.key];
      const unit = el("td", { class: "unit" }, document.createTextNode(keyText(diff.key)));
      if (decision) unit.append(el("span", { class: "decided", text: " decided: " + decision.choice }));
      unit.append(actionsFor(diff));
      const classes = [diff.status, diff.key === view.cursor ? "cursor" : "", decision ? "decided-row" : ""];
      const row = el(
        "tr",
        { class: classes.join(" ").trim() },
        unit,
        payloadCell(detail.payloads.a[diff.key]),
        payloadCell(detail.payloads.b[diff.key]),
      );
      row.addEventListener("click", (event) => {
        if (event.target.closest("button")) return;
        view.cursor = diff.key;
        renderTable();
      });
      body.append(row);
      if (view.editing === diff.key) body.append(editRow(diff));
    }
    table.append(body);
    box.append(table);
  }
  const added = addedUnits();
  if (added.length > 0) box.append(addedTable(added));
  const current = box.querySelector("tr.cursor");
  if (current && !formOpen()) current.scrollIntoView({ block: "nearest" });
}

// ------------------------------------------------------------ units both drafts missed

function addedUnits() {
  return Object.values(view.detail.decisions).filter((d) => d.added);
}

function addedTable(units) {
  const table = el("table", { class: "added" });
  table.append(el("caption", { text: "added units (neither draft has them)" }));
  const body = el("tbody");
  for (const decision of units) {
    const unit = el("td", { class: "unit" }, document.createTextNode(keyText(decision.key)));
    const remove = el("button", { type: "button", onclick: () => enqueue(() => removeAdded(decision.key)) });
    remove.append(document.createTextNode("remove"));
    unit.append(el("div", { class: "actions" }, remove));
    body.append(el("tr", { class: "added-row" }, unit, payloadCell(decision.edited)));
  }
  table.append(body);
  return table;
}

// Each kind of unit: the key head and the fields of its form, in order. The key is only the
// address; the server checks that the key and the value fit before anything is stored.
const ADD_KINDS = {
  structure: ["type", "period", "description", "count", "individuals", "page", "quote"],
  period: ["period", "evidence", "date_from", "date_to", "dates_text", "page", "quote"],
  find: ["category", "period", "description", "page", "quote"],
};

function addKey(kind, values) {
  if (kind === "period") return "period:" + values.period;
  return kind + ":" + (kind === "structure" ? values.type : values.category) + "/" + values.period;
}

function firstValue(name) {
  const list = ATTRIBUTE_LISTS[name];
  return list ? Object.keys(view.detail.labels[list] || {})[0] : null;
}

function addFields(kind) {
  const fields = el("div", { class: "fields" });
  for (const name of ADD_KINDS[kind]) {
    fields.append(el("label", {}, el("span", { text: name }), fieldControl("add", name, firstValue(name))));
  }
  return fields;
}

function addForm() {
  const form = el("form", { class: "edit add" });
  const kind = el("select", { name: "kind" });
  for (const name of Object.keys(ADD_KINDS)) kind.append(el("option", { value: name, text: name }));
  let fields = addFields(kind.value);
  kind.addEventListener("change", () => {
    const next = addFields(kind.value);
    fields.replaceWith(next);
    fields = next;
  });
  form.append(el("label", {}, el("span", { text: "unit" }), kind), fields);
  form.append(
    el(
      "div",
      { class: "buttons" },
      el("button", { type: "submit", text: "add the unit" }),
      el("button", { type: "button", text: "cancel (Esc)", onclick: closeAdd }),
    ),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = {};
    for (const control of fields.querySelectorAll("[name]")) values[control.name] = readControl(control);
    const key = addKey(kind.value, values);
    enqueue(() => sendUnit(key, values));
  });
  form.addEventListener("keydown", (event) => formKey(event, form));
  queueMicrotask(() => kind.focus());
  return form;
}

function renderAdd() {
  const box = $("add-box");
  box.replaceChildren();
  const full = view.detail.full_check;
  $("add-unit-button").hidden = !full || view.adding;
  if (full && view.adding) box.append(addForm());
}

function openAdd() {
  if (!view.detail.full_check) return;
  view.adding = true;
  view.editing = null;
  setMessage("");
  renderTable();
  renderAdd();
}

function closeAdd() {
  view.adding = false;
  renderAdd();
  focusPage();
}

async function sendUnit(key, value) {
  setMessage("");
  const detail = await postJson("/api/reports/" + view.index + "/units", { key, value });
  view.adding = false;
  await applyDetail(detail);
  focusPage();
}

async function removeAdded(key) {
  setMessage("");
  const detail = await postJson("/api/reports/" + view.index + "/decisions", { key, action: "remove" });
  await applyDetail(detail);
}

// ------------------------------------------------------------ the edit form

// Which fixed list an attribute draws its values from.
const ATTRIBUTE_LISTS = { period: "Period", evidence: "PeriodEvidence", type: "StructureType", category: "FindCategory" };
const NUMBER_ATTRIBUTES = new Set(["page", "start", "end", "date_from", "date_to", "count", "individuals"]);

function listFor(key, name) {
  if (ATTRIBUTE_LISTS[name]) return ATTRIBUTE_LISTS[name];
  if (name !== "value") return null;
  const lists = KEY_LISTS[key.includes(":") ? key.split(":")[0] : key];
  return lists ? lists[0] : null;
}

function fieldControl(key, name, value) {
  const list = listFor(key, name);
  if (list) {
    const select = el("select", { name });
    const values = Object.keys(view.detail.labels[list] || {});
    if (!values.includes(value)) values.unshift(value);
    for (const v of values) {
      const option = el("option", { value: v, text: v + (label(list, v) ? " - " + label(list, v) : "") });
      if (v === value) option.selected = true;
      select.append(option);
    }
    return select;
  }
  if (name === "quote") {
    const area = el("textarea", { name, rows: "3" });
    area.value = value === null || value === undefined ? "" : String(value);
    return area;
  }
  const isNumber = NUMBER_ATTRIBUTES.has(name) || typeof value === "number";
  const input = el("input", { name, type: isNumber ? "number" : "text" });
  if (isNumber) input.step = "any";
  input.value = value === null || value === undefined ? "" : String(value);
  return input;
}

function readControl(control) {
  if (control.tagName === "SELECT") return control.value;
  const text = control.value;
  if (control.type === "number") return text.trim() === "" ? null : Number(text);
  return text.trim() === "" ? null : text;
}

function itemGroup(key, item) {
  const group = el("fieldset");
  const scalar = typeof item !== "object" || item === null;
  const entries = scalar ? [["value", item]] : Object.entries(item);
  for (const [name, value] of entries) {
    group.append(el("label", {}, el("span", { text: name }), fieldControl(key, name, value)));
  }
  group.dataset.scalar = scalar ? "1" : "";
  return group;
}

function readGroup(group) {
  const out = {};
  for (const control of group.querySelectorAll("[name]")) out[control.name] = readControl(control);
  return group.dataset.scalar ? out.value : out;
}

// What the form starts from: the earlier edit, else the chosen draft, else whichever has it.
function prefill(key) {
  const decision = view.detail.decisions[key];
  if (decision && decision.choice === "edited") return decision.edited;
  const { a, b } = view.detail.payloads;
  const preferred = decision && decision.choice === "b" ? [b, a] : [a, b];
  for (const side of preferred) if (side[key] !== undefined && side[key] !== null) return side[key];
  return null;
}

// A form acts on Esc and Ctrl+Enter only: a plain Enter in a field or a list never submits it
// (a button keeps its own Enter, and a text area its new line).
function formKey(event, form) {
  if (event.key !== "Enter") return;
  if (event.ctrlKey) {
    event.preventDefault();
    event.stopPropagation();
    form.requestSubmit();
  } else if (event.target.tagName === "INPUT" || event.target.tagName === "SELECT") {
    event.preventDefault();
  }
}

function editRow(diff) {
  const start = prefill(diff.key);
  const many = Array.isArray(start);
  const form = el("form", { class: "edit" });
  const groups = el("div");
  for (const item of many ? start : [start]) groups.append(itemGroup(diff.key, item));
  form.append(groups);
  const buttons = el("div", { class: "buttons" });
  if (many) {
    buttons.append(
      el("button", {
        type: "button",
        text: "add an item",
        onclick: () => groups.append(itemGroup(diff.key, groups.lastElementChild ? readGroup(groups.lastElementChild) : {})),
      }),
      el("button", {
        type: "button",
        text: "remove the last item",
        onclick: () => groups.children.length > 1 && groups.lastElementChild.remove(),
      }),
    );
  }
  buttons.append(
    el("button", { type: "submit", text: "save the edit" }),
    el("button", { type: "button", text: "cancel (Esc)", onclick: closeEdit }),
  );
  form.append(buttons);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const items = Array.from(groups.children).map(readGroup);
    enqueue(() => send(diff.key, "edit", many ? items : items[0]));
  });
  form.addEventListener("keydown", (event) => formKey(event, form));
  const cell = el("td", { colspan: "3" }, form);
  const row = el("tr", { class: "editrow" }, cell);
  queueMicrotask(() => {
    const first = form.querySelector("input, select, textarea");
    if (first) first.focus();
  });
  return row;
}

function openEdit(key) {
  view.cursor = key;
  view.editing = key;
  view.adding = false;
  renderAdd();
  setMessage("");
  renderTable();
}

function closeEdit() {
  view.editing = null;
  renderTable();
  focusPage();
}

// ------------------------------------------------------------ talking to the server

function setMessage(text) {
  $("message").textContent = text;
}

// Draw everything again from the server's answer.
async function applyDetail(detail) {
  view.detail = detail;
  const [reports, stats] = await Promise.all([getJson("/api/reports"), getJson("/api/stats")]);
  view.reports = reports;
  view.stats = stats;
  renderAll();
}

// Everything the user asks for (a key, a click) waits its turn here and runs one at a time, in
// order, so keys that come faster than the answers each act on the unit the cursor reached.
const inbox = [];
let draining = false;
async function enqueue(task) {
  inbox.push(task);
  if (draining) return;
  draining = true;
  while (inbox.length > 0) {
    try {
      await inbox.shift()();
    } catch (error) {
      setMessage(error.message);
    }
  }
  draining = false;
}

async function send(key, action, edited) {
  setMessage("");
  const body = { key, action };
  if (edited !== undefined) body.edited = edited;
  const detail = await postJson("/api/reports/" + view.index + "/decisions", body);
  if (action !== "clear") view.cursor = nextUndecidedAfter(key);
  view.editing = null;
  await applyDetail(detail);
}

function decide(key, action) {
  view.cursor = key;
  return send(key, action);
}

const DRAFT_NOTE = "Draft pin not saved: press s, or Esc to discard.";

async function markDone() {
  if (placePanel.unsaved()) {
    setMessage(DRAFT_NOTE); // done would use the old saved pin: say so instead
    return;
  }
  setMessage("");
  try {
    const detail = await postJson("/api/reports/" + view.index + "/done", {});
    await applyDetail(detail);
  } catch (error) {
    if (error.pending) setMessage("Not done yet. Pending: " + error.pending.join(", "));
    else throw error;
    return;
  }
  const next = view.reports.find((r) => !r.done && r.index !== view.index);
  if (next) await openReport(next.index);
}

// ------------------------------------------------------------ the rest of the page

function renderSummary() {
  const d = view.detail;
  const differing = d.diffs.filter((x) => x.status !== "agree").length;
  const parts = [
    d.split + (d.full_check ? ", full check" : "") + (d.done ? ", done" : ""),
    differing + " of " + d.diffs.length + " units differ",
    d.units_left + " units left",
  ];
  $("summary").replaceChildren(el("span", { text: parts.join(" · ") }));
  const badge = $("mode-badge");
  badge.textContent = d.full_check ? "check in full" : "standard check";
  badge.className = d.full_check ? "mode full" : "mode";
  const notes = {
    pin: "pin (click the map, then save it with s)",
    catalogue: "catalogue choice (pick an item, or 0 for none)",
  };
  const rest = d.pending.filter((k) => notes[k]).map((k) => notes[k]);
  $("pending-note").textContent = d.done || rest.length === 0 ? "" : "Still needed: " + rest.join(", ");
}

function renderStats() {
  const stats = view.stats;
  const box = $("stats");
  box.replaceChildren();
  if (!stats) return;
  const rate = (100 * stats.rate).toFixed(1) + "%";
  box.append(
    document.createTextNode(
      "left here: " + (view.detail ? view.detail.units_left : 0) + " · shared errors " +
        stats.shared_errors + "/" + stats.agreed + " = " + rate + " (limit " + (100 * stats.threshold) + "%) ",
    ),
  );
  if (stats.agreed === 0) box.append(el("span", { text: "no data yet" }));
  else if (stats.trusted) box.append(el("span", { class: "good", text: "trusted" }));
  else box.append(el("span", { class: "bad", text: "not trusted" }));
}

function renderFiles() {
  const box = $("files");
  box.replaceChildren();
  const files = view.detail.files;
  if (files.length === 0) box.append(el("span", { class: "pending-note", text: "no PDF available" }));
  if (files.length > 1) {
    for (const file of files) {
      box.append(
        el("button", {
          type: "button",
          class: file.n === view.file ? "current" : "",
          text: "file " + (file.n + 1) + " of " + files.length,
          onclick: () => {
            view.file = file.n;
            renderFiles();
            showPage(1);
          },
        }),
      );
    }
  }
}

function renderProgress() {
  const p = view.stats.progress;
  $("done-label").textContent = "done " + p.reports_done + "/" + p.reports_total;
  $("done-bar").max = Math.max(p.reports_total, 1);
  $("done-bar").value = p.reports_done;
  $("full-label").textContent = "full check " + p.full_check_done + "/" + p.full_check_total;
  $("full-bar").max = Math.max(p.full_check_total, 1);
  $("full-bar").value = p.full_check_done;
}

function renderList() {
  const nav = $("reports");
  nav.replaceChildren();
  for (const r of view.reports) {
    const classes = [r.index === view.index ? "current" : "", r.done ? "done" : ""].join(" ").trim();
    const button = el("button", { type: "button", class: classes, onclick: () => goToReport(r.index) });
    button.append(document.createTextNode((r.done ? "✓ " : "") + r.handle));
    button.append(el("span", { class: "tag", text: r.split }));
    if (r.full_check) button.append(el("span", { class: "tag full", text: "full" }));
    button.append(el("span", { class: "tag", text: String(r.pending) }));
    nav.append(button);
  }
}

function renderAll() {
  if (!view.detail.diffs.some((x) => x.key === view.cursor)) view.cursor = firstUndecided();
  $("title").textContent = view.detail.handle;
  $("done-button").disabled = view.detail.done;
  renderProgress();
  renderStats();
  renderList();
  renderSummary();
  renderTable();
  renderAdd();
  placePanel.render(view.detail);
}

async function openReport(index) {
  view.index = index;
  view.editing = null;
  view.adding = false;
  view.detail = await getJson("/api/reports/" + index);
  view.stats = await getJson("/api/stats");
  view.reports = await getJson("/api/reports");
  view.file = view.detail.files.length > 0 ? view.detail.files[0].n : 0;
  view.cursor = firstUndecided();
  location.hash = "report=" + index;
  setMessage("");
  renderAll();
  renderFiles();
  if (view.detail.files.length > 0) showPage(1);
  else $("pdf").removeAttribute("src");
}

// An unsaved draft pin is not dropped silently: the first try says so, a second one leaves.
function goToReport(index) {
  if (placePanel.blocksLeaving()) {
    setMessage(DRAFT_NOTE);
    return Promise.resolve();
  }
  return openReport(index);
}

function moveReport(step) {
  const next = view.index + step;
  if (next < 0 || next >= view.reports.length) return Promise.resolve();
  return goToReport(next);
}

// ------------------------------------------------------------ keys

const SHORTCUTS = [
  ["j / k", "next / previous unit"],
  ["1 or a", "take A (confirm an agreed unit)"],
  ["2 or b", "take B"],
  ["e", "edit"],
  ["Enter", "confirm the agreed unit (check in full only)"],
  ["n", "add a unit both drafts missed (check in full only)"],
  ["x", "drop"],
  ["u", "undo the decision"],
  ["] / [", "next / previous report"],
  ["p", "place the pin at the map centre (not saved yet)"],
  ["s", "save the placed pin"],
  ["g", "go to typed coordinates (decimal or UTM)"],
  ["/", "search the catalogue (arrows, Enter)"],
  ["0", "no catalogue item"],
  ["Ctrl+Enter", "mark the report done"],
  ["Esc", "close the form or this list"],
  ["?", "this list"],
];

function toggleHelp(show) {
  $("help").hidden = show === undefined ? !$("help").hidden : !show;
  if ($("help").hidden) focusPage();
}

// Enter confirms an agreed, still undecided unit of a report that is checked in full.
function confirmable() {
  const unit = view.cursor ? diffOf(view.cursor) : null;
  const ok = view.detail && view.detail.full_check && unit && unit.status === "agree";
  return ok && !view.detail.decisions[unit.key] ? unit : null;
}

function handleKey(key) {
  if (formOpen()) return; // a form is open: no shortcut may act on the unit being edited
  const unit = view.cursor && diffOf(view.cursor) ? diffOf(view.cursor) : null;
  switch (key) {
    case "j":
      return moveCursor(1);
    case "k":
      return moveCursor(-1);
    case "1":
    case "a":
      return unit && decide(unit.key, unit.status === "agree" ? "confirm" : "a");
    case "2":
    case "b":
      return unit && unit.status !== "agree" && decide(unit.key, "b");
    case "Enter": {
      const agreed = confirmable(); // looked at again here: an earlier key may have decided it
      return agreed && decide(agreed.key, "confirm");
    }
    case "n":
      return openAdd();
    case "e":
      return unit && openEdit(unit.key);
    case "x":
      return unit && decide(unit.key, "drop");
    case "u":
      return unit && decide(unit.key, "clear");
    case "]":
      return moveReport(1);
    case "[":
      return moveReport(-1);
    default:
      return placePanel.key(key);
  }
}

// Only the edit form's fields take typed text; the checkbox and the buttons leave the keys alone.
const TEXT_ENTRY = "form.edit input, form.edit select, form.edit textarea";
const KEYS = new Set(["j", "k", "1", "a", "2", "b", "e", "x", "u", "n", "]", "[", "p", "s", "0", "/", "g"]);

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (!$("help").hidden) toggleHelp(false);
    else if (view.editing) closeEdit();
    else if (view.adding) closeAdd();
    else if (placePanel.typing()) placePanel.leave();
    else if (placePanel.discard()) setMessage("");
    return;
  }
  if (formOpen()) return; // only Esc (above) and the form's own Ctrl+Enter act
  const typing = event.target.closest && event.target.closest(TEXT_ENTRY);
  if (event.ctrlKey && event.key === "Enter") {
    if (typing || !view.detail) return; // inside a form Ctrl+Enter saves the edit instead
    event.preventDefault();
    enqueue(markDone);
    return;
  }
  if (typing || event.ctrlKey || event.metaKey || event.altKey || !view.detail) return;
  if (event.key === "?") {
    event.preventDefault();
    toggleHelp();
    return;
  }
  if (event.key === "Enter") {
    // Plain Enter only when it will confirm a unit: otherwise a focused button keeps its own Enter.
    if (!$("help").hidden || !confirmable()) return;
  } else if (!KEYS.has(event.key)) return;
  event.preventDefault();
  const key = event.key;
  enqueue(async () => handleKey(key)); // after any write still on its way: "1 1 1" hits three units
});

async function start() {
  for (const [keys, what] of SHORTCUTS) {
    $("help-list").append(el("dt", { text: keys }), el("dd", { text: what }));
  }
  $("help-button").addEventListener("click", () => toggleHelp());
  $("add-unit-button").addEventListener("click", () => {
    openAdd();
  });
  $("help-close").addEventListener("click", () => toggleHelp(false));
  $("done-button").addEventListener("click", () => {
    enqueue(markDone);
    focusPage();
  });
  $("show-all").addEventListener("change", (event) => {
    view.showAll = event.target.checked;
    view.cursor = firstUndecided();
    renderTable();
    focusPage();
  });
  view.reports = await getJson("/api/reports");
  const wanted = /report=([0-9]+)/.exec(location.hash);
  const kept = wanted && view.reports.find((r) => r.index === Number(wanted[1]));
  // Resume where the page was left, else on the first report that is not done.
  const first = kept || view.reports.find((r) => !r.done) || view.reports[0];
  if (first) await openReport(first.index);
}

start().catch((error) => {
  $("title").textContent = "Could not load: " + error.message;
});
