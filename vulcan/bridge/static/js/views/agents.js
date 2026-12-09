// 04 Agents: the personas "delegate:" can hand steps to (GET /hud/agents), what each one has
// been given in the workflows the server sent, a flow of delegated work, and Reflection.
// Agents aren't processes: a persona only "works" while a workflow step of its is running.

import { $, api, bus, button, count, el, fmtWhen, noteProblem, store } from "../core.js";
import { isOnline, newId, send } from "../link.js";
import { WF_STATUS, selectWorkflow } from "./workflows.js";

let agents = [];
let selected = null;
let delegSelected = null;

export async function loadAgents() {
  try {
    agents = (await api("/hud/agents")).agents || [];
    bus.emit("agents", agents);
    draw();
  } catch (e) {
    noteProblem("agents", e.message);
  }
}

// Every step of every workflow the server sent, per agent, newest workflow first.
export function assignments() {
  const by = new Map();
  for (const wf of store.workflows) {
    for (const s of wf.steps) {
      if (!s.agent) continue;
      if (!by.has(s.agent)) by.set(s.agent, []);
      by.get(s.agent).push({ wf, step: s });
    }
  }
  return by;
}

function initials(title) {
  const words = title.split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words.map((w) => w[0]).join("") : title.slice(0, 1)).slice(0, 2).toUpperCase();
}

function agentState(items) {
  if (items.some((x) => x.step.status === "running")) return ["WORKING", "hot"];
  if (items.some((x) => x.step.status === "review")) return ["AWAITING REVIEW", "warn"];
  if (items.some((x) => x.step.status === "pending" && (x.wf.status === "running" || x.wf.status === "paused"))) return ["ASSIGNED", ""];
  return ["IDLE", "ok"];
}

function drawCards() {
  const box = $("agent-cards");
  if (!agents.length) {
    box.replaceChildren(el("p", "empty", isOnline() ? "No agent personas found." : "-"));
    return;
  }
  const by = assignments();
  box.replaceChildren(
    ...agents.map((a) => {
      const items = by.get(a.name) || [];
      const [label, tone] = agentState(items);
      const card = el("div", "panel agent-card");
      card.tabIndex = 0;
      card.setAttribute("role", "button");
      if (a.name === selected) card.setAttribute("aria-current", "true");
      const top = el("div", "agent-top");
      const names = el("div");
      names.append(el("h3", "", a.title), el("span", "muted small mono", a.name));
      top.append(el("span", "agent-avatar", initials(a.title)), names);
      const badge = el("span", `badge ${tone}`, label);
      badge.style.marginLeft = "auto";
      top.append(badge);
      card.append(top, el("p", "prompt", a.prompt));
      const perms = el("ul", "perms");
      for (const c of a.capabilities) perms.append(el("li", "perm neutral", c));
      card.append(perms);
      const running = items.find((x) => x.step.status === "running" || x.step.status === "review");
      card.append(el("p", "muted small", running ? `Now: ${running.step.title}` : `${count(items.length, "assignment", "assignments")} in the latest workflows`));
      const pick = () => {
        selected = a.name;
        draw();
      };
      card.addEventListener("click", pick);
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          pick();
        }
      });
      return card;
    }),
  );
}

function drawDetail() {
  const box = $("agent-detail");
  const a = agents.find((x) => x.name === selected);
  if (!a) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const items = assignments().get(a.name) || [];
  const head = el("div", "panel-head");
  const t = el("div");
  t.append(el("h2", "", `${a.title} - details`), el("p", "muted small", "Its instructions, the tools its steps may use, and its steps in the latest 10 workflows."));
  head.append(t, button("Close", { className: "ghost small", onClick: () => { selected = null; draw(); } }));
  const children = [head, el("h3", "", "Instructions"), el("pre", "", a.prompt), el("h3", "", "Tools its steps may use")];
  const perms = el("ul", "perms");
  for (const c of a.capabilities) perms.append(el("li", "perm neutral", c));
  children.push(perms, el("p", "note", "Every tool still goes through the skill switches and asks for approval like any other."), el("h3", "", "Assignments"));
  if (!items.length) children.push(el("p", "empty", "None in the latest workflows."));
  else {
    const list = el("ol", "list");
    for (const { wf, step } of items) {
      const li = el("li");
      const b = button("", { className: "item", onClick: () => { selectWorkflow(wf.id); location.hash = "#workflows"; } });
      b.append(el("span", "item-title", `${step.title}`));
      const review = step.status === "review" ? " - waiting for your review" : step.status === "done" && step.capability === "agent.ask" ? " - approved" : "";
      b.append(el("span", "item-meta", `${step.status}${review} - ${wf.goal} - ${fmtWhen(step.finished_at || step.started_at || wf.created_at)}`));
      li.append(b);
      if (step.output) {
        const d = el("details");
        d.append(el("summary", "", "output"), el("pre", "", step.output));
        li.append(d);
      }
      list.append(li);
    }
    children.push(list);
  }
  box.replaceChildren(...children);
}

// A workflow's structure as a flow: the goal, then each step with its agent, in order.
function drawDelegation() {
  const select = $("deleg-select");
  const delegated = store.workflows.filter((wf) => wf.steps.some((s) => s.agent));
  const flow = $("deleg-flow");
  if (!delegated.length) {
    select.hidden = true;
    flow.replaceChildren(el("p", "empty", 'No delegated workflows yet. Start one with "Delegate" in Workflows.'));
    return;
  }
  select.hidden = false;
  if (!delegated.some((wf) => wf.id === delegSelected)) delegSelected = delegated[0].id;
  select.replaceChildren(
    ...delegated.map((wf) => {
      const o = el("option", "", `${wf.goal.slice(0, 60)} (${(WF_STATUS[wf.status] || [wf.status])[0]})`);
      o.value = wf.id;
      o.selected = wf.id === delegSelected;
      return o;
    }),
  );
  const wf = delegated.find((w) => w.id === delegSelected);
  const nodes = [];
  const goal = el("div", "flow-node goal");
  goal.append(el("div", "who", "Your goal"), el("div", "", wf.goal));
  nodes.push(goal);
  for (const s of wf.steps) {
    nodes.push(el("span", "flow-arrow", "\u2192"));
    const n = el("div", `flow-node status-${s.status}`);
    n.append(el("div", "who", s.agent ? s.agent : "Vulcan"), el("div", "", s.title), el("div", "step-meta", `${s.status} - ${s.capability === "agent.ask" ? "writes" : s.capability}`));
    nodes.push(n);
  }
  nodes.push(el("span", "flow-arrow", "\u2192"));
  const end = el("div", `flow-node ${wf.status === "done" ? "status-done" : ""}`);
  end.append(el("div", "who", "Your review"), el("div", "", wf.status === "done" ? "Finished" : wf.status === "review" ? "Waiting for you" : "Not yet"));
  nodes.push(end);
  const open = button("Open in Workflows", { className: "small", onClick: () => { selectWorkflow(wf.id); location.hash = "#workflows"; } });
  flow.replaceChildren(...nodes);
  flow.append(el("div", "row", ""));
  flow.lastChild.style.flexBasis = "100%";
  flow.lastChild.style.marginTop = "10px";
  flow.lastChild.append(open);
}

$("deleg-select").addEventListener("change", (e) => {
  delegSelected = e.target.value;
  drawDelegation();
});

function draw() {
  drawCards();
  drawDetail();
  drawDelegation();
}

bus.on("msg:workflows", draw);
bus.on("link", ({ kind }) => {
  if (kind === "online") loadAgents();
  $("reflect").disabled = kind !== "online";
});

// ---------- reflection (Phase 8) ----------

function sendReflection(payload) {
  if (!isOnline()) return;
  $("reflect").disabled = true; // until the report comes back
  send({ id: newId("refl-"), ...payload });
}

function reflButton(label, title, payload) {
  return button(label, {
    className: "small",
    title,
    disabled: !isOnline(),
    onClick: (e) => {
      e.currentTarget.disabled = true;
      sendReflection({ type: "reflection_action", ...payload });
    },
  });
}

export function reflect() {
  sendReflection({ type: "reflect" });
}

bus.on("msg:reflection", (m) => {
  $("reflect").disabled = !isOnline();
  const box = $("reflection");
  box.replaceChildren();
  const seen = m.looked_at || {};
  box.append(el("p", "muted small",
    `${fmtWhen(m.generated_at)}: looked at ${count(seen.life_log, "Life Log entry", "Life Log entries")}, ` +
    `${count(seen.workflows, "workflow", "workflows")} and ${count(seen.memories, "memory", "memories")}.`));

  box.append(el("h3", "", "What stands out"));
  const findings = el("ul", "refl-list");
  for (const f of m.findings || []) findings.append(el("li", `kind-${f.kind}`, f.text));
  if (!findings.children.length) findings.append(el("li", "empty", "Nothing repeats often enough to matter."));
  box.append(findings);

  box.append(el("h3", "", "Suggested changes"));
  const proposals = el("ul", "refl-list");
  for (const p of m.proposals || []) {
    const li = el("li");
    li.append(el("div", "refl-title", p.title));
    if (p.note) li.append(el("div", "refl-note", p.note));
    if (p.archive && p.archive.length) {
      li.append(el("div", "muted small", `Keeps: ${p.keep.title}. Archives: ${p.archive.map((a) => a.title).join("; ")}`));
    }
    li.append(el("div", "muted small", p.why));
    const controls = el("div", "wf-controls");
    controls.append(
      reflButton("Apply", "Make this change", { action: "apply", proposal_id: p.id }),
      reflButton("Dismiss", "Don't suggest this again", { action: "dismiss", proposal_id: p.id }),
    );
    li.append(controls);
    proposals.append(li);
  }
  if (!proposals.children.length) proposals.append(el("li", "empty", "None."));
  box.append(proposals);

  const notes = Object.entries(m.notes || {});
  if (notes.length) {
    box.append(el("h3", "", "Lessons agents are given"));
    const list = el("ul", "refl-list");
    for (const [persona, items] of notes) {
      for (const note of items) {
        const li = el("li");
        li.append(el("div", "refl-note", `${persona}: ${note}`));
        const controls = el("div", "wf-controls");
        controls.append(reflButton("Remove", "Stop giving the agent this lesson", { action: "remove_note", persona, note }));
        li.append(controls);
        list.append(li);
      }
    }
    box.append(list);
  }
});

bus.on("msg:error", (m) => {
  if (String(m.id).startsWith("refl-")) $("reflect").disabled = !isOnline();
});

$("reflect").addEventListener("click", reflect);
draw();
