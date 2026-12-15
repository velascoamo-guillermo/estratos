"use strict";

// The place panel: the map (Leaflet, OpenStreetMap tiles), the pin, and the catalogue link.
// It decides nothing: the pin and the catalogue choice are saved by the server, which checks
// them. The page proposes no position: the pin is where the checker put it, and only an
// explicit save (the button or the `s` key) stores it. Everything from the server or the
// catalogue is inserted with textContent. It uses the helpers of app.js (loaded after this
// file) when a function runs, never while this file loads.

const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"; // tile coordinates only
// Leaflet reads this one fixed string as markup; nothing from a report goes into it.
const ATTRIBUTION =
  '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors';
const IAPH_PAGE = "https://guiadigital.iaph.es/";
const CORDOBA_VIEW = { center: [37.85, -4.75], zoom: 8 }; // the province, when no pin is saved
const PIN_ZOOM = 16;
const SEARCH_DELAY_MS = 300;
const COORD_DECIMALS = 6;

const place = {
  map: null,
  marker: null,
  shown: -1, // the report index the panel is showing
  saved: null, // the saved pin of that report: {lat, lon} or null
  draft: null, // a position placed on the map and not saved yet
  detail: null,
  results: [],
  active: -1, // the result the arrow keys reached
  seq: 0, // answers of older searches are ignored
  timer: null,
  warned: false, // the "draft not saved" note was shown once for the report being left
};

const placeEl = (id) => document.getElementById(id);

function round(value) {
  return Number(value.toFixed(COORD_DECIMALS));
}

function ensureMap() {
  if (place.map) return;
  place.map = L.map("map", { keyboard: false }); // no map keys: the page's own keys stay free
  L.tileLayer(TILES, { maxZoom: 19, attribution: ATTRIBUTION }).addTo(place.map);
  place.map.on("click", (event) => setDraft(event.latlng.lat, event.latlng.lng));
  place.marker = L.marker(CORDOBA_VIEW.center, { draggable: true, keyboard: false });
  place.marker.on("dragend", () => {
    const at = place.marker.getLatLng();
    setDraft(at.lat, at.lng);
  });
  place.map.setView(CORDOBA_VIEW.center, CORDOBA_VIEW.zoom);
}

// ------------------------------------------------------------ the pin

function positionText(pin) {
  return pin.lat.toFixed(COORD_DECIMALS) + ", " + pin.lon.toFixed(COORD_DECIMALS);
}

function showPin() {
  const shown = place.draft || place.saved;
  if (shown) {
    place.marker.setLatLng([shown.lat, shown.lon]);
    if (!place.map.hasLayer(place.marker)) place.marker.addTo(place.map);
  } else if (place.map.hasLayer(place.marker)) {
    place.marker.remove();
  }
  const status = placeEl("pin-status");
  if (place.draft) {
    status.textContent = "Not saved: " + positionText(place.draft);
    status.className = "unsaved";
  } else if (place.saved) {
    status.textContent = "Saved pin: " + positionText(place.saved);
    status.className = "saved";
  } else {
    status.textContent = "No pin yet: click the map, then save it";
    status.className = "missing";
  }
  placeEl("pin-save").disabled = !place.draft;
}

function setDraft(lat, lon) {
  place.draft = { lat: round(lat), lon: round(lon) };
  place.warned = false;
  showPin();
}

function pinAtCentre() {
  const centre = place.map.getCenter();
  setDraft(centre.lat, centre.lng);
}

// A save is a job on the page's queue that carries the report and the position it was asked
// for: it never reads `view.index` or `place.draft` when it runs, so a key that came earlier
// or later cannot move it to another report.
function pinJob(index, pin) {
  return async () => {
    setMessage("");
    const detail = await postJson("/api/reports/" + index + "/pin", pin);
    const d = place.draft;
    if (place.shown === index && d && d.lat === pin.lat && d.lon === pin.lon) place.draft = null;
    await showAnswer(detail);
  };
}

// The answer is drawn only if its report is still the one on the page.
async function showAnswer(detail) {
  if (detail.index === view.index) await applyDetail(detail);
}

// From a button: asked now, queued behind what is already on its way.
function savePin() {
  if (!place.draft) return Promise.resolve();
  return enqueue(pinJob(view.index, { ...place.draft }));
}

// Unsaved page state: a placed position that is not the saved pin.
function unsavedDraft() {
  const d = place.draft;
  const s = place.saved;
  return !!d && !(s && s.lat === d.lat && s.lon === d.lon);
}

async function goTo() {
  const note = placeEl("goto-note");
  note.textContent = "";
  try {
    const found = await postJson("/api/parse-position", { text: placeEl("goto").value });
    place.map.setView([found.lat, found.lon], PIN_ZOOM);
    note.textContent = found.datum
      ? "Converted from UTM zone " + found.zone + (found.zone_assumed ? " (no zone typed: assumed)" : " (typed)") +
        ", " + found.datum + ". ED50 coordinates from older reports are not shifted (about 100-200 m off): place the pin by eye."
      : "";
  } catch (error) {
    note.textContent = error.message;
  }
}

// ------------------------------------------------------------ the catalogue

function chosenLine(detail) {
  const box = placeEl("catalogue-saved");
  box.replaceChildren();
  box.className = "";
  const chosen = detail.catalogue;
  if (chosen === null) {
    box.className = "missing";
    box.textContent = "No catalogue choice yet";
  } else if (chosen.iaph_id === null) {
    box.className = "saved";
    box.textContent = "Confirmed: no catalogue item";
  } else {
    box.className = "saved";
    const item = detail.catalogue_item;
    const text = item ? item.name + (item.municipality ? " (" + item.municipality + ")" : "") : "item " + chosen.iaph_id;
    box.append(document.createTextNode("Linked: " + text + " "));
    if (item && typeof item.url === "string" && item.url.startsWith(IAPH_PAGE)) {
      const link = document.createElement("a");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "open the public page";
      box.append(link);
    }
  }
}

function itemText(item) {
  return [item.name, item.municipality, item.type].filter((part) => part).join(" · ");
}

function paintResults() {
  const list = placeEl("cat-results");
  list.replaceChildren();
  place.results.forEach((item, index) => {
    const row = document.createElement("li");
    row.setAttribute("role", "option");
    row.id = "cat-result-" + index;
    row.textContent = itemText(item);
    if (index === place.active) {
      row.className = "active";
      row.setAttribute("aria-selected", "true");
    }
    row.addEventListener("click", () => chooseItem(item));
    list.append(row);
  });
  const active = placeEl("cat-result-" + place.active);
  if (active) active.scrollIntoView({ block: "nearest" });
}

async function runSearch() {
  clearTimeout(place.timer);
  const seq = ++place.seq;
  const note = placeEl("cat-note");
  const name = placeEl("cat-q").value.trim();
  const town = placeEl("cat-town").value.trim();
  if (!name) {
    place.results = [];
    place.active = -1;
    paintResults();
    note.textContent = "Type part of the site name.";
    return;
  }
  try {
    const query = "q=" + encodeURIComponent(name) + "&municipality=" + encodeURIComponent(town);
    const found = await getJson("/api/catalogue?" + query);
    if (seq !== place.seq) return; // a newer search is on its way
    place.results = found.items;
    place.active = -1;
    paintResults();
    if (!found.available) note.textContent = "The catalogue was never synced: run estratos iaph-sync.";
    else if (found.items.length === 0) note.textContent = "No results. Try fewer words or clear the municipality.";
    else note.textContent = found.items.length + " results: arrow keys, then Enter.";
  } catch (error) {
    if (seq === place.seq) note.textContent = error.message;
  }
}

// The old list is gone the moment the text changes, so Enter cannot pick from an older query;
// an answer still on its way belongs to older text and is ignored (`seq`).
function searchSoon() {
  place.seq += 1;
  place.results = [];
  place.active = -1;
  paintResults();
  placeEl("cat-note").textContent = "Searching…";
  clearTimeout(place.timer);
  place.timer = setTimeout(runSearch, SEARCH_DELAY_MS);
}

function catalogueJob(index, iaphId) {
  return async () => {
    setMessage("");
    const detail = await postJson("/api/reports/" + index + "/catalogue", { iaph_id: iaphId });
    await showAnswer(detail);
  };
}

// From the box or a button: the report is the one on the page now.
function chooseItem(item) {
  leavePlacePanel();
  return enqueue(catalogueJob(view.index, item.id));
}

function chooseNone() {
  leavePlacePanel();
  return enqueue(catalogueJob(view.index, null));
}

function moveActive(step) {
  if (place.results.length === 0) return;
  const last = place.results.length - 1;
  place.active = Math.min(last, Math.max(0, place.active + step));
  paintResults();
}

// The box handles its own keys: they must not reach the page's key handler, which would read
// the Enter that picked a result as "confirm this unit".
function searchKey(event) {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    event.stopPropagation();
    moveActive(event.key === "ArrowDown" ? 1 : -1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    event.stopPropagation();
    if (place.active >= 0) chooseItem(place.results[place.active]);
    else runSearch();
  }
}

// ------------------------------------------------------------ what the drafts print

function hintLine(label, values) {
  const line = document.createElement("div");
  const name = document.createElement("b");
  name.textContent = label + ": ";
  line.append(name, document.createTextNode(values.length ? values.join(" | ") : "(none)"));
  return line;
}

function paintHints(hints) {
  placeEl("hints").replaceChildren(
    hintLine("Printed coordinates", hints.printed_coordinates),
    hintLine("Address", hints.address),
    hintLine("Site names", hints.site_names),
    hintLine("Municipality", hints.municipality),
  );
  placeEl("printed-url").replaceChildren(hintLine("Printed catalogue link", hints.iaph_url));
}

// ------------------------------------------------------------ the page asks for these

// A new report: the map goes to its saved pin or to the province, and the boxes are prefilled
// from the drafts (never from the catalogue, and the pin never).
function openPlace(detail) {
  place.shown = detail.index;
  place.draft = null;
  place.warned = false;
  place.saved = detail.pin;
  place.results = [];
  place.active = -1;
  placeEl("goto").value = detail.hints.printed_coordinates[0] || "";
  placeEl("goto-note").textContent = "";
  placeEl("cat-q").value = detail.hints.site_names[0] || "";
  placeEl("cat-town").value = detail.hints.municipality[0] || "";
  paintHints(detail.hints);
  paintResults();
  if (detail.pin) place.map.setView([detail.pin.lat, detail.pin.lon], PIN_ZOOM);
  else place.map.setView(CORDOBA_VIEW.center, CORDOBA_VIEW.zoom);
  place.map.invalidateSize();
  runSearch();
}

const placePanel = {
  // Drawn again after every answer; only a different report resets the map and the boxes.
  render(detail) {
    ensureMap();
    place.detail = detail;
    if (place.shown !== detail.index) openPlace(detail);
    else place.saved = detail.pin;
    showPin();
    chosenLine(detail);
  },
  // True while one of the panel's text boxes has the focus: no page shortcut may act then.
  typing() {
    const active = document.activeElement;
    return !!active && ["goto", "cat-q", "cat-town"].includes(active.id);
  },
  leave: leavePlacePanel,
  unsaved: unsavedDraft,
  // Leaving the report with a draft that is not saved: said once, a second try leaves.
  blocksLeaving() {
    if (!unsavedDraft() || place.warned) return false;
    place.warned = true;
    return true;
  },
  // Esc: forget the placed position.
  discard() {
    if (!place.draft) return false;
    place.draft = null;
    place.warned = false;
    showPin();
    return true;
  },
  // The page-level keys of the panel; true when the key was one of them.
  key(key) {
    if (!place.map) return false;
    switch (key) {
      case "p":
        pinAtCentre();
        return true;
      // Inside the key's own turn on the queue: the job runs now, for this report and this draft.
      case "s":
        return place.draft ? pinJob(view.index, { ...place.draft })() : Promise.resolve(true);
      case "0":
        leavePlacePanel();
        return catalogueJob(view.index, null)();
      case "/":
        placeEl("cat-q").focus();
        placeEl("cat-q").select();
        return true;
      case "g":
        placeEl("goto").focus();
        placeEl("goto").select();
        return true;
      default:
        return false;
    }
  },
};

function leavePlacePanel() {
  if (placePanel.typing()) document.activeElement.blur();
  window.focus();
}

function startPlacePanel() {
  placeEl("pin-save").addEventListener("click", () => {
    savePin();
    leavePlacePanel();
  });
  placeEl("pin-centre").addEventListener("click", () => {
    pinAtCentre();
    leavePlacePanel();
  });
  placeEl("goto-button").addEventListener("click", () => {
    goTo();
    leavePlacePanel();
  });
  placeEl("goto").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      goTo();
    }
  });
  placeEl("cat-none").addEventListener("click", chooseNone);
  for (const id of ["cat-q", "cat-town"]) {
    placeEl(id).addEventListener("input", searchSoon);
    placeEl(id).addEventListener("keydown", searchKey);
  }
}

document.addEventListener("DOMContentLoaded", startPlacePanel);
