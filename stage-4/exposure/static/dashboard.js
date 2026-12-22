"use strict";

const byId = (id) => document.getElementById(id);
const testid = (name) => document.querySelector(`[data-testid="${name}"]`);

const tokenInput = byId("token");
const ecosystem = byId("ecosystem");
const fleet = byId("fleet");
const rows = byId("rows");

const SUMMARY_FIELDS = ["day", "open_exposures", "overdue", "exploited_open", "risk"];

let token = null;       // the token of the current session; null until Open, or after a refusal
let latest = 0;         // number of the newest load; replies to older ones are ignored
let inFlight = null;

// Integers can exceed what a JavaScript number holds, so every number is read as its digits.
function parseExact(text) {
  const quoted = text.replace(
    /("(?:[^"\\]|\\.)*")|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g,
    (match, string) => string ?? `"${match}"`);
  return JSON.parse(quoted);
}

async function read(path, bearer, signal) {
  const reply = await fetch(path, {
    headers: { Authorization: `Bearer ${bearer}` }, cache: "no-store", signal });
  return { status: reply.status, body: reply.ok ? parseExact(await reply.text()) : null };
}

function say(id, message) {
  const element = byId(id);
  element.textContent = message;
  element.hidden = !message;
}

function clearFleet() {
  fleet.hidden = true;
  for (const field of SUMMARY_FIELDS) testid(`summary-${field.replaceAll("_", "-")}`).textContent = "";
  clearRows();
}

function clearRows() {
  rows.replaceChildren();
  say("empty", "");
  byId("more").hidden = true;
}

function cell(label, value, testId, kind, note) {
  const element = document.createElement("span");
  element.setAttribute("role", "cell");
  element.dataset.label = label;
  const content = document.createElement("span");
  content.textContent = value;
  if (testId) content.dataset.testid = testId;
  if (kind) content.className = kind;
  element.append(content);
  if (note) {
    const small = document.createElement("small");
    small.className = "note-inline";
    small.textContent = note;
    element.append(small);
  }
  return element;
}

function exposureRow(exposure) {
  const id = `exposure-${exposure.deployment_id}/${exposure.advisory_id}`;
  const state = exposure.exploited ? "exploited" : exposure.overdue ? "overdue" : "open";
  const row = document.createElement("div");
  row.className = "row";
  row.setAttribute("role", "row");
  row.dataset.testid = id;
  row.append(
    cell("Deployment", exposure.deployment_id),
    cell("Advisory", exposure.advisory_id),
    cell("Package", `${exposure.ecosystem} ${exposure.package}`, `${id}-package`),
    cell("Via", exposure.via.join(", ") || "none", null,
         exposure.via.length ? null : "none"),
    cell("Version", exposure.version, `${id}-version`),
    cell("Fix by day", exposure.fix_by, `${id}-due`),
    cell("State", state, `${id}-state`, `badge ${state}`,
         exposure.accepted_until === null ? null : `accepted until day ${exposure.accepted_until}`));
  return row;
}

function show(summary, list, chosen) {
  for (const field of SUMMARY_FIELDS) {
    testid(`summary-${field.replaceAll("_", "-")}`).textContent = summary[field];
  }
  rows.replaceChildren(...list.exposures.map(exposureRow));
  say("empty", list.exposures.length ? ""
    : chosen ? `No open exposures in ${chosen}.` : "No open exposures. Nothing needs patching.");
  byId("more").hidden = !list.has_more;
  fleet.hidden = false;
}

function refuse() {
  token = null;
  clearFleet();
  say("status", "");
  say("error", "That token is not the ops token. Check it and press Open again.");
}

async function load() {
  const number = ++latest;
  inFlight?.abort();
  inFlight = new AbortController();
  const { signal } = inFlight;
  const chosen = ecosystem.value;
  const filter = chosen ? `&ecosystem=${encodeURIComponent(chosen)}` : "";

  say("error", "");
  say("problem", "");
  say("status", "Loading the fleet…");
  fleet.classList.add("loading");
  fleet.setAttribute("aria-busy", "true");

  let summary, list, failure;
  try {
    // A header can only carry Latin-1, so no other text can be the ops token.
    if (/[^\u0020-\u00ff]/.test(token)) return refuse();
    [summary, list] = await Promise.all([
      read("/summary", token, signal),
      read(`/exposures?limit=50${filter}`, token, signal)]);
  } catch (error) {
    failure = error;
  } finally {
    if (number === latest) {
      fleet.classList.remove("loading");
      fleet.removeAttribute("aria-busy");
    }
  }
  if (number !== latest) return;

  // /summary is open to ops only, so it decides whether the token is the ops token.
  if (summary && [401, 403].includes(summary.status)) return refuse();
  say("status", "");
  if (failure || summary.status !== 200 || list.status !== 200) {
    say("problem", fleet.hidden
      ? "Could not read the fleet. Press Refresh to try again."
      : "Could not refresh: what is shown may be out of date. Press Refresh to try again.");
    return;
  }
  show(summary.body, list.body, chosen);
}

byId("open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  token = tokenInput.value;
  clearFleet();
  load();
});

byId("refresh").addEventListener("click", () => {
  if (token === null) say("status", "Open the fleet with the ops token first.");
  else load();
});

ecosystem.addEventListener("change", () => {
  if (token === null) return;
  clearRows();        // never show one ecosystem's rows under another's name
  load();
});
