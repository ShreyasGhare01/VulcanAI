// 07 System Monitor: the bridge, Ollama and the model, memory infrastructure, voice, resources
// (GET /hud/system, read every 5 s only while that tab is open) and the problems seen this
// session. No figure here is made up: what the backend doesn't report is shown as such.

import { $, api, bus, copyText, el, fmtBytes, fmtDuration, fmtMs, fmtWhen, noteProblem, stat, store, toast } from "../core.js";
import { isOnline } from "../link.js";

const RESOURCE_POLL_MS = 5000;
let resourceTimer = null;

export async function loadSystem() {
  if (!isOnline()) return;
  try {
    store.system = await api("/hud/system");
    $("sidebar-ver").textContent = `v${store.system.version}`;
    bus.emit("system", store.system);
    draw();
  } catch (e) {
    noteProblem("system", e.message);
  }
}

function drawSystem() {
  const s = store.status || {};
  const sys = store.system;
  const v = store.voice.available;
  $("mon-system").replaceChildren(
    stat("Bridge", store.link === "online" ? "linked" : store.link, `FastAPI on 127.0.0.1${sys ? `:${sys.bridge_port}` : ""} (loopback only)`, store.link === "online" ? "ok" : "bad"),
    stat("WebSocket", store.link === "online" ? "open" : "closed", store.linkText, store.link === "online" ? "ok" : "bad"),
    stat("Ollama", s.ollama_online === undefined ? "-" : s.ollama_online ? "online" : "offline", sys ? sys.model.ollama_url : "", s.ollama_online ? "ok" : s.ollama_online === false ? "bad" : ""),
    stat("Model", s.model || "-", "from Vulcan's config", "", true),
    stat("SQLite", s.db_bytes === undefined ? "-" : "OK", s.db_bytes === undefined ? "" : fmtBytes(s.db_bytes), s.db_bytes === undefined ? "" : "ok"),
    stat("ChromaDB", s.memory_vectors == null ? "unavailable" : "available", s.memory_vectors == null ? "search falls back to SQLite" : `${s.memory_vectors} memory vectors`, s.memory_vectors == null ? "warn" : "ok"),
    stat("Voice", v === null ? "-" : v.stt || v.tts ? "installed" : "not installed", v ? `speech to text ${v.stt ? "yes" : "no"}, voice ${v.tts ? "yes" : "no"}, wake word ${v.wake ? "yes" : "no"}` : "", v && (v.stt || v.tts) ? "ok" : "off"),
    stat("Folder watching", sys ? (sys.folder_watch ? `${sys.folder_watch} folder${sys.folder_watch === 1 ? "" : "s"}` : "off") : "-", "stats files only, never opens them", "", true),
    stat("Server up", sys ? fmtDuration(Date.now() / 1000 - sys.started_at) : "-", sys ? `since ${fmtWhen(sys.started_at)}` : "", "", true),
  );
}

function drawModel() {
  const s = store.status || {};
  const sys = store.system;
  const m = store.chat.lastMetrics;
  const errors = store.problems.filter((p) => p.source === "reply" || p.source === "ollama");
  $("mon-model").replaceChildren(
    stat("Active model", s.model || "-", "", "", true),
    stat("Ollama", s.ollama_online ? "online" : s.ollama_online === false ? "offline" : "-", sys ? sys.model.ollama_url : "", s.ollama_online ? "ok" : "bad"),
    stat("Thinking pass", sys ? (sys.model.thinking_off ? "off" : "on") : "-", "off keeps CPU replies quick", "", true),
    stat("Temperature", sys ? sys.model.temperature : "-"),
    stat("Timeouts", sys ? `${sys.model.timeout_seconds}s / ${sys.model.generation_timeout_seconds}s` : "-", "connect / whole reply", "", true),
    stat("Time to first token", m ? fmtMs(m.time_to_first_token_ms) : "-", "last reply, measured by the bridge"),
    stat("Total time", m ? fmtMs(m.total_ms) : "-", "last reply"),
    stat("Chunks / characters", m ? `${m.chunks} / ${m.chars}` : "-", "last reply as streamed"),
    stat("Recent errors", String(errors.length), errors.length ? errors[0].message : "none this session", errors.length ? "warn" : "ok"),
  );
  const log = store.chat.metricsLog || [];
  const box = $("mon-replies");
  if (!log.length) {
    box.replaceChildren(el("p", "empty", "No replies yet this session."));
    return;
  }
  // Each reply this session: first token (bright) inside total (dim), to scale.
  const most = Math.max(...log.map((x) => x.total_ms || 0), 1);
  box.replaceChildren(
    ...log.slice().reverse().map((x) => {
      const row = el("div", "reply-row");
      const bar = el("div", "bar");
      const total = el("i");
      total.style.width = `${((x.total_ms || 0) / most) * 100}%`;
      total.style.opacity = "0.45";
      const first = el("i");
      first.style.width = `${((x.time_to_first_token_ms || 0) / most) * 100}%`;
      bar.append(total, first);
      row.append(el("span", "muted small", `${new Date(x.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })} - first ${fmtMs(x.time_to_first_token_ms)}, total ${fmtMs(x.total_ms)} - ${(x.question || "").slice(0, 60)}`), bar);
      return row;
    }),
  );
}

function drawResources() {
  const sys = store.system;
  const box = $("mon-resources");
  if (!sys) {
    box.replaceChildren(stat("Resources", "-", "not loaded yet"));
    return;
  }
  const r = sys.resources;
  const tiles = [];
  if (!r.available) {
    tiles.push(stat("CPU and RAM", "not available", `${r.reason}. Run: pip install -e .`, "warn", true));
  } else {
    const cpu = stat("CPU", `${Math.round(r.cpu_percent)}%`, `${r.cpu_count} logical cores, whole system`);
    const ram = stat("System RAM", `${Math.round(r.ram_percent)}%`, `${fmtBytes(r.ram_used)} of ${fmtBytes(r.ram_total)}`);
    for (const [tile, pct] of [[cpu, r.cpu_percent], [ram, r.ram_percent]]) {
      const bar = el("div", `bar${pct > 85 ? " warn" : ""}`);
      const fill = el("i");
      fill.style.width = `${Math.min(100, pct)}%`;
      bar.append(fill);
      tile.append(bar);
    }
    tiles.push(cpu, ram, stat("Vulcan's memory", fmtBytes(r.process_rss), "the bridge process (Ollama is separate)"));
  }
  if (r.disk) {
    const pct = (r.disk.used / r.disk.total) * 100;
    const disk = stat("Disk (workspace drive)", `${fmtBytes(r.disk.free)} free`, `${fmtBytes(r.disk.used)} used of ${fmtBytes(r.disk.total)}`);
    const bar = el("div", `bar${pct > 90 ? " warn" : ""}`);
    const fill = el("i");
    fill.style.width = `${pct}%`;
    bar.append(fill);
    disk.append(bar);
    tiles.push(disk);
  }
  tiles.push(stat("GPU", "not reported", "Vulcan runs on the CPU and doesn't read GPU figures", "off", true));
  box.replaceChildren(...tiles);
}

function drawDiagnostics() {
  const list = $("diag-list");
  if (!store.problems.length) {
    list.replaceChildren(el("li", "empty", "No problems seen since this page opened."));
    return;
  }
  list.replaceChildren(
    ...store.problems.map((p) => {
      const li = el("li");
      li.style.padding = "8px 4px";
      li.append(el("div", "item-title", p.message), el("div", "item-meta", `${fmtWhen(p.at / 1000)} - ${p.source}`));
      return li;
    }),
  );
}

// ---------- system check (GET /hud/system_check, or "system check" in chat) ----------

const CHECK_TONE = { ok: "ok", warn: "warn", bad: "bad", unknown: "off" };
const CHECK_WORD = { ok: "OK", warn: "Warning", bad: "Problem", unknown: "Unknown" };

function drawCheck() {
  const report = store.systemCheck;
  const grid = $("check-grid");
  if (!report) {
    grid.replaceChildren(el("p", "empty", "Not run yet."));
    return;
  }
  $("check-when").textContent = `Ran ${fmtWhen(report.ran_at)} in ${fmtMs(report.took_ms)}. Read only: nothing was changed.`;
  grid.replaceChildren(
    ...report.checks.map((c) => {
      const tile = stat(c.name, CHECK_WORD[c.status] || c.status, c.summary, CHECK_TONE[c.status] || "", true);
      if (c.details.length) {
        const list = el("ul", "check-details");
        for (const d of c.details) list.append(el("li", "", d));
        tile.append(list);
      }
      return tile;
    }),
  );
}

async function runCheck() {
  const b = $("run-check");
  b.disabled = true;
  b.textContent = "Checking...";
  try {
    store.systemCheck = await api("/hud/system_check");
    drawCheck();
    const bad = store.systemCheck.checks.filter((c) => c.status === "warn" || c.status === "bad");
    toast(bad.length ? `System check: ${bad.length} to look at.` : "System check: all fine.", bad.length ? "warn" : "ok");
  } catch (e) {
    noteProblem("system check", e.message);
    toast("The system check failed.", "bad");
  } finally {
    b.disabled = false;
    b.textContent = "Run system check";
  }
}

$("run-check").addEventListener("click", runCheck);
bus.on("msg:system_check", (m) => {
  store.systemCheck = m.report;
  drawCheck();
});

function draw() {
  drawSystem();
  drawCheck();
  drawModel();
  drawResources();
  drawDiagnostics();
}

// Diagnostics to paste into a bug report: versions, settings, status and problems. The
// access token lives in an HttpOnly cookie, which this page can't read, so it can't leak here.
$("copy-diag").addEventListener("click", () => {
  const s = { ...(store.status || {}) };
  delete s.life_log;
  const report = {
    generated: new Date().toISOString(),
    hud: { link: store.link, page_open_since: new Date(store.startedAt).toISOString(), user_agent: navigator.userAgent },
    system: store.system,
    status: s,
    voice: store.voice.available,
    last_reply: store.chat.lastMetrics ? { ...store.chat.lastMetrics, question: undefined } : null,
    problems: store.problems.map((p) => ({ at: new Date(p.at).toISOString(), source: p.source, message: p.message })),
  };
  copyText(JSON.stringify(report, null, 2)).then(() => toast("Diagnostics copied.", "ok"), () => toast("Couldn't copy.", "bad"));
});

bus.on("view", ({ view, tab }) => {
  clearInterval(resourceTimer);
  if (view !== "monitor") return;
  loadSystem();
  if (tab === "resources") resourceTimer = setInterval(loadSystem, RESOURCE_POLL_MS);
});
bus.on("link", ({ kind }) => {
  if (kind === "online") loadSystem();
  drawSystem();
});
bus.on("msg:status", draw);
bus.on("reply_end", drawModel);
bus.on("voice", drawSystem);
bus.on("problems", () => {
  drawDiagnostics();
  drawModel();
});
draw();
