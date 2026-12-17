// Command palette (Ctrl+K): jump to any module or tab, find a skill, workflow, agent or saved
// chat, and run the commands the HUD already supports. It runs nothing the HUD couldn't
// already do with a click.

import { $, bus, el, store } from "./core.js";
import { VIEWS, go } from "./nav.js";
import { openConversation } from "./views/assistant.js";

const ui = { box: $("palette"), input: $("palette-input"), list: $("palette-list") };
let items = [];
let active = 0;
let lastFocus = null;
let conversations = [];
let agents = [];

const TABS = {
  memory: [["long-term", "Long-term memory"], ["conversations", "Conversations"], ["vault", "Knowledge vault"], ["diagnostics", "Memory diagnostics"]],
  capabilities: [["approvals", "Approval center"]],
  monitor: [["model", "Model monitor"], ["resources", "Resources"], ["diagnostics", "Diagnostics"]],
  agents: [["delegation", "Delegation"], ["reflection", "Reflection & lessons"]],
  settings: [["appearance", "Appearance"], ["dashboard", "Dashboard widgets"], ["vaults", "Obsidian vaults"], ["model", "Model settings"], ["voice", "Voice settings"], ["wake", "Wake word settings"], ["safety", "Safety and startup"], ["folders", "Watched folders and git repos"], ["system", "System settings"], ["about", "About & shortcuts"]],
};

bus.on("conversations", (a) => {
  conversations = a.items || [];
});
bus.on("agents", (a) => {
  agents = a;
});

function commands() {
  const out = [];
  const add = (kind, label, run, hint = "") => out.push({ kind, label, run, hint });
  for (const [view, label] of Object.entries(VIEWS)) add("Go to", label, () => go(view));
  for (const [view, tabs] of Object.entries(TABS)) for (const [tab, label] of tabs) add("Go to", `${VIEWS[view]}: ${label}`, () => go(view, tab));
  const act = (name) => () => bus.emit("action", name);
  add("Command", "Stop (reply, voice, approvals, workflows)", act("stop"), "Ctrl+Alt+S");
  add("Command", "Run a system check", act("system-check"));
  add("Command", "New conversation", act("new-conversation"), "Alt+N");
  add("Command", "Start or stop the mic", act("voice"));
  add("Command", "Read replies aloud on/off", act("speak"));
  add("Command", "Create a workflow (plan:)", act("plan"));
  add("Command", "Delegate a task to agents (delegate:)", act("delegate"));
  add("Command", "Develop a new skill (develop:)", act("develop"));
  add("Command", "Search memory", act("search-memory"));
  add("Command", "Reflect now", act("reflect"));
  add("Command", "Hand the chat to Claude (copy/open)", act("claude"));
  add("Command", "Read my screen", act("screen"));
  add("Command", "Morning brief", act("brief"));
  add("Command", "List reminders and timers", act("reminders"));
  add("Command", "Copy diagnostics", act("copy-diagnostics"));
  add("Command", "Collapse or expand the sidebar", act("sidebar"));
  for (const s of store.skills) add("Skill", `${s.name} (${s.enabled ? "on" : "off"})`, () => {
    go("capabilities", "skills");
    setTimeout(() => $(`skill-${s.name}`)?.scrollIntoView({ block: "center" }), 50);
  }, s.description);
  for (const wf of store.workflows) add("Workflow", wf.goal, () => bus.emit("action", `workflow:${wf.id}`), wf.status);
  for (const a of agents) add("Agent", a.title, () => go("agents", "directory"), a.name);
  for (const c of conversations.slice(0, 20)) add("Chat", c.first_message || "(empty)", () => {
    go("assistant");
    openConversation(c);
  }, `${c.turns} messages`);
  return out;
}

function score(item, q) {
  if (!q) return 1;
  const text = `${item.label} ${item.kind} ${item.hint}`.toLowerCase();
  if (item.label.toLowerCase().startsWith(q)) return 3;
  if (text.includes(q)) return 2;
  // Every word somewhere.
  return q.split(/\s+/).every((w) => text.includes(w)) ? 1 : 0;
}

function draw() {
  const q = ui.input.value.trim().toLowerCase();
  items = commands()
    .map((c) => ({ ...c, s: score(c, q) }))
    .filter((c) => c.s > 0)
    .sort((a, b) => b.s - a.s)
    .slice(0, 40);
  active = Math.min(active, Math.max(0, items.length - 1));
  ui.list.replaceChildren(
    ...items.map((c, i) => {
      const li = el("li");
      li.id = `pal-${i}`;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(i === active));
      li.append(el("span", "kind", c.kind), el("span", "label", c.label));
      if (c.hint) li.append(el("span", "hint", String(c.hint).slice(0, 40)));
      li.addEventListener("mousemove", () => {
        if (active !== i) {
          active = i;
          mark();
        }
      });
      li.addEventListener("click", () => run(i));
      return li;
    }),
  );
  if (!items.length) ui.list.append(el("li", "empty", "Nothing matches."));
  ui.input.setAttribute("aria-activedescendant", items.length ? `pal-${active}` : "");
}

function mark() {
  [...ui.list.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === active)));
  ui.list.children[active]?.scrollIntoView({ block: "nearest" });
  ui.input.setAttribute("aria-activedescendant", `pal-${active}`);
}

function run(i) {
  const c = items[i];
  if (!c) return;
  close();
  c.run();
}

export function openPalette() {
  lastFocus = document.activeElement;
  ui.box.hidden = false;
  ui.input.value = "";
  active = 0;
  draw();
  ui.input.focus();
}

export function close() {
  if (ui.box.hidden) return;
  ui.box.hidden = true;
  if (lastFocus && document.contains(lastFocus)) lastFocus.focus();
}

export function isOpen() {
  return !ui.box.hidden;
}

ui.input.addEventListener("input", () => {
  active = 0;
  draw();
});
ui.input.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") {
    e.preventDefault();
    active = Math.min(items.length - 1, active + 1);
    mark();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    active = Math.max(0, active - 1);
    mark();
  } else if (e.key === "Enter") {
    e.preventDefault();
    run(active);
  } else if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    close();
  }
});
ui.box.addEventListener("click", (e) => {
  if (e.target === ui.box) close();
});
$("open-palette").addEventListener("click", openPalette);
