"use strict";

// Read-only view. Everything from the server is inserted with textContent, never as HTML.
const $ = (id) => document.getElementById(id);

const view = { reports: [], index: -1, detail: null, file: 0 };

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

function showPage(page) {
  const file = view.file;
  // The query is ignored by the server; a new one makes Chrome navigate again.
  $("pdf").src = "/pdf/" + view.index + "/" + file + "?nonce=" + Date.now() + "#page=" + page;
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

function renderTable() {
  const box = $("table");
  box.replaceChildren();
  const detail = view.detail;
  const byKey = new Map(detail.diffs.map((d) => [d.key, d]));
  for (const group of detail.groups) {
    const diffs = detail.diffs.filter((d) => d.group === group);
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
      body.append(
        el(
          "tr",
          { class: diff.status },
          unit,
          payloadCell(detail.payloads.a[diff.key]),
          payloadCell(detail.payloads.b[diff.key]),
        ),
      );
    }
    table.append(body);
    box.append(table);
  }
  return byKey;
}

function renderSummary() {
  const d = view.detail;
  const differing = d.diffs.filter((x) => x.status !== "agree").length;
  const parts = [
    d.split + (d.full_check ? ", full check" : ""),
    differing + " of " + d.diffs.length + " units differ",
    d.pending.length + " items pending",
  ];
  $("summary").replaceChildren(el("span", { text: parts.join(" · ") }));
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
  const done = view.reports.filter((r) => r.done).length;
  const full = view.reports.filter((r) => r.full_check);
  const fullDone = full.filter((r) => r.done).length;
  $("done-label").textContent = "done " + done + "/" + view.reports.length;
  $("done-bar").max = Math.max(view.reports.length, 1);
  $("done-bar").value = done;
  $("full-label").textContent = "full check " + fullDone + "/" + full.length;
  $("full-bar").max = Math.max(full.length, 1);
  $("full-bar").value = fullDone;
}

function renderList() {
  const nav = $("reports");
  nav.replaceChildren();
  for (const r of view.reports) {
    const classes = [r.index === view.index ? "current" : "", r.done ? "done" : ""].join(" ").trim();
    const button = el("button", { type: "button", class: classes, onclick: () => openReport(r.index) });
    button.append(document.createTextNode((r.done ? "✓ " : "") + r.handle));
    button.append(el("span", { class: "tag", text: r.split }));
    if (r.full_check) button.append(el("span", { class: "tag full", text: "full" }));
    button.append(el("span", { class: "tag", text: String(r.pending) }));
    nav.append(button);
  }
}

async function openReport(index) {
  view.index = index;
  view.detail = await getJson("/api/reports/" + index);
  view.file = view.detail.files.length > 0 ? view.detail.files[0].n : 0;
  $("title").textContent = view.detail.handle;
  renderList();
  renderSummary();
  renderFiles();
  renderTable();
  if (view.detail.files.length > 0) showPage(1);
  else $("pdf").removeAttribute("src");
}

async function start() {
  view.reports = await getJson("/api/reports");
  renderProgress();
  // Resume on the first report that is not done.
  const first = view.reports.find((r) => !r.done) || view.reports[0];
  if (first) await openReport(first.index);
}

start().catch((error) => {
  $("title").textContent = "Could not load: " + error.message;
});
