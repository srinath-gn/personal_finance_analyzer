"use strict";
/*
 * The pages of the desktop app. All figures come ready to show from Python
 * (window.pywebview.api, see app.py). Text from statements is only ever
 * inserted as text, never as HTML.
 */

const SPANS = { Month: "One month", Quarter: "Three months, for example January to March", Year: "January to December" };
const PAGES = ["Statements", "Insights", "Payees", "Preferences"];
const COLOURS = ["var(--slate)", "var(--accent)", "var(--purple)", "var(--accent-2)", "var(--grey)"];
const REST_COLOUR = "var(--lavender)";
const FIRST_PAYEES = 10;
const FIRST_PAYMENTS = 5;
const FIRST_LABELS = 6;
const NO_CATEGORY = "No category";
const TYPES = { fixed: "Fixed cost", flexible: "Flexible spending", neutral: "Not spending", income: "Income" };
const THEMES = {
  Lavender: ["#4f5d75", "#dbcfea", "#ef8354"],
  Navy: ["#1f3a5f", "#d6e2ef", "#5b9bd5"],
  Graphite: ["#33383f", "#e1e4e8", "#3f9c96"],
};

const app = {
  info: null,       // get_state()
  page: "Start",
  data: {},         // answer for the current page
  span: "Month",
  month: null,      // "2026-11", or null for the latest
  chart: "Donut",
  category: null,   // selected in the chart
  allPayees: false, // the chart list shows every payee
  tab: "Assign categories",
  payee: null,      // key of the selected payee
  queue: null,      // keys shown in the list of payees
  after: [],        // keys to go on with after an assignment, in this order
  saving: null,     // category being saved for the selected payee
  payments: {},     // the single payments last shown: {of, list, all}
  picking: null,    // {key, payment, picked, last, name, renamed, found} while words are picked for a payee
  changed: null,    // key of the payee whose category was changed last
  everyone: false,  // the list shows every payee, not only open ones
  adding: null,     // {name, type} while a category is created
  renaming: null,   // {name, draft}
  panel: null,      // {kind: "add" | "statement" | "delete", ...}
  progress: null,   // {done, total, name} while statements are read
  batch: null,      // {total, read, failed} of the last statements added
};

const root = document.getElementById("app");
const overlay = document.getElementById("overlay");
const toastBox = document.getElementById("toast");

// --- Small helpers

function h(tag, attributes, ...children) {
  const svg = ["svg", "path", "circle", "title", "g"].includes(tag);
  const element = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [name, value] of Object.entries(attributes || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name === "key") element.setAttribute("data-key", value);
    else if (name === "style") element.style.cssText = value;
    else if (name === "value") element.value = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}

const button = (label, kind, onclick, key, more) =>
  h("button", { type: "button", class: kind, onclick, key: key || label, ...more }, label);

const pressed = (state) => ({ "aria-pressed": state ? "true" : "false" });

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many || one + "s"}`;
}

function icon(kind) {
  const path = { check: "M3 8.5L6.5 12L13 4.5", warn: "M8 3V9M8 12V13", none: "M4 4L12 12M12 4L4 12", left: "M10 3L5 8L10 13", right: "M6 3L11 8L6 13" }[kind];
  return h("svg", { "aria-hidden": "true", width: 16, height: 16, viewBox: "0 0 16 16", fill: "none", stroke: "currentColor", "stroke-width": "2.2", "stroke-linecap": "round" }, h("path", { d: path }));
}

async function call(name, ...values) {
  let result;
  try {
    result = await window.pywebview.api[name](...values);
  } catch (error) {
    result = { error: "The app did not respond. Please close it and open it again." };
  }
  if (result && result.error) toast(result.error);
  return result || {};
}

let toastTimer = 0;

function toast(text, undo, changed) {
  clearTimeout(toastTimer);
  if (!text) return toastBox.replaceChildren();
  // The message closes on its own (problems stay a little longer), but not while the user points at it.
  const closeLater = () => {
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast(""), undo ? 6000 : 9000);
  };
  const wait = () => clearTimeout(toastTimer);
  toastBox.replaceChildren(
    h("div", { class: "toast", onmouseenter: wait, onmouseleave: closeLater, onfocusin: wait, onfocusout: closeLater }, h("span", { class: "anywhere" }, text),
      changed && button("Change category", "link", () => go("Payees", { tab: "Assign categories", payee: changed }), "toast-change"),
      undo && button("Undo", "link", undoLast),
      button("Close", "link", () => toast(""), "toast-close")));
  closeLater();
}

async function undoLast() {
  toast("");
  const result = await call("undo");
  // Return to the payee whose assignment was undone.
  if (app.page === "Payees" && app.changed) app.payee = app.changed;
  app.changed = null;
  if (!result.error) await refresh();
}

/* Run a change, then show its message with an Undo button. */
async function change(name, ...values) {
  const result = await call(name, ...values);
  if (result.error) return false;
  app.changed = name === "unassign" ? values[0] : null;
  await refresh();
  toast(result.message, true);
  return true;
}

// --- Loading and drawing

async function refresh() {
  const [info, data] = await Promise.all([call("get_state"), loadPage()]);
  if (info.error || data.error) return;
  app.info = info;
  app.data = data;
  if (!info.statements && !app.batch && app.page !== "Preferences") app.page = "Start";
  draw();
}

function loadPage() {
  if (app.page === "Statements") return call("statements");
  if (app.page === "Insights") return call("insights", app.span, app.month);
  if (app.page === "Payees") return call("payees");
  return {};
}

async function go(page, changes) {
  Object.assign(app, { panel: null, adding: null, renaming: null }, changes);
  if (page === "Payees" && app.page !== "Payees") Object.assign(app, { queue: null, everyone: false });
  if (page === "Start" && app.info.statements) page = "Statements";
  const moved = page !== app.page;
  app.page = page;
  toast("");
  await refresh();
  if (moved) {
    window.scrollTo(0, 0);
    const title = root.querySelector("h1");
    if (title) title.focus({ preventScroll: true });
  }
}

function draw() {
  const active = document.activeElement;
  const key = active && active.getAttribute("data-key");
  const selection = active && active.tagName === "INPUT" ? active.selectionStart : null;

  document.documentElement.setAttribute("data-theme", app.info.theme);
  document.body.classList.toggle("at-start", app.page === "Start");
  const page = { Start: startPage, Statements: statementsPage, Insights: insightsPage, Payees: payeesPage, Preferences: preferencesPage }[app.page];
  root.replaceChildren(...(app.page === "Start" ? [page()] : [topBar(), ...notes(), ...page().flat().filter(Boolean), footer()]));
  root.querySelectorAll("h1").forEach((title) => title.setAttribute("tabindex", "-1"));

  const opened = app.panel && !overlay.firstChild;
  overlay.replaceChildren(...(app.panel ? [panel()] : []));
  root.toggleAttribute("inert", Boolean(app.panel));

  // Keep the keyboard focus where it was, or move it into a new panel.
  if (opened) overlay.querySelector("button").focus();
  else if (key) {
    const again = document.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (again) {
      again.focus({ preventScroll: true });
      if (selection !== null && again.tagName === "INPUT") again.setSelectionRange(selection, selection);
    }
  }
}

function topBar() {
  return h("div", { class: "top pad" },
    h("div", { class: "top-inner row between" },
      h("span", { class: "brand serif" }, "Finance Analyzer"),
      h("nav", { "aria-label": "Pages" }, PAGES.map((name) =>
        button(name, "", () => go(name), `nav-${name}`, { "aria-current": app.page === name && "page" }))),
      button("Add statements", "button ghost", () => openPanel({ kind: "add" }), "add", { style: "min-height: 44px" })));
}

function notes() {
  const { example, note } = app.info;
  return [
    example && h("div", { class: "example pad row between" },
      h("span", {}, "Example data. All names and amounts are invented."),
      button("Close the example", "link", leaveExamples)),
    note && h("div", { class: "note pad", role: "alert" }, note),
  ].filter(Boolean);
}

const footer = () => h("footer", { class: "pad muted" }, "All data is stored on this computer.");

function pageHead(title, ...right) {
  return h("header", { class: "head pad row between" }, h("h1", {}, title), ...right);
}

function segments(label, names, current, pick, kind, titles) {
  return h("div", { class: `segments ${kind || ""}`, role: "group", "aria-label": label },
    names.map((name) => button(name, "", () => pick(name), `${label}-${name}`, { ...pressed(name === current), title: titles && titles[name] })));
}

// --- Adding statements

function startPage() {
  const reading = app.progress;
  const text = reading
    ? [h("h1", {}, "Reading statements"),
       h("p", { class: "anywhere", role: "status" }, `${reading.done} of ${reading.total}: ${reading.name}`),
       progressBar()]
    : [h("h1", {}, "Add your bank statements"),
       h("p", {}, "In any order and from any supported bank. The app analyses your spending by month and category."),
       h("div", { class: "drop-zone" }, h("strong", {}, "Drag PDFs or a folder here"),
         h("div", { class: "row" },
           button("Choose PDFs", "button light large", () => choose("choose_pdfs")),
           button("Choose a folder", "button ghost large", () => choose("choose_folder")))),
       button("Use example statements", "link", startExamples, "examples")];
  return h("main", { class: "start pad" },
    h("div", { class: "row between" }, h("span", { class: "brand serif" }, "Finance Analyzer"),
      h("span", { style: "color: var(--near-white)" }, "Works offline. No data is uploaded.")),
    app.info.note && h("div", { class: "note pad", role: "alert", style: "color: var(--ink); margin-top: 18px" }, app.info.note),
    h("div", { class: "start-main" }, h("div", { class: "start-text on-dark" }, text), h("div", { class: "start-picture" }, trayPicture())),
    h("div", { class: "banks" }, h("strong", {}, "Recognised automatically"), app.info.banks.map((bank) => h("span", {}, bank))));
}

function progressBar() {
  const { done, total } = app.progress;
  return h("div", { class: "progress", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": total, "aria-valuenow": done, "aria-label": "Statements read" },
    h("span", { style: `width: ${(done / total) * 100}%` }));
}

async function choose(dialog) {
  if (app.progress) return;
  const { files } = await call(dialog);
  if (files && files.length) await addOwn(files.map((file) => ({ name: file.name, add: () => call("add_file", file.token) })));
}

async function startExamples() {
  if (app.progress) return;
  const { files } = await call("start_examples");
  if (!files) return;
  Object.assign(app, { month: null, span: "Month", category: null, batch: null });
  await addAll(files.map((file) => ({ name: file.name, add: () => call("add_file", file.token) })));
}

async function leaveExamples() {
  await call("leave_examples");
  Object.assign(app, { batch: null, month: null, category: null, payee: null, queue: null });
  await go("Statements");
}

/* The user's own files never go into the example, which is deleted later. */
async function addOwn(files) {
  if (app.info.example) {
    await call("leave_examples");
    app.info = await call("get_state");
    Object.assign(app, { payee: null, queue: null, category: null });
  }
  await addAll(files);
}

/* Read the files one by one, so the progress can be shown. */
async function addAll(files) {
  if (app.progress) return;
  toast("");
  const results = [];
  app.panel = null;
  app.page = "Start";
  for (const file of files) {
    app.progress = { done: results.length + 1, total: files.length, name: file.name };
    draw();
    const result = await file.add();
    results.push(result.error ? { status: "failed", name: file.name, label: "Could not be read", text: result.error } : result);
  }
  app.progress = null;
  const failed = results.filter((result) => result.status === "failed");
  const known = results.filter((result) => result.status === "duplicate").length;
  app.batch = { total: files.length, read: files.length - failed.length, failed };
  app.month = null;
  app.page = "Statements";
  await refresh();
  window.scrollTo(0, 0);
  root.querySelector("h1").focus({ preventScroll: true });
  if (known) toast(known === 1 ? "1 statement had been added before and is counted once." : `${known} statements had been added before and are counted once.`);
}

function readAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function droppedFile(file) {
  return {
    name: file.name,
    add: async () => {
      if (file.size > app.info.max_bytes) {
        const limit = Math.floor(app.info.max_bytes / 1024 / 1024);
        return { status: "failed", name: file.name, label: "Too large", text: `${file.name} is larger than ${limit} MB and was not processed.` };
      }
      try {
        return await call("add_data", file.name, await readAsBase64(file));
      } catch (error) {
        return { error: `${file.name} could not be opened.` };
      }
    },
  };
}

/* All files below a dropped folder. */
async function filesIn(entry) {
  if (entry.isFile) return [await new Promise((resolve, reject) => entry.file(resolve, reject))];
  const reader = entry.createReader();
  const files = [];
  for (;;) { // a reader returns at most 100 entries at a time
    const entries = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!entries.length) return files;
    for (const child of entries) files.push(...(await filesIn(child)));
  }
}

async function addDropped(transfer) {
  // Both lists are only available until this function first waits.
  const entries = [...transfer.items].map((item) => item.webkitGetAsEntry && item.webkitGetAsEntry()).filter(Boolean);
  const plain = [...transfer.files];
  let files = plain;
  if (entries.some((entry) => entry.isDirectory)) {
    try {
      files = (await Promise.all(entries.map(filesIn))).flat();
    } catch (error) {
      return toast("The folder could not be opened. Please use “Choose a folder”.");
    }
  }
  const pdfs = files.filter((file) => /\.pdf$/i.test(file.name) && !/^[~.]/.test(file.name));
  if (!pdfs.length) return toast("Only PDF files can be added. No PDFs were found.");
  if (pdfs.length > 500) return toast("Please add at most 500 PDFs at once.");
  pdfs.sort((a, b) => a.name.localeCompare(b.name));
  await addOwn(pdfs.map(droppedFile));
}

// --- Statements

function statementsPage() {
  const { rows, missing, accounts, without_account: old } = app.data;
  const { batch } = app;
  const failed = batch ? batch.failed : [];
  const title = batch && failed.length ? `Statements processed: ${batch.read} of ${batch.total}` : `Statements: ${rows.length}`;
  const differing = rows.filter((row) => row.balance === "mismatch");
  const cards = [
    ...failed.map((file) => card(file.label, file.text)),
    ...missing.length ? [card(
      missing.length === 1 ? `Missing statement: ${missing[0].name}` : `Missing statements: ${missing.length}`,
      `${missing.map(missingName).join(", ")}. Please add the original PDF to complete the period.${missing.some((month) => month.account) ? " If an account had no payments in a month, nothing is missing." : ""}`,
      button(missing.length === 1 ? `Add the ${missing[0].name} PDF` : "Add statements", "button plain", () => openPanel({ kind: "add", month: missing.length === 1 ? missing[0].name : null })))] : [],
    ...old.length ? [card(`Account not known: ${plural(old.length, "statement")}`,
      `${old.slice(0, FIRST_LABELS).join(", ")}${old.length > FIRST_LABELS ? ` and ${old.length - FIRST_LABELS} more` : ""}. An earlier version of the app read these statements and did not store the account. Please add the PDFs again, so that every account is counted correctly.`,
      button("Add the PDFs again", "button plain", () => openPanel({ kind: "add" }), "add-again"))] : [],
    ...differing.map((row) => card(`${row.label}: difference of ${row.difference}`,
      "The payments do not match the closing balance. One line may have been read incorrectly.",
      button("Compare with the PDF", "button plain", () => openStatement(row.id), `compare-${row.id}`))),
  ];
  return [
    pageHead(title, rows.length > 0 && button("View insights", "button light large", () => go("Insights"))),
    h("p", { class: "drop-hint pad" }, "To add more statements, drag PDFs or a folder into this window."),
    h("main", { class: "body pad columns" },
      h("ul", {}, rows.map(statementRow), failed.map(failedRow)),
      h("div", {}, cards,
        accounts.length > 1 && h("p", { class: "small" }, `${accounts.length} accounts are added together: ${accounts.join(", ")}.`),
        h("p", { class: "muted small" }, "Your original files are not changed."))),
  ];
}

const missingName = (month) => `${month.name} ${month.year}${month.account ? ` (${month.account})` : ""}`;

const card = (title, text, action) =>
  h("section", { class: "card" }, h("h2", {}, title), h("p", { class: "anywhere" }, text), action);

function statementRow(row) {
  const state = row.not_used ? ["none", "quiet", "Not used"]
    : row.balance === "ok" ? ["check", "", "Balance matches"]
    : row.balance === "mismatch" ? ["warn", "warn", `${row.difference} to check`]
    : ["warn", "quiet", "Balance not printed"];
  return h("li", { class: "statement" },
    h("span", { class: "when" }, row.label),
    h("span", { class: "name anywhere" }, row.name,
      h("span", { class: "source muted small" }, `${row.bank}, ${plural(row.count, "payment")}`)),
    h("span", { class: `state ${state[1]}` }, icon(state[0]), state[2]),
    button("Details", "link", () => openStatement(row.id), `details-${row.id}`, { "aria-label": `Details of ${row.name}` }),
    button("Remove", "link", () => { app.batch = null; change("remove_statement", row.id); }, `remove-${row.id}`, { "aria-label": `Remove ${row.name}` }),
    row.not_used && h("span", { class: "why muted small" },
      `${row.not_used[0].toUpperCase()}${row.not_used.slice(1)}. Each day of an account is counted once.${row.no_account ? " This statement prints no account number, so the app takes it for the same account as the other statements of this bank." : ""}`));
}

function failedRow(file) {
  return h("li", { class: "statement" },
    h("span", { class: "when" }, "–"),
    h("span", { class: "name anywhere" }, file.name, h("span", { class: "source muted small" }, "Not read")),
    h("span", { class: "state long warn" }, icon("none"), file.label),
    file.details && button("Report this", "link", () => openPanel({ kind: "report", file }), `report-${file.name}`, { "aria-label": `Report ${file.name}` }),
    file.text && h("span", { class: "why muted small" }, file.text));
}

// --- Insights

function insightsPage() {
  const { view } = app.data;
  if (!view) {
    return [pageHead("No statements yet"), h("main", { class: "body pad" }, button("Add statements", "button primary", () => openPanel({ kind: "add" }), "add-first"))];
  }
  app.month = view.month;
  const step = (month) => showPeriod(app.span, month);
  return [
    h("header", { class: "head insights-head pad" },
      h("div", { class: "row between" },
        segments("Period", Object.keys(SPANS), app.span, (span) => showPeriod(span, app.month), "", SPANS),
        h("div", { class: "row", style: "gap: 8px" },
          h("button", { type: "button", class: "arrow", key: "previous", "aria-label": "Previous period", disabled: !view.previous, onclick: () => step(view.previous) }, icon("left")),
          h("span", { class: "period", "aria-live": "polite" }, view.label),
          h("button", { type: "button", class: "arrow", key: "next", "aria-label": "Next period", disabled: !view.next, onclick: () => step(view.next) }, icon("right")))),
      h("h1", { class: "large" }, view.title),
      h("p", { class: "sub" }, view.subtitle),
      view.has_data && partsBar(view),
      view.tiles.length > 0 && h("div", { style: "margin-top: 30px" },
        h("p", { style: "font-weight: 600" }, `Select a ${app.span === "Year" ? "quarter or a month" : "month"} for details. Amounts show savings.`),
        app.span === "Year"
          ? h("div", { class: "quarters" }, [0, 3, 6, 9].map((first) => quarter(view.tiles.slice(first, first + 3), first / 3 + 1)))
          : h("div", { class: "tiles" }, view.tiles.map(monthTile)))),
    view.alerts.length > 0 && h("section", { class: "alerts pad", "aria-label": "Action required" },
      h("h2", {}, "Action required"), h("div", { class: "cards" }, view.alerts.map(alertCard))),
    view.has_data
      ? h("main", { class: "body pad" }, spending(view))
      : h("main", { class: "body pad" }, button("Add statements", "button primary", () => openPanel({ kind: "add", month: view.label }), "add-missing")),
  ];
}

function showPeriod(span, month) {
  Object.assign(app, { span, month, allPayees: false });
  toast("");
  return refresh();
}

function partsBar(view) {
  const total = view.parts.reduce((sum, part) => sum + part.sum, 0);
  return [
    h("div", { class: "parts" }, view.parts.map((part) =>
      h("div", { class: "part", style: `flex: ${total ? Math.max(part.sum / total, 0.13) : 1} 1 0` },
        h("span", { class: "figure serif" }, part.amount),
        part.percent !== null && h("span", { class: "share" }, `${part.percent}%`),
        h("div", { class: "what" }, part.name)))),
    h("p", { class: "foot" },
      view.accounts.length > 1 && `Added together: ${view.accounts.join(", ")}. `,
      `Shares of income (${view.income}). Fixed costs are categories marked as fixed, standing orders and recurring direct debits. ${view.neutral}`),
  ];
}

/* Three months of the year view under a heading that opens the quarter. */
function quarter(tiles, number) {
  const open = tiles.filter((tile) => tile.state === "covered").pop();
  return h("div", { class: "quarter" },
    h("button", { type: "button", key: `quarter-${number}`, disabled: !open, "aria-label": `Open quarter ${number}, ${tiles[0].name} to ${tiles[2].name}`, onclick: () => showPeriod("Quarter", open.key) },
      `Q${number}`, open && icon("right")),
    h("div", { class: "tiles" }, tiles.map(monthTile)));
}

function monthTile(tile) {
  const label = { covered: `${tile.name}, savings ${tile.note}`, missing: `${tile.name}, missing. Add the statement`, not_due: `${tile.name}, not due yet` }[tile.state];
  const pick = tile.state === "covered" ? () => showPeriod("Month", tile.key) : () => openPanel({ kind: "add", month: tile.name });
  return h("button", { type: "button", class: `tile ${tile.state}`, key: `tile-${tile.key}`, "aria-label": label, disabled: tile.state === "not_due", onclick: pick },
    h("span", { class: "box" }, tile.state === "missing" && h("b", { "aria-hidden": "true" }, "+"),
      tile.state === "covered" && h("span", { style: `height: ${tile.spent_share}%` })),
    h("span", { class: "month" }, tile.short), h("span", { class: "value" }, tile.note));
}

function alertCard(alert) {
  const action = {
    missing: () => openPanel({ kind: "add", month: alert.name }),
    partial: () => openPanel({ kind: "add" }),
    balance: () => openStatement(alert.statement),
    disagree: () => go("Statements"),
    payees: () => go("Payees", { tab: "Assign categories", payee: null }),
  }[alert.kind];
  return h("div", { class: "alert" }, h("h3", {}, alert.title), h("p", {}, alert.text),
    button(alert.action, "button primary", action, `alert-${alert.title}`));
}

const colourOf = (category) => (category.colour === null ? REST_COLOUR : COLOURS[category.colour]);

function spending(view) {
  const { categories } = view;
  if (!categories.length) return h("p", {}, "No spending in this period.");
  const selected = categories.find((category) => category.name === app.category) || categories[0];
  const pick = (name) => { Object.assign(app, { category: name, allPayees: false, retyping: null }); draw(); };
  const payees = app.allPayees ? selected.payees : selected.payees.slice(0, FIRST_PAYEES);
  return [
    h("div", { class: "row between" }, h("h2", {}, `Spending by category: ${view.spending}`),
      segments("Chart type", ["Donut", "Bars"], app.chart, (chart) => { app.chart = chart; draw(); }, "pale")),
    h("div", { class: "chart" },
      app.chart === "Donut" && donut(categories, selected, pick),
      h("div", { class: "categories" }, categories.map((category) =>
        h("button", { type: "button", class: "category", key: `category-${category.name}`, ...pressed(category === selected), onclick: () => pick(category.name) },
          h("span", { class: "swatch", style: `background: ${colourOf(category)}` }),
          h("span", { class: "name anywhere" }, category.name, category.fixed && h("span", { class: "fixed" }, " fixed")),
          app.chart === "Bars" && h("span", { class: "bar" },
            h("span", { style: `width: ${Math.max((category.sum / categories[0].sum) * 100, 1)}%; background: ${colourOf(category)}` })),
          h("span", { class: "amount" }, category.amount),
          h("span", { class: "share" }, shareText(category.percent))))),
      h("section", { class: "detail", "aria-label": selected.name },
        h("h3", { class: "anywhere" }, selected.name),
        selected.type && typeOf(selected),
        h("p", { class: "muted small" }, "Select a payee to change the category."),
        h("ul", {}, payees.map((payee) => h("li", {},
          h("button", { type: "button", class: "payee", key: `payee-${payee.name}`, disabled: !payee.key, onclick: () => go("Payees", { tab: "Assign categories", payee: payee.key }) },
            h("span", { class: "anywhere" }, payee.name), h("span", { class: "amount" }, payee.amount))))),
        selected.payees.length > payees.length && button(`Show all ${selected.payees.length}`, "link", () => { app.allPayees = true; draw(); }, "all-payees"))),
  ];
}

/* The type of a category, which can be changed on the spot. */
function typeOf(category) {
  if (app.retyping !== category.name) {
    return h("p", { class: "kind" }, `${TYPES[category.type]} `, button("Change", "link",
      () => { app.retyping = category.name; draw(); root.querySelector("[data-key=retype]").focus(); }, "change-type", { "aria-label": `Change the type of ${category.name}` }));
  }
  return h("div", { class: "kind" },
    typeSelect(["fixed", "flexible", "neutral"], category.type, (type) => { app.retyping = null; change("set_category_type", category.name, type); }, "retype", `Type of ${category.name}`),
    button("Cancel", "link", () => { app.retyping = null; draw(); }, "cancel-type"));
}

const shareText = (percent) => (percent === 0 ? "<1%" : `${percent}%`);

function donut(categories, selected, pick) {
  const total = categories.reduce((sum, category) => sum + category.sum, 0);
  const slices = categories.filter((category) => category.colour !== null);
  const rest = categories.filter((category) => category.colour === null).reduce((sum, category) => sum + category.sum, 0);
  if (rest) slices.push({ name: "All other categories", sum: rest, colour: null });
  let start = 0;
  return h("div", { class: "donut" },
    h("svg", { viewBox: "0 0 42 42", role: "img", "aria-label": "Donut chart of spending by category. The list beside it has the same figures." },
      slices.map((slice) => {
        const share = (slice.sum / total) * 100;
        const gap = slices.length > 1 ? Math.min(0.6, share / 3) : 0;
        const circle = h("circle", {
          cx: 21, cy: 21, r: 15.9155, fill: "none", "stroke-width": 8, style: `stroke: ${colourOf(slice)}`,
          "stroke-dasharray": `${share - gap} ${100 - share + gap}`, "stroke-dashoffset": -start,
          onclick: slice.colour !== null && (() => pick(slice.name)),
        }, h("title", {}, `${slice.name}: ${shareText(Math.round(share))}`));
        start += share;
        return circle;
      })),
    h("div", { class: "middle" }, h("span", { class: "serif" }, shareText(selected.percent)), h("span", { class: "small" }, selected.name)));
}

// --- Payees and categories

function payeesPage() {
  const { payees } = app.data;
  const open = payees.filter((payee) => payee.open);
  const title = app.tab === "Categories" ? "Your categories" : open.length ? `Payees without a category: ${open.length}` : "All payees have a category";
  return [
    pageHead(title, segments("View", ["Assign categories", "Categories"], app.tab, (tab) => { Object.assign(app, { tab, adding: null, renaming: null }); draw(); })),
    app.tab === "Categories" ? categoriesTab() : assignTab(),
  ];
}

function assignTab() {
  const { payees } = app.data;
  // A payee stays in the list after it was assigned, so it can be corrected.
  if (!app.queue) app.queue = payees.filter((payee) => payee.open).map((payee) => payee.key);
  if (app.payee && !app.queue.includes(app.payee)) app.queue = [app.payee, ...app.queue];
  const listed = payees.filter((payee) => app.everyone || payee.open || payee.broad || app.queue.includes(payee.key));
  const byKey = (key) => payees.find((payee) => payee.key === key);
  // After an assignment, go on down the list. Skipped payees come last.
  const current = byKey(app.payee) || app.after.map(byKey).find((payee) => payee && payee.open) ||
    listed.find((payee) => payee.open) || byKey(app.changed) || listed[0];
  app.payee = current ? current.key : null;
  const toggle = button(app.everyone ? "Show payees without a category" : `Show all ${payees.length} payees`, "link",
    () => { app.everyone = !app.everyone; if (!app.everyone) app.queue = null; app.payee = null; draw(); }, "everyone");
  return h("main", { class: "split" },
    h("aside", { class: "queue", "aria-label": "Payees" },
      listed.map((payee) => h("button", { type: "button", class: "queue-item", key: `queue-${payee.key}`, ...pressed(payee === current), onclick: () => { app.payee = payee.key; app.adding = null; toast(""); draw(); } },
        h("span", { class: "line" }, h("span", { class: "anywhere" }, payee.name), h("span", { class: "amount" }, payee.amount)),
        h("span", { class: "state" }, payee.category, payee.direction === "income" && ", money received",
          !payee.open && h("span", { class: "change" }, "Change")))),
      payees.length > 0 && toggle),
    h("section", { class: "assign" }, current ? assignForm(current, listed.map((payee) => payee.key)) : h("p", {}, "Every payee has a category. Select “Show all payees” to change one.")));
}

function assignForm(payee, shown) {
  const { categories, payees, own_account: ownAccount } = app.data;
  const fitting = categories.filter((category) => category.name !== ownAccount &&
    (category.direction === "any" || category.direction === payee.direction));
  if (app.picking && app.picking.key !== payee.key) app.picking = null;
  const { picking } = app;
  const assign = async (category, type) => {
    if (app.saving) return;
    // Show the choice at once; saving it takes a moment.
    const draft = app.adding;
    Object.assign(app, { saving: category, adding: null });
    toast("");
    draw();
    const result = picking
      ? await call("assign_words", payee.key, pickedWords(picking), picking.name, category, type)
      : await call("assign", payee.key, category, type);
    app.saving = null;
    if (result.error) { app.adding = draft; return draw(); }
    if (picking) {
      // Stay with the payee while other payments are left under its name.
      const left = payee.count > picking.found.count - picking.found.others.reduce((sum, other) => sum + other.count, 0);
      Object.assign(app, { picking: null, payee: left ? payee.key : result.key, changed: payee.key, queue: [...app.queue, result.key] });
      await refresh();
      return toast(result.message, true);
    }
    const place = shown.indexOf(payee.key);
    Object.assign(app, { payee: null, changed: payee.key, after: [...shown.slice(place + 1), ...shown.slice(0, place)] });
    await refresh();
    toast(result.message, true, app.payee !== payee.key && payee.key);
    const selected = root.querySelector(".queue-item[aria-pressed=true]");
    if (selected) selected.scrollIntoView({ block: "nearest" });
  };
  return [
    h("h2", {}, `${payee.open ? "Assign a category" : "Change the category"}: ${payee.name}`),
    h("div", { class: "facts" },
      h("p", {}, `${plural(payee.count, "payment")} ${payee.direction === "income" ? "received" : "made"}, ${payee.amount} in total.`),
      !payee.open && h("div", { class: "row" }, h("p", {}, "Current category: ", h("strong", {}, payee.category)),
        payee.assigned && button(payee.chosen ? "Remove the words and the category" : "Remove this category", "link", () => change("unassign", payee.key), "unassign")),
      payee.broad && h("div", {}, h("p", {}, `This category comes from your earlier choice for all “${payee.broad}” payments. You can choose another one for this payee, or remove the earlier choice.`),
        button(`Remove the choice for all “${payee.broad}” payments`, "link", () => change("unassign", payee.key), "unassign")),
      payee.chosen && h("p", {}, `You have selected the words ${payee.key.split("|")[1].split(" + ").map((words) => `“${words}”`).join(" and ")} for these payments.`),
      !picking && h("p", { class: "small" }, "Wrong name, or payments that need different categories? ", button("Change the payee", "link", () => { app.picking = { key: payee.key, payment: 0, picked: new Set(), last: null, name: "", renamed: false, found: null }; app.adding = null; toast(""); draw(); }, "change-payee")),
      payee.unclear && h("p", {}, "The statement does not say who received this money. The category applies only to payments with this reference.")),
    picking ? wordsForm(payee) : paymentList(payee),
    picking && !(picking.found && picking.found.count) ? [] : categoryChoice(),
  ];

  function categoryChoice() {
    const name = picking ? picking.name || picking.found.name : payee.name;
    return [
      h("p", { class: "saving", role: "status" }, app.saving && `Saving “${app.saving}” for ${name} …`),
      app.adding && categoryForm("Create and assign", (category, type) => assign(category, type), payee.direction),
      h("h3", {}, payee.direction === "income" ? "Categories for money received" : "Categories for spending"),
      payee.direction === "income" && h("p", { class: "direction" },
        `This is money you received from ${name}, so the spending categories are not offered.${payees.some((other) => other.direction === "expense" && other.name === payee.name) ? " Your payments to this payee are listed separately." : ""}`),
      h("div", { class: "chips" },
        fitting.map((category) => button(category.name, "button", () => assign(category.name), `chip-${category.name}`,
          { ...pressed(category.name === (app.saving || payee.category)), "aria-disabled": app.saving ? "true" : null })),
        !app.adding && button("New category", "button dashed", () => startAdding(payee.direction))),
      categories.some((category) => category.name === ownAccount) && h("div", { style: "margin-top: 14px" },
        button("Own account, not spending", "link", () => assign(ownAccount))),
      picking
        ? h("p", { class: "hint" }, "Select a category to save. The name and the category apply to all past and future payments with these words. They are stored in your private categories on this computer.")
        : !payee.unclear && h("p", { class: "hint" }, `The category applies to all past and future payments ${payee.direction === "income" ? "from" : "to"} ${payee.name}. It is stored in your private categories on this computer.`),
    ];
  }
}

// --- Words that identify payments, picked from one of them

const wordsOf = (text) => text.split(/\s+/).filter(Boolean);
const isWord = (text) => /[\p{L}\p{N}]/u.test(text);
const ADD_KEY = /^Mac/.test(navigator.platform) ? "Cmd" : "Ctrl";

/* The selected words. Words next to each other are one item of the list. */
function pickedWords({ text, picked }) {
  const groups = [];
  let open = false;
  wordsOf(text).forEach((word, index) => {
    if (!isWord(word)) return; // a dash or slash between two words
    if (!picked.has(index)) open = false;
    else if (open) groups[groups.length - 1] += ` ${word}`;
    else { groups.push(word); open = true; }
  });
  return groups;
}

/* A click selects one word. Ctrl or Cmd adds or removes it, Shift adds all words up to it. */
async function pickWord(index, event) {
  const { picking } = app;
  const { picked, last } = picking;
  if (event.shiftKey && last !== null) {
    wordsOf(picking.text).forEach((word, i) => {
      if (isWord(word) && i >= Math.min(last, index) && i <= Math.max(last, index)) picked.add(i);
    });
  } else if (event.ctrlKey || event.metaKey) {
    if (!picked.delete(index)) picked.add(index);
  } else {
    picked.clear();
    picked.add(index);
  }
  picking.last = picked.has(index) ? index : picked.size ? Math.max(...picked) : null;
  picking.found = null;
  app.adding = null;
  draw();
  if (!picked.size) return;
  const words = pickedWords(picking);
  const found = await call("find_payments", picking.key, words);
  if (app.picking !== picking || pickedWords(picking).join("|") !== words.join("|") || found.error) return;
  picking.found = found;
  if (!picking.renamed) picking.name = found.name;
  draw();
}

function wordsForm(payee) {
  const { picking } = app;
  const list = loadPayments(payee);
  if (!list) return h("p", { class: "muted small" }, "Loading the payments …");
  // Payments with the same text offer the same words.
  const payments = list.filter((payment, index) => list.findIndex((other) => other.text === payment.text) === index);
  picking.text = payments[picking.payment].text;
  const select = payments.length > 1 && h("select", { key: "pick-payment", onchange: (event) => { Object.assign(picking, { payment: Number(event.target.value), picked: new Set(), last: null, found: null }); draw(); } },
    payments.map((payment, index) => h("option", { value: index }, `${payment.date}, ${payment.amount}, ${payment.text}`)));
  if (select) select.value = picking.payment;
  const { found } = picking;
  return h("div", { class: "words" },
    h("div", { class: "row between" }, h("h3", {}, "Select the words that identify these payments"),
      button("Cancel", "link", () => { app.picking = null; draw(); }, "cancel-words")),
    h("p", {}, "Choose words that every payment of this kind contains, for example its purpose. Avoid dates and invoice numbers, because they change."),
    h("p", {}, "Click a word to select it. Hold ", h("strong", {}, ADD_KEY), " and click to add or remove a word. Hold ", h("strong", {}, "Shift"), " and click to add all words in between."),
    select && h("label", {}, h("span", { class: "label" }, "Payment"), select),
    h("div", { class: "pick", role: "group", "aria-label": "Words of the payment" }, wordsOf(picking.text).map((word, index) => isWord(word)
      ? button(word, "word", (event) => pickWord(index, event), `word-${index}`, pressed(picking.picked.has(index)))
      : h("span", { class: "muted" }, word))),
    h("div", { role: "status" }, found && (found.count
      ? h("p", {}, h("strong", {}, `${plural(found.count, "payment")} found, ${found.amount} in total`))
      : h("p", { class: "warn" }, "No payment can be identified by these words. Please select others."))),
    found && found.others.length > 0 && h("p", { class: "warn" },
      `This includes payments of other payees: ${found.others.slice(0, FIRST_PAYMENTS).map((other) => `${other.name} (${other.count})`).join(", ")}${found.others.length > FIRST_PAYMENTS ? " and more" : ""}. Select more words if they do not belong here.`),
    found && found.count > 0 && [
      paymentRows(found.payments.slice(0, FIRST_PAYMENTS), "Payments found"),
      found.count > FIRST_PAYMENTS && h("p", { class: "muted small" }, `And ${found.count - FIRST_PAYMENTS} more.`),
      h("label", { class: "payee-name" }, h("span", { class: "label" }, "Name shown in the app"),
        h("input", { type: "text", key: "payee-name", maxlength: 60, value: picking.name, oninput: (event) => { picking.name = event.target.value; picking.renamed = true; } })),
    ]);
}

const paymentRows = (list, label) => h("ul", { "aria-label": label }, list.map((payment) => h("li", { class: "payment" },
  h("span", { class: "muted" }, payment.date), h("span", { class: "anywhere" }, payment.text), h("span", { class: "amount" }, payment.amount))));

/* The single payments of a payee, or null while they are loaded. */
function loadPayments(payee) {
  const of = `${payee.key} ${payee.count} ${payee.amount}`;
  if (app.payments.of !== of) {
    app.payments = { of, list: null, all: false };
    call("payee_payments", payee.key).then((result) => {
      if (app.payments.of !== of || !result.payments) return;
      app.payments.list = result.payments;
      if (app.page === "Payees") draw();
    });
  }
  return app.payments.list;
}

function paymentList(payee) {
  const list = loadPayments(payee);
  const { all } = app.payments;
  if (!list) return h("p", { class: "muted small" }, "Loading the payments …");
  return h("div", { class: "single" },
    paymentRows(all ? list : list.slice(0, FIRST_PAYMENTS), `Payments: ${payee.name}`),
    !all && list.length > FIRST_PAYMENTS && button(`Show all ${list.length} payments`, "link", () => { app.payments.all = true; draw(); }, "all-payments"));
}

function startAdding(direction) {
  app.adding = { name: "", type: direction === "income" ? "income" : "flexible" };
  toast("");
  draw();
  root.querySelector("[data-key=new-name]").focus();
}

function categoryForm(label, create, direction) {
  const types = direction === "income" ? ["income", "neutral"] : direction === "expense" ? ["flexible", "fixed", "neutral"] : ["flexible", "fixed", "income", "neutral"];
  const submit = () => create(app.adding.name, app.adding.type);
  return h("div", { class: "new-category" }, h("h3", {}, "New category"),
    h("div", { class: "fields" },
      h("label", {}, h("span", { class: "label" }, "Name"),
        h("input", { type: "text", key: "new-name", maxlength: 40, placeholder: "For example, Pets", value: app.adding.name,
          oninput: (event) => { app.adding.name = event.target.value; }, onkeydown: (event) => { if (event.key === "Enter") submit(); } })),
      h("label", {}, h("span", { class: "label" }, "Type"), typeSelect(types, app.adding.type, (type) => { app.adding.type = type; }, "new-type")),
      button(label, "button primary", submit, "create"),
      button("Cancel", "link", () => { app.adding = null; draw(); }, "cancel-new")));
}

function typeSelect(types, current, pick, key, label) {
  const select = h("select", { key, "aria-label": label, onchange: (event) => pick(event.target.value) },
    types.map((type) => h("option", { value: type }, TYPES[type])));
  select.value = current;
  return select;
}

function categoriesTab() {
  const { categories, year } = app.data;
  return h("main", { class: "body pad" },
    app.adding
      ? categoryForm("Create", async (name, type) => {
          const draft = app.adding;
          app.adding = null;
          if (!(await change("create_category", name, type))) { app.adding = draft; draw(); }
        })
      : button("New category", "button primary", () => startAdding()),
    categories.map(categoryRow),
    h("p", { class: "muted", style: "margin-top: 20px" },
      `Renaming a category updates all months.${year ? ` The amounts are for ${year}.` : ""}`));
}

function categoryRow(category) {
  const { name, payees } = category;
  const editing = app.renaming && app.renaming.name === name;
  const save = async () => {
    const { draft } = app.renaming;
    app.renaming = null;
    if (!(await change("rename_category", name, draft))) { app.renaming = { name, draft }; draw(); }
  };
  const open = app.opened === name;
  const listed = open ? payees : payees.slice(0, 6);
  // Each name leads to its categories, so a wrong one can be corrected.
  const who = payees.length ? [
    listed.map((payee) => payee.key
      ? button(payee.name, "link", () => { app.tab = "Assign categories"; app.payee = payee.key; draw(); window.scrollTo(0, 0); }, `of-${name}-${payee.key}`, { title: "Change the category" })
      : h("span", {}, payee.name)),
    payees.length > listed.length && button(`Show all ${payees.length}`, "link", () => { app.opened = name; draw(); }, `more-${name}`),
  ] : "No payees yet";
  return h("div", { class: "category-row" },
    editing
      ? h("div", { class: "who fields", style: "margin: 0" },
          h("label", {}, h("span", { class: "label" }, "Category name"),
            h("input", { type: "text", key: "rename", maxlength: 40, value: app.renaming.draft,
              oninput: (event) => { app.renaming.draft = event.target.value; }, onkeydown: (event) => { if (event.key === "Enter") save(); } })),
          button("Save", "button primary", save), button("Cancel", "link", () => { app.renaming = null; draw(); }, "cancel-rename"))
      : h("div", { class: "who" }, h("b", { class: "anywhere" }, name), h("span", { class: "payees muted small anywhere" }, who)),
    h("span", { class: "amount" }, category.amount),
    h("span", { class: "type" }, typeSelect(category.direction === "income" ? ["income", "neutral"] : ["fixed", "flexible", "neutral"],
      category.type, (type) => change("set_category_type", name, type), `type-${name}`, `Type of ${name}`)),
    h("span", { class: "actions" },
      button("Rename", "link", () => { app.renaming = { name, draft: name }; toast(""); draw(); root.querySelector("[data-key=rename]").select(); }, `rename-${name}`, { "aria-label": `Rename ${name}` }),
      category.own && button("Delete", "link", () => change("delete_category", name), `delete-${name}`, { "aria-label": `Delete ${name}` })));
}

// --- Preferences

function preferencesPage() {
  const { info } = app;
  return [
    pageHead("Preferences"),
    h("main", { class: "body pad sections" },
      h("section", {}, h("h2", {}, "Colours"),
        h("div", { class: "themes" }, Object.entries(THEMES).map(([name, colours]) =>
          h("button", { type: "button", class: "theme", key: `theme-${name}`, ...pressed(info.theme === name), onclick: async () => { await call("set_theme", name); await refresh(); } },
            h("span", { class: "colours", "aria-hidden": "true" }, colours.map((colour) => h("span", { style: `background: ${colour}` }))),
            h("span", { class: "title" }, h("span", {}, name), h("span", {}, info.theme === name && "Selected")))))),
      h("section", {}, h("h2", {}, "Your data"),
        h("p", {}, "The payments read from your statements are stored on this computer without encryption, in the folder below. Your PDFs are neither copied nor changed."),
        h("p", { class: "muted" }, `Statements: ${info.folder}`, h("br"), `Categories: ${info.rules_file}`),
        h("div", { class: "row" },
          button("Open the folder", "button", () => call("open_data_folder")),
          info.statements > 0 && !info.example && button("Delete all statements", "button", () => openPanel({ kind: "delete" })))),
      h("section", {}, h("h2", {}, "About"), h("p", {}, `Finance Analyzer, version ${info.version}`))),
  ];
}

// --- Side panels

async function openPanel(content) {
  toast("");
  app.opener = document.activeElement && document.activeElement.getAttribute("data-key");
  if (content.kind === "add") content.statements = await call("statements");
  if (content.statements && content.statements.error) return;
  app.panel = content;
  draw();
}

async function openStatement(id) {
  const detail = await call("statement_detail", id);
  if (!detail.error) openPanel({ kind: "statement", detail });
}

function closePanel() {
  app.panel = null;
  draw();
  const opener = app.opener && document.querySelector(`[data-key="${CSS.escape(app.opener)}"]`);
  if (opener) opener.focus();
}

function panel() {
  const [title, content] = { add: addPanel, statement: statementPanel, report: reportPanel, delete: deletePanel }[app.panel.kind]();
  return h("div", { class: "shade", onclick: (event) => { if (event.target === event.currentTarget) closePanel(); } },
    h("div", { class: "panel", role: "dialog", "aria-modal": "true", "aria-label": title },
      h("div", { class: "row between", style: "flex-wrap: nowrap" }, h("h2", {}, title), button("Close", "link", closePanel, "panel-close")), content));
}

function addPanel() {
  const { month, statements } = app.panel;
  const used = statements.rows.filter((row) => !row.not_used);
  return [month ? `Add the ${month} statement` : "Add statements", [
    h("div", { class: "drop-zone" }, h("strong", {}, "Drag PDFs or a folder here"),
      h("div", { class: "row", style: "justify-content: center" },
        button("Choose PDFs", "button primary", () => choose("choose_pdfs"), "panel-pdfs"),
        button("Choose a folder", "button", () => choose("choose_folder"), "panel-folder"))),
    h("h3", {}, "Available statements"),
    h("ul", {}, h("li", {}, used.length ? [...new Set(used.map((row) => row.label))].join(", ") : "None yet"),
      statements.missing.length > 0 && h("li", {}, h("strong", {}, "Missing"), h("br"),
        statements.missing.map(missingName).join(", "))),
    h("p", { class: "muted small" }, "Add the statements of all your accounts. A statement that is added twice is counted once."),
  ]];
}

function statementPanel() {
  const { detail } = app.panel;
  const sum = (label, amount) => amount !== null && [h("span", {}, label), h("span", { class: "amount" }, amount)];
  return [detail.name, [
    detail.balance === "mismatch" && h("p", {}, `The payments below do not match the closing balance. Please compare them with the PDF. The difference is ${detail.difference}.`),
    detail.balance === "unknown" && h("p", {}, "The statement prints no balances that could be compared, so please check the payments below."),
    h("div", { class: "sums" }, sum("Opening balance", detail.opening), sum("Sum of the payments", detail.total),
      sum("Closing balance", detail.closing), sum("Difference", detail.difference)),
    h("div", { class: "row", style: "margin-top: 22px" },
      detail.can_open && button("Open the PDF", "button primary", () => call("open_statement", detail.id)),
      detail.report && button("Report this", "button", () => openPanel({ kind: "report", file: { name: detail.name, details: detail.report } }), "report-mismatch"),
      button("Remove this statement", "button", async () => { app.panel = null; app.batch = null; await change("remove_statement", detail.id); }, "remove")),
    !detail.can_open && h("p", { class: "muted small" }, "The app does not keep a copy of the PDF. Please open it from your own folder."),
    h("h3", {}, plural(detail.payments.length, "payment")),
    h("ul", {}, detail.payments.map((payment) => h("li", { class: "payment" },
      h("span", { class: "muted" }, payment.date), h("span", { class: "anywhere" }, payment.text), h("span", { class: "amount" }, payment.amount)))),
  ]];
}

/* What the app saw in a PDF it could not read correctly, for the user to pass on. */
function reportPanel() {
  const { file } = app.panel;
  const text = h("textarea", { readonly: true, rows: 16, "aria-label": "Description of the PDF" });
  text.value = file.details;
  const copy = async () => {
    text.select();
    try {
      await navigator.clipboard.writeText(file.details);
    } catch (error) {
      document.execCommand("copy");
    }
    toast("The description has been copied.");
  };
  return ["Report a problem with a PDF", [
    h("p", {}, "This text describes the layout of the PDF. Every digit is replaced by 0 and every letter by x, except for words of the form itself, such as “Buchung”. The list of fonts shows which characters occur, but not where. Please check the text before you share it. The app sends nothing."),
    text,
    h("div", { class: "row", style: "margin-top: 18px" }, button("Copy the text", "button primary", copy, "copy-report")),
  ]];
}

function deletePanel() {
  return ["Delete all statements", [
    h("p", {}, `The payments of ${plural(app.info.statements, "statement")} will be deleted from the app. This cannot be undone. Your PDFs and your categories are kept.`),
    h("div", { class: "row", style: "margin-top: 24px" },
      button("Delete all statements", "button primary", async () => {
        const result = await call("delete_statements");
        if (result.error) return;
        Object.assign(app, { panel: null, batch: null, month: null, page: "Start" });
        await refresh();
        toast(result.message);
      }, "confirm-delete"),
      button("Cancel", "link", closePanel, "cancel-delete")),
  ]];
}

// --- Picture on the start page

function trayPicture() {
  const picture = h("div", {});
  picture.innerHTML = TRAY; // fixed drawing below, no data in it
  return picture.firstElementChild;
}

const TRAY = `<svg viewBox="0 0 600 560" role="img" aria-label="Three bank statement pages dropping into a tray" style="display: block; width: 100%; height: auto; font-family: inherit">
<g transform="translate(40 96) rotate(-13)"><path d="M10 14H310V424H10Z" style="fill: var(--dark)" opacity=".45"></path><path d="M0 0H262L300 38V410H0Z" fill="#fff"></path><path d="M262 0V38H300Z" style="fill: var(--lavender)"></path><text x="26" y="46" font-size="17" font-weight="700" fill="#0f1015">Commerzbank</text><text x="26" y="70" font-size="13" fill="#585a5e">Kontoauszug Mai 2026</text><path d="M26 90H274" stroke="#0f1015" stroke-width="1.5"></path><rect x="26" y="109" width="140" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="118" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-63,00</text><rect x="26" y="143" width="78" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="152" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-42,18</text><rect x="26" y="177" width="110" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="186" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-96,00</text><rect x="26" y="211" width="66" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="220" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-13,99</text><rect x="26" y="245" width="126" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="254" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+259,00</text><rect x="26" y="279" width="88" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="288" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-28,40</text><rect x="26" y="313" width="120" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="322" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-1.180,00</text><rect x="26" y="347" width="92" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="356" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+3.180,00</text></g><g transform="translate(278 28) rotate(9)"><path d="M10 14H310V424H10Z" style="fill: var(--dark)" opacity=".45"></path><path d="M0 0H262L300 38V410H0Z" fill="#fff"></path><path d="M262 0V38H300Z" style="fill: var(--lavender)"></path><text x="26" y="46" font-size="17" font-weight="700" fill="#0f1015">ING</text><text x="26" y="70" font-size="13" fill="#585a5e">Kontoauszug Oktober 2026</text><path d="M26 90H274" stroke="#0f1015" stroke-width="1.5"></path><rect x="26" y="109" width="78" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="118" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-42,18</text><rect x="26" y="143" width="110" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="152" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-96,00</text><rect x="26" y="177" width="66" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="186" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-13,99</text><rect x="26" y="211" width="126" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="220" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+259,00</text><rect x="26" y="245" width="88" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="254" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-28,40</text><rect x="26" y="279" width="120" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="288" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-1.180,00</text><rect x="26" y="313" width="92" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="322" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+3.180,00</text><rect x="26" y="347" width="140" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="356" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-63,00</text></g><g transform="translate(150 58) rotate(-2)"><path d="M10 14H310V424H10Z" style="fill: var(--dark)" opacity=".45"></path><path d="M0 0H262L300 38V410H0Z" fill="#fff"></path><path d="M262 0V38H300Z" style="fill: var(--lavender)"></path><text x="26" y="46" font-size="17" font-weight="700" fill="#0f1015">ING</text><text x="26" y="70" font-size="13" fill="#585a5e">Kontoauszug November 2026</text><path d="M26 90H274" stroke="#0f1015" stroke-width="1.5"></path><rect x="26" y="109" width="120" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="118" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-1.180,00</text><rect x="26" y="143" width="92" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="152" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+3.180,00</text><rect x="26" y="177" width="140" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="186" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-63,00</text><rect x="26" y="211" width="78" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="220" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-42,18</text><rect x="26" y="245" width="110" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="254" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-96,00</text><rect x="26" y="279" width="66" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="288" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-13,99</text><rect x="26" y="313" width="126" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="322" text-anchor="end" font-size="14" font-weight="600" style="fill: var(--slate)">+259,00</text><rect x="26" y="347" width="88" height="8" rx="2" fill="#c9cdd6"></rect><text x="274" y="356" text-anchor="end" font-size="14" font-weight="600" fill="#a5431a">-28,40</text></g>
<path d="M0 410H600V548Q600 560 588 560H12Q0 560 0 548Z" style="fill: var(--accent)"></path><path d="M0 410H600V426H0Z" style="fill: var(--accent-light)"></path><path d="M215 470H385Q392 470 392 477V485Q392 492 385 492H215Q208 492 208 485V477Q208 470 215 470Z" style="fill: var(--accent-dark)"></path></svg>`;

// --- Keyboard, drag and drop, start

document.addEventListener("keydown", (event) => {
  if (!app.panel) return;
  if (event.key === "Escape") return closePanel();
  if (event.key !== "Tab") return;
  // Older system browsers ignore "inert", so keep the focus in the panel.
  const items = [...overlay.querySelectorAll("button:not(:disabled), input, select")];
  const edge = event.shiftKey ? items[0] : items[items.length - 1];
  if (document.activeElement === edge || !overlay.contains(document.activeElement)) {
    event.preventDefault();
    (event.shiftKey ? items[items.length - 1] : items[0]).focus();
  }
});

const hasFiles = (event) => event.dataTransfer && [...event.dataTransfer.types].includes("Files");
let dragTimer = 0;

window.addEventListener("dragover", (event) => {
  event.preventDefault();
  if (!hasFiles(event) || app.progress) return;
  event.dataTransfer.dropEffect = "copy";
  document.body.classList.add("dragging");
  // "dragleave" also fires between elements, so wait for the drag to stop.
  clearTimeout(dragTimer);
  dragTimer = setTimeout(() => document.body.classList.remove("dragging"), 250);
});

window.addEventListener("drop", (event) => {
  event.preventDefault(); // otherwise the window would open the PDF itself
  document.body.classList.remove("dragging");
  if (hasFiles(event) && app.info && !app.progress) addDropped(event.dataTransfer);
});

async function start() {
  const info = await call("get_state");
  if (info.error) return;
  app.info = info;
  app.page = info.statements ? "Insights" : "Start";
  await refresh();
}

if (window.pywebview && window.pywebview.api && window.pywebview.api.get_state) start();
else window.addEventListener("pywebviewready", start);
