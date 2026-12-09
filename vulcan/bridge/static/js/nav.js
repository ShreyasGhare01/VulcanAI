// Navigation: one view at a time, chosen by the address (#memory, #memory/long-term), the
// sidebar, sub-tabs, and the collapsible sidebar. Views stay in the page when hidden, so
// switching never rebuilds them or drops what's typed.

import { $, bus, prefs } from "./core.js";

export const VIEWS = {
  overview: "Overview",
  assistant: "Assistant",
  workflows: "Workflows",
  agents: "Agents",
  memory: "Memory",
  capabilities: "Capabilities",
  monitor: "System Monitor",
  activity: "Activity",
  voice: "Voice Studio",
  settings: "Settings",
};
const ORDER = Object.keys(VIEWS);
let current = null;
const tabs = new Map(); // view -> selected tab

function tabsOf(view) {
  return document.querySelector(`[data-view="${view}"] .tabs`);
}

function selectTab(view, tab) {
  const bar = tabsOf(view);
  if (!bar) return null;
  const buttons = [...bar.querySelectorAll("[data-tab]")];
  const chosen = buttons.find((b) => b.dataset.tab === tab) || buttons[0];
  for (const b of buttons) {
    const on = b === chosen;
    b.setAttribute("aria-selected", String(on));
    b.tabIndex = on ? 0 : -1;
  }
  const section = document.querySelector(`[data-view="${view}"]`);
  for (const p of section.querySelectorAll(":scope > [data-panel]")) p.hidden = p.dataset.panel !== chosen.dataset.tab;
  tabs.set(view, chosen.dataset.tab);
  return chosen.dataset.tab;
}

export function show(view, tab = null) {
  if (!VIEWS[view]) view = "overview";
  for (const section of document.querySelectorAll("[data-view]")) section.hidden = section.dataset.view !== view;
  for (const a of document.querySelectorAll("[data-nav]")) {
    if (a.dataset.nav === view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  $("crumb").textContent = VIEWS[view];
  $("crumb-num").textContent = String(ORDER.indexOf(view) + 1).padStart(2, "0");
  document.title = view === "overview" ? "VULCAN" : `${VIEWS[view]} - VULCAN`;
  const chosenTab = selectTab(view, tab || tabs.get(view));
  current = view;
  bus.emit("view", { view, tab: chosenTab });
}

export function currentView() {
  return current;
}

export function go(view, tab = null) {
  const hash = `#${view}${tab ? `/${tab}` : ""}`;
  if (location.hash === hash) show(view, tab);
  else location.hash = hash;
}

function fromHash() {
  const [view, tab] = location.hash.replace(/^#/, "").split("/");
  show(view || "overview", tab || null);
}

window.addEventListener("hashchange", fromHash);

// Sub-tabs: click, or arrow keys inside the tab bar.
for (const bar of document.querySelectorAll(".tabs")) {
  const view = bar.closest("[data-view]").dataset.view;
  bar.addEventListener("click", (e) => {
    const b = e.target.closest("[data-tab]");
    if (b) go(view, b.dataset.tab);
  });
  bar.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const buttons = [...bar.querySelectorAll("[data-tab]")];
    const i = buttons.findIndex((b) => b.getAttribute("aria-selected") === "true");
    const next = buttons[(i + (e.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length];
    go(view, next.dataset.tab);
    next.focus();
  });
}

// Sidebar collapse (remembered in this browser).
function applySidebar() {
  const collapsed = prefs.get("sidebar") === "collapsed";
  $("app").classList.toggle("collapsed", collapsed);
  $("collapse").setAttribute("aria-label", collapsed ? "Expand the sidebar" : "Collapse the sidebar");
  $("collapse").title = collapsed ? "Expand the sidebar" : "Collapse the sidebar";
}
$("collapse").addEventListener("click", () => {
  prefs.set("sidebar", prefs.get("sidebar") === "collapsed" ? "open" : "collapsed");
});
bus.on("prefs", ({ key }) => {
  if (key === "sidebar") applySidebar();
});
applySidebar();

export function start() {
  fromHash();
}

export { ORDER };
