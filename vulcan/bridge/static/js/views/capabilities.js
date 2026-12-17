// 06 Capabilities: skills, their declared permissions and on/off switches, "Let Vulcan pick
// tools", and the Approval center. The backend's PermissionGate enforces all of it; this page
// only shows what the server sent and sends the user's choices (skill_toggle, auto_tools,
// approval_response).

import { $, bus, button, el, fmtWhen, store } from "../core.js";
import { isOnline, newId, send } from "../link.js";
import { answer, answered, isArmed, secondsLeft } from "../approvals.js";

// What a permission is about, from its name (<area>.<action>). Only the server's
// "consequential" flag decides whether it asks; the kind just makes it easier to read.
export const PERM_KINDS = {
  read: ["Read-only", "Runs on an enabled skill without asking"],
  file: ["File write", "Changes files; asks every time"],
  write: ["Write", "Changes something; asks every time"],
  exec: ["Terminal / code", "Runs commands or code; asks every time"],
  network: ["Network", "Goes on the internet; asks every time"],
  other: ["Other", "Consequential; asks every time"],
};

export function permKind(p) {
  if (!p.consequential) return "read";
  const [area, action = ""] = p.name.split(".");
  if (["shell", "terminal", "dev"].includes(area) || ["exec", "run"].includes(action)) return "exec";
  if (["web", "net", "network", "http"].includes(area)) return "network";
  if (["write", "append", "delete", "edit", "create"].includes(action)) return area === "filesystem" ? "file" : "write";
  return "other";
}

function permChip(p) {
  const kind = permKind(p);
  const chip = el("li", `perm${p.consequential ? " consequential" : ""}`, p.name);
  chip.title = `${PERM_KINDS[kind][0]}: ${PERM_KINDS[kind][1]}`;
  return chip;
}

function drawLegend() {
  const box = $("perm-legend");
  box.className = "chips";
  box.replaceChildren(
    ...Object.entries(PERM_KINDS).map(([kind, [label, desc]]) => {
      const c = el("span", `chip`, label);
      c.title = desc;
      if (kind === "read") c.style.color = "var(--ok)";
      else c.style.color = "var(--warn)";
      return c;
    }),
  );
}

export function drawSkills() {
  const auto = $("auto-tools");
  auto.textContent = store.autoTools ? "ON" : "OFF";
  auto.setAttribute("aria-pressed", String(store.autoTools));
  auto.title = store.autoTools
    ? "On: Vulcan runs the read-only tools it picks without asking"
    : "Off: Vulcan asks before running any tool it picks";
  auto.disabled = !isOnline();
  const box = $("skills");
  if (!store.skills.length) {
    box.replaceChildren(el("p", "empty", isOnline() ? "No skills found." : "-"));
    return;
  }
  box.replaceChildren(
    ...store.skills.map((s) => {
      const card = el("div", `panel skill${s.enabled ? " on" : ""}`);
      card.id = `skill-${s.name}`;
      const head = el("div", "panel-head");
      const t = el("div");
      const title = el("h3", "", s.name);
      title.style.margin = "0";
      t.append(title, el("span", "muted small mono", `v${s.version || "?"}`));
      const toggle = button(s.enabled ? "ON" : "OFF", {
        className: "switch",
        title: s.enabled ? `Disable ${s.name}` : `Enable ${s.name}`,
        disabled: !isOnline(),
        onClick: () => {
          toggle.disabled = true; // until the server confirms with a new toolbox
          send({ type: "skill_toggle", id: newId("skill-"), skill: s.name, enabled: !s.enabled });
        },
      });
      toggle.setAttribute("aria-pressed", String(s.enabled));
      toggle.setAttribute("aria-label", `${s.name} skill`);
      head.append(t, toggle);
      card.append(head, el("p", "muted small", s.description || ""));
      card.append(el("div", "eyebrow", "Capabilities"));
      const caps = el("ul", "perms");
      for (const c of s.capabilities || []) caps.append(el("li", "perm neutral", c));
      card.append(caps);
      card.append(el("div", "eyebrow", "Permissions"));
      const perms = el("ul", "perms");
      for (const p of s.permissions || []) perms.append(permChip(p));
      card.append(perms);
      const asks = (s.permissions || []).some((p) => p.consequential);
      const kinds = [...new Set((s.permissions || []).map((p) => PERM_KINDS[permKind(p)][0]))].join(", ");
      card.append(el("p", "note", `${kinds || "No permissions"}. ${asks ? "Asks for your approval each time it runs." : "Runs without asking once enabled."}`));
      return card;
    }),
  );
}

bus.on("msg:toolbox", drawSkills);
bus.on("link", drawSkills);
// A refused toggle: redraw so its switch works again.
bus.on("msg:error", (m) => {
  if (String(m.id).startsWith("skill-")) drawSkills();
});

$("auto-tools").addEventListener("click", () => {
  if (!isOnline()) return;
  $("auto-tools").disabled = true; // until the server confirms with a new toolbox
  send({ type: "auto_tools", id: newId("skill-auto-"), enabled: !store.autoTools });
});

// ---------- Approval center ----------

function drawApprovals() {
  const list = $("approval-center");
  const n = store.approvals.length;
  for (const id of ["tab-approvals-count", "nav-badge-capabilities"]) {
    $(id).hidden = !n;
    $(id).textContent = String(n);
  }
  if (!n) {
    list.replaceChildren(el("li", "empty", "Nothing is waiting for approval."));
  } else {
    list.replaceChildren(
      ...store.approvals.map((r) => {
        const li = el("li");
        li.style.padding = "12px 4px";
        const head = el("div", "panel-head");
        const t = el("div");
        t.append(el("div", "approval-cap", r.capability));
        t.append(el("div", "muted small", r.chosen_by_model ? "Vulcan picked this tool itself." : "From your own words or a workflow step."));
        const timer = el("span", "badge warn", `${secondsLeft(r)}s left`);
        timer.dataset.request = r.request_id;
        head.append(t, timer);
        const perms = el("ul", "perms");
        for (const p of r.permissions) perms.append(permChip({ name: p, consequential: true }));
        const args = r.arguments || {};
        const pre = el("pre", "approval-args", Object.keys(args).length ? JSON.stringify(args, null, 2) : "(no arguments)");
        const row = el("div", "row end");
        row.append(
          button("Deny", { onClick: () => answer(r.request_id, false) }),
          button("Approve", {
            className: "primary",
            disabled: !isArmed(r.request_id),
            onClick: () => answer(r.request_id, true),
          }),
        );
        li.append(head, perms, pre, row);
        return li;
      }),
    );
  }
  const hist = $("approval-history");
  if (!answered.length) hist.replaceChildren(el("li", "empty", "None yet."));
  else {
    const why = { answered: "", timeout: "no answer in time", no_one_to_ask: "no HUD to ask", shutdown: "Vulcan shut down", stopped: "stop key" };
    hist.replaceChildren(
      ...answered.map((a) => {
        const li = el("li", "row");
        li.style.padding = "8px 4px";
        li.append(
          el("span", `badge ${a.approved ? "ok" : "bad"}`, a.approved ? "APPROVED" : "DENIED"),
          el("span", "mono", a.request.capability),
          el("span", "muted small", `${fmtWhen(a.at / 1000)}${why[a.reason] ? ` - ${why[a.reason]}` : ""}`),
        );
        return li;
      }),
    );
  }
}

bus.on("approvals", drawApprovals);
// Countdown and arming without rebuilding the list.
bus.on("approvals:tick", () => {
  for (const r of store.approvals) {
    const badge = document.querySelector(`#approval-center [data-request="${CSS.escape(r.request_id)}"]`);
    if (badge) badge.textContent = `${secondsLeft(r)}s left`;
  }
  for (const b of document.querySelectorAll("#approval-center button.primary:disabled")) {
    const id = b.closest("li").querySelector("[data-request]").dataset.request;
    if (isArmed(id) && isOnline()) b.disabled = false;
  }
});

drawLegend();
drawSkills();
drawApprovals();
