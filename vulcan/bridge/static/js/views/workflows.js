// 03 Workflows: every workflow the server sent (latest 10), a step timeline for the selected
// one, and the controls the server accepts (pause, resume, abort, retry, skip, approve, reject,
// ask Claude). The server runs everything; this only shows it and sends the user's choices.

import { $, bus, button, copyText, el, fmtWhen, store, toast } from "../core.js";
import { isOnline, newId, send } from "../link.js";
import { CLAUDE_URL, sendMessage } from "./assistant.js";

export const WF_STATUS = {
  running: ["RUNNING", "hot"],
  paused: ["PAUSED", "warn"],
  failed: ["NEEDS YOU", "bad"],
  review: ["REVIEW", "warn"],
  done: ["DONE", "ok"],
  aborted: ["ABORTED", ""],
};
const FILTERS = [
  ["all", "All"],
  ["active", "Active"],
  ["attention", "Needs you"],
  ["done", "Done"],
  ["stopped", "Aborted"],
];
const KINDS = {
  plan: "Plan: Vulcan plans steps from the enabled skills in one model call, then runs them. Each step asks for approval like any tool.",
  delegate: "Delegate: the plan hands steps to agents (Researcher, Coder, Tech Writer, Tester). Their writing steps run in the background while chat is idle, and you review what they write before it's used.",
  develop: "Develop: the developer skill builds a new skill in a sandbox clone with checks and self-repair, with a Claude hand-off before the commit. Nothing is pushed or merged. Needs the developer skill enabled.",
};

let selected = null; // workflow id
let filter = "all";
// What the user has typed into a review box, kept across redraws until they answer.
const drafts = new Map();
const open = new Map(); // details key -> open?

export function selectWorkflow(id) {
  selected = id;
  draw();
}

function matches(wf) {
  switch (filter) {
    case "active":
      return wf.status === "running" || wf.status === "paused";
    case "attention":
      return wf.status === "failed" || wf.status === "review";
    case "done":
      return wf.status === "done";
    case "stopped":
      return wf.status === "aborted";
    default:
      return true;
  }
}

function action(workflowId, act, stepId = null, text = null) {
  send({ type: "workflow_action", id: newId("wf-"), workflow_id: workflowId, action: act, step_id: stepId, text });
}

function ctl(label, title, onClick, className = "") {
  return button(label, {
    className,
    title,
    disabled: !isOnline(),
    onClick: (e) => {
      e.currentTarget.disabled = true; // until the server sends the updated workflow
      onClick();
    },
  });
}

function details(key, summary, body, defaultOpen = false) {
  const d = el("details");
  d.open = open.has(key) ? open.get(key) : defaultOpen;
  d.addEventListener("toggle", () => open.set(key, d.open));
  d.append(el("summary", "", summary), body);
  return d;
}

function progress(wf) {
  const total = wf.steps.length;
  const finished = wf.steps.filter((s) => s.status === "done" || s.status === "skipped").length;
  return { total, finished, pct: total ? Math.round((finished / total) * 100) : 0 };
}

function drawFilters() {
  const box = $("wf-filter");
  box.replaceChildren(
    ...FILTERS.map(([key, label]) => {
      const n = store.workflows.filter((wf) => {
        const keep = filter;
        filter = key;
        const m = matches(wf);
        filter = keep;
        return m;
      }).length;
      const b = button(`${label} ${n}`, { className: "chip", onClick: () => { filter = key; draw(); } });
      b.setAttribute("aria-pressed", String(filter === key));
      return b;
    }),
  );
}

function drawIndex() {
  const list = $("wf-index");
  const items = store.workflows.filter(matches);
  if (!items.length) {
    list.replaceChildren(el("li", "empty", store.workflows.length ? "None in this filter." : isOnline() ? "No workflows yet." : "-"));
    return;
  }
  list.replaceChildren(
    ...items.map((wf) => {
      const [label, tone] = WF_STATUS[wf.status] || [wf.status, ""];
      const p = progress(wf);
      const li = el("li");
      const b = button("", { className: "item wf-row", onClick: () => selectWorkflow(wf.id) });
      b.append(el("span", `badge ${tone}`, label), el("span", "item-title", wf.goal));
      b.append(el("span", "item-meta", `${fmtWhen(wf.created_at)} - ${p.finished}/${p.total} steps`));
      if (wf.id === selected) b.setAttribute("aria-current", "true");
      li.append(b);
      return li;
    }),
  );
}

function drawStep(wf, s, number) {
  const li = el("li", `step status-${s.status}`);
  li.append(el("span", "step-dot"));
  const title = el("div", "step-title");
  title.append(el("span", "", `${number.get(s.step_id)}. ${s.title}`));
  if (s.agent) title.append(el("span", "agent-tag", s.agent));
  title.append(el("span", `badge ${s.status === "done" ? "ok" : s.status === "failed" ? "bad" : s.status === "review" ? "warn" : s.status === "running" ? "hot" : ""}`, s.status));
  li.append(title);
  const after = s.depends_on.map((d) => number.get(d)).filter(Boolean);
  const what = s.capability === "agent.ask" ? "agent writes" : s.capability;
  const timing = s.started_at && s.finished_at ? ` - ${((s.finished_at - s.started_at) || 0).toFixed(1)}s` : "";
  li.append(el("div", "step-meta", `${what}${after.length ? ` - after ${after.join(", ")}` : ""}${s.attempts > 1 ? ` - ${s.attempts} tries` : ""}${timing}`));
  const args = s.arguments && Object.keys(s.arguments).length ? s.arguments : null;
  if (args) li.append(details(`args:${wf.id}:${s.step_id}`, "arguments", el("pre", "", JSON.stringify(args, null, 2))));

  const key = `${wf.id}:${s.step_id}`;
  if (s.status === "review" && s.capability === "claude.handoff") {
    // Vulcan never calls Claude: the user copies the prompt into claude.ai and pastes the
    // answer back here.
    li.append(el("p", "step-hint", "Claude's turn: copy the prompt into Claude, then paste its answer below."));
    li.append(details(`prompt:${key}`, "prompt for Claude", el("pre", "", s.output || "")));
    const box = el("textarea", "wf-review");
    box.value = drafts.get(key) || "";
    box.rows = 6;
    box.placeholder = "Paste Claude's answer here (empty or LGTM: nothing to change)";
    box.setAttribute("aria-label", "Claude's answer");
    box.dataset.key = key;
    box.addEventListener("input", () => drafts.set(key, box.value));
    const row = el("div", "wf-controls");
    row.append(
      button("Copy & open Claude", {
        title: "Copy the prompt and open claude.ai to paste it",
        onClick: () => {
          copyText(s.output || "").then(() => toast("Prompt copied."), () => {});
          window.open(CLAUDE_URL, "_blank", "noopener");
        },
      }),
      ctl("Use answer", "Go on with Claude's answer (its fixes are written and checked)", () => {
        drafts.delete(key);
        action(wf.id, "approve", s.step_id, box.value);
      }, "primary"),
      ctl("Reject", "Stop here; then Retry or Skip", () => {
        drafts.delete(key);
        action(wf.id, "reject", s.step_id);
      }),
    );
    li.append(box, row);
  } else if (s.status === "review") {
    // The human-in-the-loop gate: nothing an agent writes is used until approved here.
    li.append(el("p", "step-hint", `Review what the ${s.agent || "agent"} wrote. Edit it before approving if you like.`));
    const box = el("textarea", "wf-review");
    box.value = drafts.has(key) ? drafts.get(key) : s.output || "";
    box.rows = 8;
    box.setAttribute("aria-label", `What the ${s.agent} agent wrote`);
    box.dataset.key = key;
    box.addEventListener("input", () => drafts.set(key, box.value));
    const row = el("div", "wf-controls");
    row.append(
      ctl("Approve", "Use this (with your edits) in the next steps", () => {
        drafts.delete(key);
        action(wf.id, "approve", s.step_id, box.value);
      }, "primary"),
      ctl("Reject", "Don't use it; then Retry or Skip", () => {
        drafts.delete(key);
        action(wf.id, "reject", s.step_id);
      }),
    );
    li.append(box, row);
  }
  if (s.status === "failed") {
    li.append(el("p", "step-error", s.error || "Failed."));
    if (s.hint) li.append(el("p", "step-hint", s.hint));
    const row = el("div", "wf-controls");
    // Offered where Claude can help: a step that tried self-repair, or one after Claude's turn.
    const handoff = wf.steps.findIndex((x) => x.capability === "claude.handoff");
    if (handoff >= 0 && (s.repair_to || wf.steps.indexOf(s) > handoff)) {
      row.append(ctl("Ask Claude", "Hand it to Claude: Vulcan prepares a prompt for you to paste", () => action(wf.id, "claude", s.step_id)));
    }
    row.append(
      ctl("Retry", "Run this step again", () => action(wf.id, "retry", s.step_id), "primary"),
      ctl("Skip", "Skip it; later steps get an empty result", () => action(wf.id, "skip", s.step_id)),
    );
    li.append(row);
  }
  if (s.output && s.status !== "review") li.append(details(`out:${key}`, "output", el("pre", "", s.output)));
  return li;
}

function drawDetail() {
  const box = $("wf-detail");
  const wf = store.workflows.find((w) => w.id === selected);
  if (!wf) {
    box.replaceChildren(el("p", "empty", store.workflows.length ? "Select a workflow to see its steps." : "No workflows yet. Start one on the left."));
    return;
  }
  const [label, tone] = WF_STATUS[wf.status] || [wf.status, ""];
  const head = el("div", "wf-head");
  const titles = el("div");
  titles.append(el("p", "eyebrow", `Workflow ${wf.id}`), el("h2", "", wf.goal));
  titles.append(el("p", "muted small", `Created ${fmtWhen(wf.created_at)} - updated ${fmtWhen(wf.updated_at)}`));
  head.append(titles, el("span", `badge ${tone}`, label));

  const p = progress(wf);
  const line = el("div", "progress-line");
  const bar = el("div", `bar${wf.status === "failed" ? " warn" : ""}`);
  const fill = el("i");
  fill.style.width = `${p.pct}%`;
  bar.append(fill);
  line.append(bar, el("span", "", `${p.finished} of ${p.total} steps`));

  const finished = wf.status === "done" || wf.status === "aborted";
  const controls = el("div", "wf-controls");
  if (wf.status === "running") controls.append(ctl("Pause", "Pause after the step that's running", () => action(wf.id, "pause")));
  if (wf.status === "paused") controls.append(ctl("Resume", "Carry on from the next step", () => action(wf.id, "resume"), "primary"));
  if (!finished) controls.append(ctl("Abort", "Stop this workflow for good", () => action(wf.id, "abort"), "danger"));

  const number = new Map(wf.steps.map((s, n) => [s.step_id, n + 1]));
  const steps = el("ol", "steps");
  for (const s of wf.steps) steps.append(drawStep(wf, s, number));

  const children = [head, line];
  if (controls.childElementCount) children.push(controls);
  children.push(el("h3", "", "Steps"), steps);
  if (wf.log && wf.log.length) {
    const log = el("ol", "list wf-log");
    for (const entry of wf.log.slice().reverse()) {
      const li = el("li");
      li.append(el("time", "", fmtWhen(entry.t)), el("span", "", entry.message));
      log.append(li);
    }
    children.push(details(`log:${wf.id}`, "workflow log", log));
  }
  // A redraw mustn't take the cursor out of a review box the user is typing in.
  const active = document.activeElement;
  const typing = active && active.classList.contains("wf-review") ? [active.dataset.key, active.selectionStart, active.selectionEnd] : null;
  box.replaceChildren(...children);
  if (typing) {
    const again = box.querySelector(`textarea[data-key="${CSS.escape(typing[0])}"]`);
    if (again) {
      again.focus();
      again.setSelectionRange(typing[1], typing[2]);
    }
  }
}

function draw() {
  if (selected === null && store.workflows.length) selected = store.workflows[0].id;
  drawFilters();
  drawIndex();
  drawDetail();
  const attention = store.workflows.filter((w) => w.status === "failed" || w.status === "review").length;
  const badge = $("nav-badge-workflows");
  badge.hidden = !attention;
  badge.textContent = String(attention);
  badge.className = "nav-badge warn";
}

bus.on("msg:workflows", draw);
bus.on("link", draw);

// ---------- new goal ----------

const form = $("goal-form");
const text = $("goal-text");

function kind() {
  return form.querySelector('input[name="goal-kind"]:checked').value;
}

function explain() {
  $("goal-explain").textContent = KINDS[kind()];
}

export function startGoal(k, prefill = "") {
  form.querySelector(`input[value="${k}"]`).checked = true;
  explain();
  if (prefill) text.value = prefill;
  text.focus();
}

form.addEventListener("change", explain);
form.addEventListener("submit", (e) => {
  e.preventDefault();
  const goal = text.value.trim();
  if (!goal) return text.focus();
  // The same as typing it in the chat: one model call to plan, queued behind replies.
  if (sendMessage(`${kind()}: ${goal}`)) {
    text.value = "";
    toast(`Sent "${kind()}: ${goal}". Vulcan's answer is in Assistant; the workflow appears here once planned.`, "ok");
  }
});
text.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) form.requestSubmit();
});
bus.on("link", ({ kind: k }) => {
  $("goal-send").disabled = k !== "online";
});
explain();
draw();
