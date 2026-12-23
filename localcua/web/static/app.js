/* localcua UI. Plain JS, no build step. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(path, method = "GET", body) {
  const opts = { method, headers: { "X-Localcua": "1" } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `${res.status} ${res.statusText}`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

let toastTimer;
function toast(msg, ms = 3500) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), ms);
}

const S = { state: null, run: null, running: false, replaying: false, editingSkill: null };

const fmtGB = (b) => (b / 1e9).toFixed(2);
const TOOL_LABEL = {
  click: "Click", double_click: "Double-click", right_click: "Right-click", hover: "Hover",
  drag: "Drag", type: "Type", press_keys: "Keys", scroll: "Scroll", wait: "Wait",
  open_app: "Open app", open_url: "Open URL", run_shell: "Shell", run_applescript: "AppleScript",
  read_file: "Read file", list_dir: "List folder", write_file: "Write file", ask_user: "Ask you",
  remember: "Remember", load_skill: "Load skill",
  browser_open: "Browser: open", browser_snapshot: "Browser: look", browser_click: "Browser: click",
  browser_type: "Browser: type", browser_select: "Browser: choose", browser_press: "Browser: keys",
  browser_back: "Browser: back", browser_read: "Browser: read", browser_tabs: "Browser: tabs",
  create_word_document: "Word document", create_presentation: "Deck", create_spreadsheet: "Spreadsheet",
  fill_document_template: "Fill Word template", fill_presentation_template: "Fill deck template",
  fill_spreadsheet_template: "Fill Excel template", restyle_presentation: "Restyle deck",
  read_presentation_text: "Read deck text", rewrite_presentation_text: "Rewrite deck text",
  read_document: "Read document", describe_template: "Read template",
};

/* ---------------- navigation ---------------- */
$$(".nav").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
function showView(name) {
  $$(".nav").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "memory") loadMemory();
  if (name === "skills") loadSkills();
  if (name === "permissions" || name === "settings" || name === "setup") refreshState();
}

/* ---------------- state ---------------- */
async function refreshState() {
  try {
    S.state = await api("/api/state");
  } catch (e) {
    toast(`Cannot reach localcua: ${e.message}`);
    return;
  }
  const st = S.state;
  $("#version").textContent = `v${st.version}${st.simulated_screen ? " · simulated screen" : ""}`;
  setRunning(st.running);
  renderServerPill(st.server);
  renderSetup();
  renderPermissions();
  renderSettings();
  renderChatBanner();
}

function modelName(id) {
  const m = (S.state?.catalog || []).find((x) => x.id === id);
  return m ? m.name : id;
}

function renderServerPill(server) {
  const st = S.state;
  const dot = $("#server-pill .dot");
  dot.className = `dot ${server.state}`;
  let label = "No model";
  if (st.settings.server.external_base_url) label = "External server";
  else if (st.settings.build) label = `${modelName(st.settings.model_id)} · ${st.settings.build.quant}${st.settings.build.backend === "mlx" ? " · MLX" : ""}`;
  const suffix = { ready: "", starting: " · loading", error: " · error", stopped: " · stopped" }[server.state] || "";
  $("#server-label").textContent = label + suffix;
  $("#server-detail").textContent = `${server.state}${server.error ? " — " + server.error : ""} · ${server.base_url}`;
}

function renderChatBanner() {
  const st = S.state;
  const b = $("#chat-banner");
  let msg = "";
  if (!st.settings.build && !st.settings.server.external_base_url) msg = "No model yet. Open the Model tab to download Holo4 35B-A3B, Holo4 27B or Qwen3.8 27B.";
  else if (st.os_permissions && !(st.os_permissions.screen && st.os_permissions.accessibility))
    msg = "macOS permissions missing. Open the Permissions tab to grant Screen Recording and Accessibility.";
  else if (st.simulated_screen) msg = "Simulated screen: this is not a Mac (or --fake is on), so actions are not performed for real.";
  b.textContent = msg;
  b.classList.toggle("hidden", !msg);
}

/* ---------------- setup / model ---------------- */
const FLT = (() => {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("localcua.filters") || "{}"); } catch (_) { /* storage blocked */ }
  return { backend: saved.backend || "all", fits: saved.fits !== false, source: saved.source || "" };
})();
function saveFilters() { try { localStorage.setItem("localcua.filters", JSON.stringify(FLT)); } catch (_) { /* ignore */ } }

function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function renderSetup() {
  const st = S.state;
  const sys = st.system;
  const sc = $("#system-card");
  sc.replaceChildren(
    el("div", { class: "row between" },
      el("h3", { text: "This Mac" }),
      el("button", { class: "btn ghost small", onclick: async () => { await api("/api/system/refresh", "POST"); refreshState(); } }, "Refresh")),
    el("div", { class: "sys" },
      el("div", {}, el("span", { class: "muted small", text: "Chip" }), el("b", { text: sys.chip || "?" })),
      el("div", {}, el("span", { class: "muted small", text: "Unified memory" }), el("b", { text: `${sys.ram_gb} GB` })),
      el("div", {}, el("span", { class: "muted small", text: "GPU may use" }),
        el("b", { text: `${sys.gpu_limit_gb} GB` }),
        el("span", { class: "muted small", text: sys.gpu_limit_raised ? "raised" : "macOS default" })),
      el("div", {}, el("span", { class: "muted small", text: "llama.cpp (GGUF)" }),
        el("b", { text: sys.llama_server ? "installed" : "missing" })),
      el("div", {}, el("span", { class: "muted small", text: "mlx-vlm (MLX)" }),
        el("b", { text: st.mlx_available ? "installed" : sys.apple_silicon ? "missing" : "needs Apple Silicon" }))),
  );
  const actions = el("div", { class: "row wrap", style: "margin-top:12px" });
  if (!sys.llama_server && sys.is_mac) {
    actions.append(el("button", { class: "btn primary small", onclick: () => install("/api/system/install-llama") }, "Install llama.cpp (Homebrew)"));
  }
  if (sys.apple_silicon && !st.mlx_available) {
    actions.append(el("button", { class: "btn small", onclick: () => install("/api/system/install-mlx") }, "Install MLX support (mlx-vlm)"));
  }
  if (sys.is_mac && sys.suggested_gpu_limit_mb / 1024 > sys.gpu_limit_gb + 0.5) {
    actions.append(el("button", {
      class: "btn small", onclick: async () => {
        try { const r = await api("/api/system/gpu-limit", "POST", { mb: sys.suggested_gpu_limit_mb }); toast(r.message); refreshState(); }
        catch (e) { toast(e.message); }
      },
    }, `Let the GPU use ${(sys.suggested_gpu_limit_mb / 1024).toFixed(0)} GB (until restart)`));
  }
  if (actions.children.length) sc.append(actions);
  sc.append(el("pre", { class: "log hidden", id: "install-log" }));

  // filters
  $$("#flt-backend button").forEach((b) => b.classList.toggle("on", b.dataset.v === FLT.backend));
  $("#flt-fits").checked = FLT.fits;
  const sources = [...new Set(st.catalog.flatMap((m) => m.builds.map((b) => b.source)))].sort();
  const sel = $("#flt-source");
  sel.replaceChildren(el("option", { value: "" }, "All sources"), ...sources.map((x) => el("option", { value: x, selected: x === FLT.source }, x)));
  $("#hub-status").textContent = st.hub.refreshing ? "Checking Hugging Face…"
    : `Build list updated ${ago(st.hub.fetched_at)}${st.hub.error ? " (some repos unreachable)" : ""}`;

  $("#model-cards").replaceChildren(...st.catalog.map(renderModelCard));
  renderDownloads();
  showDownload(st.download || {});
  loadBench();
}

async function install(path) {
  try { await api(path, "POST"); $("#install-log").classList.remove("hidden"); }
  catch (e) { toast(e.message, 6000); }
}

$$("#flt-backend button").forEach((b) => b.addEventListener("click", () => { FLT.backend = b.dataset.v; saveFilters(); renderSetup(); }));
$("#flt-fits").addEventListener("change", (e) => { FLT.fits = e.target.checked; saveFilters(); renderSetup(); });
$("#flt-source").addEventListener("change", (e) => { FLT.source = e.target.value; saveFilters(); renderSetup(); });
$("#hub-refresh").addEventListener("click", async () => { await api("/api/models/refresh", "POST"); toast("Checking Hugging Face for new builds…"); setTimeout(refreshState, 400); });

function fitBadge(fit) {
  if (fit === "fits") return el("span", { class: "badge ok", text: "fits" });
  if (fit === "needs_raise") return el("span", { class: "badge warn", title: "Fits after letting the GPU use more memory (button above)", text: "raise limit" });
  return el("span", { class: "badge bad", text: "too large" });
}

async function useBuild(b) {
  try { await api("/api/models/use", "POST", { build_id: b.id }); refreshState(); } catch (e) { toast(e.message, 6000); }
}

async function downloadBuild(b) {
  if (b.fit === "too_large" && !confirm("This build is larger than the GPU memory available. It will likely fail to load or be very slow. Download anyway?")) return;
  if (b.backend === "mlx" && !S.state.mlx_available && !confirm("MLX builds need mlx-vlm (Install MLX support, above). Download now anyway?")) return;
  try { await api("/api/models/download", "POST", { build_id: b.id }); refreshState(); } catch (e) { toast(e.message, 6000); }
}

async function deleteBuild(b, gb) {
  if (!confirm(`Delete ${b.quant} (${b.source}) from disk${gb ? `, ${gb} GB` : ""}?`)) return;
  try { const r = await api("/api/models/delete", "POST", { build_id: b.id }); toast(`Deleted. Freed ${r.freed_gb} GB.`); refreshState(); }
  catch (e) { toast(e.message, 6000); }
}

function buildActions(b) {
  const busy = S.state.download?.state === "running";
  const box = el("div", { class: "row end" });
  if (b.selected) box.append(el("span", { class: "badge ok", text: "in use" }));
  else if (b.downloaded) box.append(el("button", { class: "btn small primary", onclick: () => useBuild(b) }, "Use"));
  else box.append(el("button", { class: "btn small", disabled: busy, onclick: () => downloadBuild(b) }, b.partial ? "Resume" : "Download"));
  if (b.downloaded || b.partial) box.append(el("button", { class: "icon-btn", title: "Delete from disk", onclick: () => deleteBuild(b) }, "Delete"));
  return box;
}

function renderModelCard(m) {
  const st = S.state;
  const rows = m.builds.filter((b) => (FLT.backend === "all" || b.backend === FLT.backend)
    && (!FLT.fits || b.fit !== "too_large" || b.downloaded || b.selected)
    && (!FLT.source || b.source === FLT.source));
  const recs = ["gguf", "mlx"].map((be) => m.builds.find((b) => b.id === m.recommended[be])).filter(Boolean);
  const table = el("table", {},
    el("thead", {}, el("tr", {}, ...["Build", "Source", "Format", "Download", "Needs", "", ""].map((h, i) => el("th", { class: i >= 3 && i <= 4 ? "num" : "", text: h })))),
    el("tbody", {}, ...rows.map((b) => el("tr", { class: b.selected ? "sel" : b.recommended ? "rec" : "" },
      el("td", {}, el("b", { text: b.quant }), b.quality ? el("span", { class: "muted small", text: ` ${b.quality}` }) : null,
        b.recommended ? el("span", { class: "badge accent", style: "margin-left:6px", text: "recommended" }) : null),
      el("td", { class: "small", text: b.source + (b.official ? " (official)" : "") }),
      el("td", {}, el("span", { class: `backend ${b.backend}`, text: b.backend === "mlx" ? "MLX" : "GGUF" })),
      el("td", { class: "num", text: `${b.download_gb.toFixed(1)} GB` }),
      el("td", { class: "num muted", text: `~${b.required_gb.toFixed(1)} GB` }),
      el("td", {}, fitBadge(b.fit)),
      el("td", {}, buildActions(b))))));
  const selected = m.builds.find((b) => b.selected);
  return el("div", { class: `card model${selected ? " selected" : ""}` },
    el("div", { class: "row between" }, el("h3", { text: m.name, style: "margin:0" }),
      el("span", { class: `badge ${m.commercial_use ? "" : "warn"}`, text: m.license })),
    el("div", { class: "muted small", text: m.architecture }),
    el("p", { text: m.summary }),
    m.note ? el("p", { class: "muted small", text: m.note }) : null,
    el("div", { class: "bench" }, ...Object.entries(m.benchmarks).map(([k, v]) => el("span", {}, `${k} `, el("b", { text: `${v}%` })))),
    recs.length ? el("div", { class: "recs" }, el("span", { class: "muted", text: "Best fit:" }),
      ...recs.map((b) => el("button", { class: "btn small ghost", onclick: () => (b.downloaded ? useBuild(b) : downloadBuild(b)) },
        `${b.backend === "mlx" ? "MLX" : "GGUF"} ${b.quant} · ${b.source} · ${b.download_gb.toFixed(1)} GB`))) : el("p", { class: "muted small", text: "No build fits this Mac's memory." }),
    el("div", { class: "muted small", text: `${rows.length} of ${m.builds.length} builds shown` }),
    rows.length ? el("div", { class: "builds" }, table) : null);
}

async function loadBench() {
  let data;
  try { data = await api("/api/models/bench"); } catch (_) { return; }
  S.benchHistory = data.history;
  renderBench(data.current, data.history);
}

function renderBench(current, history) {
  const box = $("#bench");
  const status = current?.state === "running" ? `Benchmarking ${current.quant || ""}: step ${current.steps_done} of ${current.steps}…`
    : current?.state === "error" ? `Benchmark failed: ${current.error}` : "";
  const rows = (history || S.benchHistory || []).slice(0, 12);
  const best = rows.reduce((b, r) => (r.warm_step_s && (!b || r.warm_step_s < b.warm_step_s) ? r : b), null);
  box.replaceChildren(...[
    status ? el("p", { class: "muted small", text: status }) : null,
    rows.length ? el("div", { class: "builds", style: "margin-top:12px" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["Build", "Format", "First step", "Later steps", "Steps/min", "First token", "Generate", "When"]
        .map((h, i) => el("th", { class: i >= 2 && i <= 6 ? "num" : "", text: h })))),
      el("tbody", {}, ...rows.map((r) => el("tr", { class: r === best ? "sel" : "" },
        el("td", {}, el("b", { text: `${r.model_name} ${r.quant}` }), el("span", { class: "muted small", text: r.source ? ` · ${r.source}` : "" })),
        el("td", {}, el("span", { class: `backend ${r.backend}`, text: r.backend === "mlx" ? "MLX" : r.backend === "gguf" ? "GGUF" : r.backend })),
        el("td", { class: "num", text: r.cold_step_s != null ? `${r.cold_step_s} s` : "–" }),
        el("td", { class: "num", text: r.warm_step_s != null ? `${r.warm_step_s} s` : "–" }),
        el("td", { class: "num", text: r.steps_per_minute ?? "–" }),
        el("td", { class: "num", text: r.first_token_s != null ? `${r.first_token_s} s` : "–" }),
        el("td", { class: "num", text: r.generate_tps ? `${r.generate_tps} tok/s` : "–" }),
        el("td", { class: "small muted", text: ago(r.when) })))))) : null,
    rows.length ? el("p", { class: "muted small", text: "Each run times a few real agent steps (system prompt, tools, a fresh full-size screenshot, thinking on). Later steps reuse the prompt cache, as the agent does. The fastest build is highlighted." }) : null,
  ].filter(Boolean));
}

$("#bench-btn").addEventListener("click", async () => {
  try { await api("/api/models/bench", "POST", { steps: 3 }); toast("Benchmark started: about a minute."); }
  catch (e) { toast(e.message, 6000); }
});

function renderDownloads() {
  const rows = S.state.downloads || [];
  const total = rows.reduce((a, r) => a + r.disk_gb, 0);
  $("#downloads-total").textContent = rows.length ? `${total.toFixed(1)} GB on disk` : "";
  $("#downloads-list").replaceChildren(...(rows.length ? rows.map((r) => {
    const b = { ...r.build, downloaded: r.complete, partial: r.partial, selected: r.selected };
    return el("div", { class: "item" },
      el("div", { class: "grow" },
        el("div", {}, el("b", { text: `${r.model_name} · ${b.quant}` }), " ",
          el("span", { class: `backend ${b.backend}`, text: b.backend === "mlx" ? "MLX" : "GGUF" }), " ",
          r.selected ? el("span", { class: "badge ok", text: "in use" }) : null,
          !r.complete ? el("span", { class: "badge warn", text: r.partial ? "partial" : "missing files" }) : null),
        el("div", { class: "meta", text: `${b.source} · ${b.repo} · ${r.disk_gb.toFixed(1)} GB on disk` })),
      el("div", { class: "row" },
        r.complete && !r.selected ? el("button", { class: "btn small primary", onclick: () => useBuild(b) }, "Use") : null,
        !r.complete ? el("button", { class: "btn small", disabled: S.state.download?.state === "running", onclick: () => downloadBuild(b) }, "Resume") : null,
        el("button", { class: "btn small danger ghost", onclick: () => deleteBuild(b, r.disk_gb.toFixed(1)) }, "Delete")));
  }) : [el("p", { class: "muted", text: "Nothing downloaded yet. Pick a build below." })]));
}

function showDownload(dl) {
  const card = $("#download-card");
  if (!dl || dl.state === "idle" || !dl.state) { card.classList.add("hidden"); return; }
  card.classList.remove("hidden");
  const pct = dl.total ? Math.min(100, (100 * dl.done) / dl.total) : 0;
  $("#dl-bar").style.width = `${pct.toFixed(1)}%`;
  const name = `${modelName(dl.model_id)} ${dl.quant || ""} (${dl.source || ""})`;
  const titles = { running: `Downloading ${name}`, done: `Downloaded ${name}`, cancelled: `Paused ${name}`, error: "Download failed" };
  $("#dl-title").textContent = titles[dl.state] || dl.state;
  $("#dl-text").textContent = dl.state === "error" ? dl.error
    : `${dl.label || ""}  ${dl.total ? `${fmtGB(dl.done)} / ${fmtGB(dl.total)} GB (${pct.toFixed(1)}%)` : ""}`;
  $("#dl-cancel").classList.toggle("hidden", dl.state !== "running");
}
$("#dl-cancel").addEventListener("click", () => api("/api/models/download/cancel", "POST"));
$("#server-start").addEventListener("click", async () => { await api("/api/server/start", "POST"); toast("Starting the model server…"); });
$("#server-stop").addEventListener("click", async () => { await api("/api/server/stop", "POST"); refreshState(); });
$("#server-log-btn").addEventListener("click", async () => {
  const pre = $("#server-log");
  if (!pre.classList.contains("hidden")) { pre.classList.add("hidden"); return; }
  const r = await api("/api/server/log?lines=120");
  pre.textContent = r.log || "(empty)";
  pre.classList.remove("hidden");
  pre.scrollTop = pre.scrollHeight;
});

/* ---------------- permissions ---------------- */
const OS_PERMS = [
  ["screen", "Screen Recording", "Lets the agent take screenshots."],
  ["accessibility", "Accessibility", "Lets the agent move the mouse and type."],
  ["automation", "Automation (optional)", "Lets the agent read the current URL from Safari or Chrome, so it learns per website. Open the browser, then click Grant."],
  ["input", "Input Monitoring (optional)", "Enables the Esc-Esc kill switch."],
];

function renderPermissions() {
  const st = S.state;
  const os = st.os_permissions;
  const box = $("#os-perms");
  if (!os) {
    box.replaceChildren(el("p", { class: "muted", text: "Not on macOS: the agent drives a simulated screen." }));
  } else {
    box.replaceChildren(...OS_PERMS.map(([key, name, help]) => {
      const known = key in os;
      const ok = os[key];
      return el("div", { class: "perm-row" },
        el("div", {}, el("b", { text: name }), " ", known ? el("span", { class: `badge ${ok ? "ok" : "bad"}`, text: ok ? "granted" : "missing" }) : null,
          el("div", { class: "muted small", text: help })),
        el("button", { class: "btn small", onclick: () => api("/api/os-permissions/request", "POST", { kind: key }).then((r) => { toast(r.message, 6000); refreshState(); }) },
          known && ok ? "Open settings" : "Grant"));
    }));
  }
  const p = st.settings.permissions;
  $("#caps").replaceChildren(...Object.entries(st.capabilities).map(([cap, label]) => {
    const seg = el("div", { class: "seg" });
    for (const pol of ["allow", "ask", "deny"]) {
      seg.append(el("button", {
        type: "button", class: `${pol}${p[cap] === pol ? " on" : ""}`, "data-cap": cap, "data-pol": pol,
        onclick: (e) => { $$(`button[data-cap=${cap}]`, seg).forEach((b) => b.classList.remove("on")); e.target.classList.add("on"); },
      }, pol[0].toUpperCase() + pol.slice(1)));
    }
    const help = (st.capability_help || {})[cap];
    return el("div", { class: "perm-row" },
      el("div", {}, el("span", { text: label }), help ? el("div", { class: "muted small", text: help }) : null),
      seg);
  }));
  $("#confirm-every").checked = p.confirm_every_action;
  $("#allowed-paths").value = p.allowed_paths.join("\n");
  $("#blocked-apps").value = p.blocked_apps.join("\n");
}

$("#save-perms").addEventListener("click", async () => {
  const perms = {};
  $$("#caps .seg button.on").forEach((b) => { perms[b.dataset.cap] = b.dataset.pol; });
  perms.confirm_every_action = $("#confirm-every").checked;
  perms.allowed_paths = $("#allowed-paths").value.split("\n").map((s) => s.trim()).filter(Boolean);
  perms.blocked_apps = $("#blocked-apps").value.split("\n").map((s) => s.trim()).filter(Boolean);
  try { await api("/api/settings", "PUT", { permissions: perms }); toast("Permissions saved. They apply from the next task."); refreshState(); }
  catch (e) { toast(e.message); }
});

/* ---------------- settings ---------------- */
const SETTINGS_FIELDS = {
  agent: [
    ["max_steps", "Max steps per task", "number"],
    ["temperature", "Temperature (blank = the model's recommended)", "optnumber", 0.05],
    ["thinking", "Think before each step (recommended)", "bool"],
    ["reasoning_effort", "Reasoning effort (Holo4 27B, Qwen3.8, Inkling)", ["low", "medium", "xhigh"]],
    ["max_images", "Screenshots kept in context (≤3)", "number"],
    ["screenshot_max_width", "Screenshot width sent to the model (px)", "number"],
    ["settle_seconds", "Wait after each action (s)", "number", 0.1],
    ["cache_friendly_trim", "Evict screenshots in pairs (faster on llama.cpp)", "bool"],
    ["stream", "Stream thinking live", "bool"],
    ["detect_browser_url", "Read the browser URL to learn per website", "bool"],
    ["hide_window_while_running", "Hide the localcua window while the agent acts", "bool"],
    ["notify", "Notifications for approvals and questions", "bool"],
    ["save_screenshots", "Save every screenshot to disk", "bool"],
    ["save_chats", "Save chats on this Mac (~/.localcua/chats)", "bool"],
    ["tool_choice", "tool_choice", ["required", "auto"]],
    ["scout_sites", "Scout a website (read-only) before the first task on it", ["ask", "auto", "off"]],
    ["scout_steps", "Actions per scouting run", "number"],
    ["scout_sitemap", "When scouting, read the site's public sitemap", "bool"],
  ],
  learning: [
    ["enabled", "Learn and recall memory", "bool"],
    ["learn_from_unrated_success", "Learn from runs you have not rated", "bool"],
    ["max_memory_chars", "Memory budget in the prompt (characters)", "number"],
  ],
  browser: [
    ["enabled", "Give the agent its own browser (Playwright)", "bool"],
    ["channel", "Browser", ["chromium", "chrome", "msedge"]],
    ["headless", "Hide its window (the agent works on sites while you use the screen)", "bool"],
  ],
  office: [
    ["enabled", "Word, PowerPoint and Excel tools", "bool"],
    ["folder", "Save new documents in (inside your allowed folders)", "text"],
    ["offer", "Offer the tools", ["auto", "always"]],
  ],
  server: [
    ["port", "llama-server port", "number"],
    ["ctx_size", "Context size (tokens)", "number"],
    ["autostart", "Start the model with the app", "bool"],
    ["binary", "llama-server path (blank = auto)", "text"],
    ["extra_args", "Extra llama-server arguments (space separated)", "list"],
    ["external_base_url", "External server base URL (e.g. http://localhost:1234/v1)", "text"],
    ["external_model_name", "External server model name", "text"],
  ],
};

const DECIDERS = {
  replay: ["Replay", "Fast-forwards through a task done before, control by control. No model call."],
  local: ["Local choice", "The local model picks the next control from a text list of the screen: no screenshot, no thinking, a few output tokens."],
  jev: ["Jev (TypeSafe, hosted)", "A decision model that returns typed choices with calibrated confidence. Sends control labels and visible text of the frontmost app to TypeSafe; needs an API key."],
};
const DECISION_FIELDS = [
  ["max_fast_in_row", "Holo4 checks in after this many fast steps", "number"],
  ["ax_max_elements", "Max controls listed per screen", "number"],
  ["text_helper", "Who writes text for typing", ["local", "none"]],
  ["local_base_url", "Local decider server (blank = the Holo4 server)", "text"],
  ["local_model", "Local decider model name (blank = Holo4)", "text"],
  ["jev_api_key", "TypeSafe API key (or TYPESAFE_API_KEY)", "password"],
  ["jev_model", "Jev model", "text"],
  ["jev_send_text", "Send visible text to Jev (more context, less privacy)", "bool"],
];

function renderDecisions() {
  const d = S.state.settings.decisions;
  $("#fd-enabled").checked = d.enabled;
  const builtins = Object.keys(DECIDERS);
  const order = [...d.chain.filter((n) => builtins.includes(n)), ...builtins.filter((n) => !d.chain.includes(n))];
  const box = $("#fd-chain");
  box.replaceChildren(...order.map((name) => {
    const on = d.chain.includes(name);
    const row = el("div", { class: `chain-row${on ? "" : " off"}`, "data-name": name },
      el("input", { type: "checkbox", checked: on, onchange: (e) => row.classList.toggle("off", !e.target.checked) }),
      el("div", {}, el("b", { text: DECIDERS[name][0] }), el("div", { class: "muted small", text: DECIDERS[name][1] })),
      el("label", { class: "small muted" }, "act at ≥ ",
        el("input", { type: "number", step: "0.01", min: "0", max: "1", style: "width:70px", "data-threshold": name,
          value: d.thresholds[name] ?? d.threshold })),
      el("div", { class: "order" },
        el("button", { class: "icon-btn", type: "button", title: "Earlier", onclick: () => { if (row.previousSibling) box.insertBefore(row, row.previousSibling); } }, "↑"),
        el("button", { class: "icon-btn", type: "button", title: "Later", onclick: () => { if (row.nextSibling) box.insertBefore(row.nextSibling, row); } }, "↓")));
    return row;
  }));
  $("#fd-plugins").value = d.chain.filter((n) => n.startsWith("plugin:")).join("\n");
  $("#set-decisions").replaceChildren(...DECISION_FIELDS.map(([key, label, type]) => {
    const id = `fd-${key}`;
    const val = d[key];
    if (type === "bool") return el("label", { class: "check" }, el("input", { type: "checkbox", id, checked: !!val }), label);
    if (Array.isArray(type)) return el("label", {}, label, el("select", { id }, ...type.map((o) => el("option", { value: o, selected: o === val }, o))));
    return el("label", {}, label, el("input", { id, type: type === "number" ? "number" : type, value: val ?? "", autocomplete: "off" }));
  }));
  loadDecisionStats();
}

function decisionsPatch() {
  const patch = { enabled: $("#fd-enabled").checked, thresholds: {} };
  const chain = [];
  $$("#fd-chain .chain-row").forEach((row) => { if ($("input[type=checkbox]", row).checked) chain.push(row.dataset.name); });
  $$("#fd-chain [data-threshold]").forEach((i) => { patch.thresholds[i.dataset.threshold] = Number(i.value); });
  const plugins = $("#fd-plugins").value.split("\n").map((s) => s.trim()).filter((s) => s.startsWith("plugin:"));
  patch.chain = [...chain, ...plugins];
  for (const [key, , type] of DECISION_FIELDS) {
    const node = $(`#fd-${key}`);
    patch[key] = type === "bool" ? node.checked : type === "number" ? Number(node.value) : node.value;
  }
  return patch;
}

async function loadDecisionStats() {
  let data;
  try { data = await api("/api/decisions"); } catch (_) { return; }
  const rows = data.stats.map((s) => el("tr", {},
    el("td", { text: (DECIDERS[s.decider] || [s.decider])[0] }),
    el("td", { class: "num", text: s.proposals }),
    el("td", { class: "num", text: s.executed }),
    el("td", { class: "num", text: s.proposals ? `${Math.round((100 * s.executed) / s.proposals)}%` : "–" }),
    el("td", { class: "num", text: s.proposals ? `${Math.round(s.total_ms / s.proposals)} ms` : "–" }),
    el("td", { class: "num", text: s.errors })));
  const notes = [];
  if (!data.ax_available) notes.push("This screen has no Accessibility view, so fast decisions are inactive here.");
  if (S.state.settings.decisions.chain.includes("jev") && !data.jev_key_set) notes.push("Jev is in the chain but has no API key.");
  $("#fd-stats").replaceChildren(
    ...notes.map((n) => el("p", { class: "muted small", text: n })),
    rows.length ? el("table", { class: "stats-table" },
      el("thead", {}, el("tr", {}, ...["Decider", "Proposals", "Acted", "Acted %", "Avg latency", "Errors"].map((h, i) => el("th", { class: i ? "num" : "", text: h })))),
      el("tbody", {}, ...rows)) : el("p", { class: "muted small", text: "No fast decisions yet." }));
}

$("#fd-preview-btn").addEventListener("click", async () => {
  const pre = $("#fd-preview");
  try {
    const r = await api("/api/decisions/preview");
    pre.textContent = `${r.app}${r.title ? " — " + r.title : ""}\n` + r.elements.map((e) => `[${e.index}] ${e.role}: ${e.label}${e.value ? `  = ${e.value}` : ""}`).join("\n");
  } catch (e) { pre.textContent = e.message; }
  pre.classList.remove("hidden");
});

function renderSettings() {
  renderDecisions();
  const s = S.state.settings;
  for (const [section, fields] of Object.entries(SETTINGS_FIELDS)) {
    const box = $(`#set-${section}`);
    box.replaceChildren(...fields.map(([key, label, type, step]) => {
      const val = s[section][key];
      const id = `set-${section}-${key}`;
      if (type === "bool") return el("label", { class: "check" }, el("input", { type: "checkbox", id, checked: !!val }), label);
      let input;
      if (Array.isArray(type)) input = el("select", { id }, ...type.map((o) => el("option", { value: o, selected: o === val }, o)));
      else input = el("input", { id, type: type === "number" || type === "optnumber" ? "number" : "text", step: step || null, value: type === "list" ? (val || []).join(" ") : (val ?? "") });
      return el("label", {}, label, input);
    }));
  }
}

$("#save-settings").addEventListener("click", async () => {
  const patch = {};
  for (const [section, fields] of Object.entries(SETTINGS_FIELDS)) {
    patch[section] = {};
    for (const [key, , type] of fields) {
      const node = $(`#set-${section}-${key}`);
      let v;
      if (type === "bool") v = node.checked;
      else if (type === "number") v = Number(node.value);
      else if (type === "optnumber") v = node.value.trim() === "" ? null : Number(node.value);
      else if (type === "list") v = node.value.split(/\s+/).filter(Boolean);
      else v = node.value;
      patch[section][key] = v;
    }
  }
  patch.decisions = decisionsPatch();
  try { await api("/api/settings", "PUT", patch); toast("Settings saved."); refreshState(); }
  catch (e) { toast(e.message, 6000); }
});

/* ---------------- skills ---------------- */
async function loadSkills() {
  const [skills, instr] = await Promise.all([api("/api/skills"), api("/api/instructions")]);
  $("#instructions").value = instr.text;
  const list = $("#skills-list");
  if (!skills.length) { list.replaceChildren(el("p", { class: "muted", text: "No skills yet." })); return; }
  list.replaceChildren(...skills.map((s) => el("div", { class: `item${s.enabled ? "" : " off"}` },
    el("div", { class: "grow" },
      el("div", {}, el("b", { text: s.name }), " ", s.always ? el("span", { class: "badge accent", text: "always" }) : null,
        s.enabled ? null : el("span", { class: "badge", text: "disabled" })),
      el("div", { class: "muted small", text: s.description }),
      (s.apps.length || s.sites.length) ? el("div", { class: "meta", text: [...s.apps, ...s.sites].join(" · ") }) : null),
    el("button", { class: "btn small", onclick: () => editSkill(s) }, "Edit"))));
}

function editSkill(s) {
  S.editingSkill = s ? s.name : null;
  $("#skill-editor").classList.remove("hidden");
  $("#skill-editor-title").textContent = s ? `Edit ${s.name}` : "New skill";
  $("#sk-name").value = s?.name || "";
  $("#sk-desc").value = s?.description || "";
  $("#sk-apps").value = (s?.apps || []).join(", ");
  $("#sk-sites").value = (s?.sites || []).join(", ");
  $("#sk-always").checked = !!s?.always;
  $("#sk-enabled").checked = s ? !!s.enabled : true;
  $("#sk-body").value = s?.body || "";
  $("#sk-delete").classList.toggle("hidden", !s);
  $("#skill-editor").scrollIntoView({ behavior: "smooth" });
}
$("#new-skill").addEventListener("click", () => editSkill(null));
$("#sk-cancel").addEventListener("click", () => $("#skill-editor").classList.add("hidden"));
$("#sk-delete").addEventListener("click", async () => {
  if (!S.editingSkill || !confirm(`Delete skill ${S.editingSkill}?`)) return;
  await api(`/api/skills/${encodeURIComponent(S.editingSkill)}`, "DELETE");
  $("#skill-editor").classList.add("hidden");
  loadSkills();
});
$("#sk-save").addEventListener("click", async () => {
  const body = {
    name: $("#sk-name").value.trim(), description: $("#sk-desc").value.trim(),
    apps: $("#sk-apps").value, sites: $("#sk-sites").value, always: $("#sk-always").checked,
    enabled: $("#sk-enabled").checked, body: $("#sk-body").value,
  };
  if (!body.name) { toast("Give the skill a name."); return; }
  try {
    await api(`/api/skills/${encodeURIComponent(S.editingSkill || "_new")}`, "PUT", body);
    $("#skill-editor").classList.add("hidden");
    toast("Skill saved.");
    loadSkills();
  } catch (e) { toast(e.message); }
});
$("#save-instructions").addEventListener("click", async () => {
  await api("/api/instructions", "PUT", { text: $("#instructions").value });
  toast("Instructions saved. They apply from the next task.");
});

/* ---------------- memory ---------------- */
let memTimer;
$("#mem-q").addEventListener("input", () => { clearTimeout(memTimer); memTimer = setTimeout(loadMemory, 250); });
$("#mem-kind").addEventListener("change", loadMemory);

async function loadMemory() {
  const q = encodeURIComponent($("#mem-q").value.trim());
  const kind = $("#mem-kind").value;
  const [mem, eps] = await Promise.all([api(`/api/memory?kind=${kind}&q=${q}`), api("/api/episodes?limit=30")]);
  const k = mem.stats.knowledge;
  $("#mem-stats").replaceChildren(
    ...[["Playbooks", k.playbook || 0], ["Facts", k.fact || 0], ["Lessons", k.lesson || 0], ["Runs", mem.stats.episodes], ["👍 / 👎", `${mem.stats.thumbs_up} / ${mem.stats.thumbs_down}`]]
      .map(([label, v]) => el("div", { class: "stat" }, el("b", { text: v }), el("span", { class: "muted small", text: label }))));
  const list = $("#mem-list");
  if (!mem.items.length) {
    list.replaceChildren(el("p", { class: "muted", text: "Nothing learned yet. Run some tasks and rate them 👍 or 👎; the agent writes playbooks, facts and lessons here." }));
  } else {
    let scope = null;
    const nodes = [];
    for (const it of mem.items) {
      if (it.scope !== scope) { scope = it.scope; nodes.push(el("div", { class: "scope-head", text: scope })); }
      nodes.push(memoryItem(it));
    }
    list.replaceChildren(...nodes);
  }
  $("#episodes").replaceChildren(...(eps.length ? eps.map(episodeRow) : [el("p", { class: "muted", text: "No runs yet." })]));
  const dec = await api("/api/decisions");
  $("#traces").replaceChildren(...(dec.traces.length ? dec.traces.map(traceRow)
    : [el("p", { class: "muted", text: "No replays yet. Successful runs whose clicks hit labelled controls are saved here." })]));
}

function traceRow(t) {
  const steps = t.steps.map((s, i) => `${i + 1}. ${s.op}${s.label ? ` ${s.role.replace("AX", "")} “${s.label}”` : ""}${s.text ? ` ← “${s.text}”` : ""}${s.keys ? ` ${s.keys}` : ""}${s.name ? ` ${s.name}` : ""}${s.url ? ` ${s.url}` : ""}`).join("\n");
  const body = el("div", { class: "body hidden mono", text: steps });
  return el("div", { class: `item${t.disabled ? " off" : ""}` },
    el("div", { class: "grow" },
      el("div", {}, el("b", { text: t.task }), " ", el("span", { class: `badge ${t.trusted ? "ok" : ""}`, text: t.trusted ? "trusted" : "same request only" })),
      el("div", { class: "meta", text: `${t.steps.length} steps · 👍 ${t.successes} · misses/👎 ${t.failures}${t.scopes.length ? " · " + t.scopes.join(", ") : ""}` }),
      body),
    el("div", { class: "row" },
      el("button", { class: "icon-btn", onclick: () => body.classList.toggle("hidden") }, "Steps"),
      el("button", { class: "icon-btn", onclick: async () => { if (confirm("Forget this replay?")) { await api(`/api/traces/${t.id}`, "DELETE"); loadMemory(); } } }, "Forget")));
}

function memoryItem(it) {
  const body = el("div", { class: "body", text: it.body });
  const kindClass = { playbook: "accent", fact: "", lesson: "warn" }[it.kind];
  const node = el("div", { class: `item${it.disabled ? " off" : ""}` },
    el("div", { class: "grow" },
      el("div", {}, el("span", { class: `badge ${kindClass}`, text: it.kind }), " ", el("b", { text: it.kind === "fact" ? "" : it.title }),
        it.pinned ? el("span", { class: "badge accent", text: "always recalled" }) : null),
      body,
      el("div", { class: "meta", text: `used ${it.uses}× · 👍 ${it.successes} · 👎 ${it.failures} · from ${it.source}` })),
    el("div", { class: "row" },
      el("button", { class: "icon-btn", title: "Edit", onclick: async () => {
        const text = prompt("Edit memory", it.body);
        if (text === null) return;
        await api(`/api/memory/${it.id}`, "PATCH", { body: text });
        loadMemory();
      } }, "Edit"),
      el("button", { class: "icon-btn", title: "Always recall", onclick: async () => { await api(`/api/memory/${it.id}`, "PATCH", { pinned: !it.pinned }); loadMemory(); } }, it.pinned ? "Unpin" : "Pin"),
      el("button", { class: "icon-btn", onclick: async () => { await api(`/api/memory/${it.id}`, "PATCH", { disabled: !it.disabled }); loadMemory(); } }, it.disabled ? "Enable" : "Disable"),
      el("button", { class: "icon-btn", onclick: async () => { if (confirm("Forget this?")) { await api(`/api/memory/${it.id}`, "DELETE"); loadMemory(); } } }, "Forget")));
  return node;
}

function episodeRow(ep) {
  const status = { answered: "ok", failed: "bad", stopped: "warn", step_limit: "warn" }[ep.status] || "";
  return el("div", { class: "item" },
    el("div", { class: "grow" },
      el("div", { text: ep.task }),
      el("div", { class: "meta" }, el("span", { class: `badge ${status}`, text: ep.status }), ` ${ep.steps} steps`,
        ep.scopes.length ? ` · ${ep.scopes.join(", ")}` : "", ep.learned ? " · learned" : "")),
    el("div", { class: "row" }, ratingButtons(ep.id, ep.rating, true)));
}

$("#mem-add").addEventListener("click", async () => {
  const body = $("#mem-new-body").value.trim();
  if (!body) return;
  try {
    await api("/api/memory", "POST", { kind: $("#mem-new-kind").value, scope: $("#mem-new-scope").value.trim() || "general", body, pinned: $("#mem-new-pin").checked });
    $("#mem-new-body").value = "";
    toast("Saved to memory.");
    loadMemory();
  } catch (e) { toast(e.message); }
});

/* ---------------- chat ---------------- */
let messages = $("#messages");  // swapped while a saved chat is rendered
const input = $("#input");

function scrollChat() { messages.scrollTop = messages.scrollHeight; }
function hideEmpty() { const e = $("#chat-empty", messages); if (e) e.classList.add("hidden"); }

function setRunning(running) {
  if (S.replaying) return;
  S.running = running;
  $("#send").classList.toggle("hidden", running);
  $("#stop").classList.toggle("hidden", !running);
}

$("#composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || S.running) return;
  input.value = "";
  autosize();
  try { await api("/api/chat", "POST", { text }); setRunning(true); }
  catch (err) { toast(err.message, 6000); input.value = text; }
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); }
});
function autosize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 200)}px`; }
input.addEventListener("input", autosize);
$("#stop").addEventListener("click", () => api("/api/chat/stop", "POST"));
$("#new-chat").addEventListener("click", async () => {
  showLive();
  try { await api("/api/chat/new", "POST"); } catch (e) { toast(e.message); }
});

/* ---------------- saved chats ---------------- */
const savedBox = $("#chat-saved");

function showLive() {
  savedBox.classList.add("hidden");
  savedBox.replaceChildren();
  $("#messages").classList.remove("hidden");
  $("#composer").classList.remove("hidden");
  $("#saved-chats").textContent = "Saved chats";
}

function showSaved(...children) {
  $("#messages").classList.add("hidden");
  $("#composer").classList.add("hidden");
  savedBox.replaceChildren(...children);
  savedBox.classList.remove("hidden");
  savedBox.scrollTop = 0;
  $("#saved-chats").textContent = "Back to chat";
}

async function openChatList() {
  const chats = await api("/api/chats");
  if (!chats.length) {
    showSaved(el("div", { class: "empty" }, el("h2", { text: "No saved chats" }),
      el("p", { class: "muted", text: S.state.settings.agent.save_chats
        ? "Chats are saved in ~/.localcua/chats on this Mac as you go."
        : "Saving chats is off. Turn it on in Settings." })));
    return;
  }
  showSaved(el("div", { class: "card" }, ...chats.map((c) => {
    const current = c.id === S.state.chat_id;
    return el("div", { class: "item" },
      el("div", { class: "grow" }, el("b", { text: c.title }), " ", current ? el("span", { class: "badge accent", text: "current" }) : null,
        el("div", { class: "meta", text: `${new Date(c.updated * 1000).toLocaleString()} · ${c.messages} message${c.messages === 1 ? "" : "s"}` })),
      el("div", { class: "row" },
        el("button", { class: "btn small", onclick: () => (current ? showLive() : openChat(c)) }, "Open"),
        el("button", { class: "btn small danger ghost", onclick: async () => {
          if (!confirm("Delete this saved chat from this Mac?")) return;
          await api(`/api/chats/${c.id}`, "DELETE");
          openChatList();
        } }, "Delete")));
  })));
}

async function openChat(c) {
  const { events } = await api(`/api/chats/${c.id}`);
  const live = [messages, S.run];
  const box = el("div");
  messages = box; S.run = null; S.replaying = true;
  try { events.forEach(handle); } finally { [messages, S.run] = live; S.replaying = false; }
  $$("[data-req] button, [data-req] input", box).forEach((b) => { b.disabled = true; });
  showSaved(el("div", { class: "muted small", text: `Saved chat from ${new Date(c.started * 1000).toLocaleString()} (read only)` }),
    ...box.childNodes);
}

$("#saved-chats").addEventListener("click", () => {
  if (savedBox.classList.contains("hidden")) openChatList().catch((e) => toast(e.message));
  else showLive();
});

function newRunCard(ev) {
  hideEmpty();
  const steps = el("div", { class: "run-steps" });
  const img = el("img", { alt: "Latest screenshot" });
  const shot = el("div", { class: "run-shot hidden" }, img);
  const status = el("span", { class: "muted", text: "Starting…" });
  const card = el("div", { class: "run" },
    el("div", { class: "run-head" }, el("b", { text: "Working" }), status),
    el("div", { class: "run-body" }, steps, shot));
  messages.append(card);
  S.run = { card, steps, img, shot, status, thinking: null, lastStep: null, episode: ev.episode_id };
  scrollChat();
}

function ensureRun(ev) { if (!S.run) newRunCard(ev || {}); return S.run; }

function stepRow(ev) {
  const a = ev.args || {};
  const label = TOOL_LABEL[ev.tool] || ev.tool;
  let detail = (a.ref !== undefined ? `[${a.ref}] ` : "") + (a.element || a.text || a.option || a.keys || a.url || a.filename || a.template || a.name || a.command || a.script || a.path || a.question || a.fact || a.direction || "");
  if (ev.tool === "type" && a.press_enter) detail += " ⏎";
  const fast = ev.fast ? el("span", { class: "fast", title: `${ev.fast.note || ""} ${ev.fast.latency_ms} ms`, text: `⚡ ${ev.fast.decider} ${Math.round(ev.fast.confidence * 100)}%` }) : null;
  return el("div", { class: `step${ev.scout ? " scout" : ""}` }, el("span", { class: "n", text: ev.scout ? `🔍${ev.step}` : ev.step }),
    el("div", {}, el("span", { class: "tool", text: label }), fast, " ", el("span", { text: String(detail).slice(0, 160) }), el("div", { class: "res" })));
}

function requestCard(ev, kind) {
  if (!S.replaying) showLive();  // the agent is waiting on you: bring the live chat back
  const run = ensureRun(ev);
  const box = el("div", { class: "request", "data-req": ev.request_id });
  if (kind === "approval") {
    box.append(el("b", { text: `Allow ${ev.title}?` }), el("pre", { text: ev.detail }),
      el("div", { class: "row" },
        el("button", { class: "btn primary small", onclick: () => resolveReq(ev.request_id, { approved: true }) }, "Allow"),
        el("button", { class: "btn small", onclick: () => resolveReq(ev.request_id, { approved: false }) }, "Deny")));
  } else {
    const field = el("input", { placeholder: "Your answer…" });
    const send = () => resolveReq(ev.request_id, { text: field.value });
    field.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
    box.append(el("b", { text: "The agent asks:" }), el("div", { text: ev.question, style: "margin:4px 0 8px" }),
      el("div", { class: "row" }, field, el("button", { class: "btn primary small", onclick: send }, "Reply")));
    setTimeout(() => field.focus(), 50);
  }
  run.steps.append(box);
  run.steps.scrollTop = run.steps.scrollHeight;
  scrollChat();
}

async function resolveReq(id, body) {
  try { await api(`/api/requests/${id}`, "POST", body); } catch (e) { toast(e.message); }
}

function ratingButtons(episodeId, rating = 0, compact = false) {
  const wrap = el("div", { class: "feedback" });
  const up = el("button", { class: `btn small${rating > 0 ? " on" : ""}`, title: "This worked: learn from it" }, "👍");
  const down = el("button", { class: `btn small${rating < 0 ? " on" : ""}`, title: "This did not work" }, "👎");
  const fix = el("div", { class: "row hidden grow" },
    el("input", { placeholder: "What should it have done? This becomes a lesson…", class: "grow" }),
    el("button", { class: "btn small primary" }, "Teach"));
  up.addEventListener("click", async () => {
    await api(`/api/episodes/${episodeId}/feedback`, "POST", { rating: 1 });
    up.classList.add("on"); down.classList.remove("on"); fix.classList.add("hidden");
    toast("Thanks. The agent will turn this run into a playbook.");
  });
  down.addEventListener("click", async () => {
    await api(`/api/episodes/${episodeId}/feedback`, "POST", { rating: -1 });
    down.classList.add("on"); up.classList.remove("on");
    if (!compact) { fix.classList.remove("hidden"); $("input", fix).focus(); }
  });
  $("button", fix).addEventListener("click", async () => {
    const correction = $("input", fix).value.trim();
    if (!correction) return;
    await api(`/api/episodes/${episodeId}/feedback`, "POST", { rating: -1, correction });
    fix.classList.add("hidden");
    toast("Lesson saved. The agent will use it next time.");
  });
  wrap.append(up, down);
  if (!compact) wrap.append(fix);
  return wrap;
}

function handle(ev) {
  switch (ev.type) {
    case "chat_reset":
      messages.replaceChildren(el("div", { class: "empty", id: "chat-empty" },
        el("h2", { text: "New chat" }), el("p", { class: "muted", text: "The agent starts fresh, but remembers what it learned." })));
      S.run = null;
      break;
    case "user_message":
      hideEmpty();
      messages.append(el("div", { class: "msg user", text: ev.text }));
      scrollChat();
      break;
    case "run_started":
      newRunCard(ev);
      setRunning(true);
      break;
    case "screenshot": {
      const run = ensureRun(ev);
      run.img.src = ev.image;
      run.shot.classList.remove("hidden");
      run.status.textContent = ev.scout ? `Scouting ${ev.scout} · ${ev.step} · thinking…` : `Step ${ev.step} · thinking…`;
      run.thinking = null;
      break;
    }
    case "thinking": {
      const run = ensureRun(ev);
      if (!run.thinking) { run.thinking = el("div", { class: "thinking" }); run.steps.append(run.thinking); }
      run.thinking.textContent = (run.thinking.textContent + ev.text).slice(-1200);
      run.steps.scrollTop = run.steps.scrollHeight;
      break;
    }
    case "note": {
      const run = ensureRun(ev);
      run.steps.append(el("div", { class: "note", text: ev.text }));
      break;
    }
    case "action": {
      const run = ensureRun(ev);
      run.lastStep = stepRow(ev);
      run.steps.append(run.lastStep);
      run.thinking = null;  // the next thinking belongs to the next step
      run.status.textContent = `${ev.scout ? `Scouting ${ev.scout} · ` : "Step "}${ev.step} · ${TOOL_LABEL[ev.tool] || ev.tool}`;
      run.steps.scrollTop = run.steps.scrollHeight;
      break;
    }
    case "action_result": {
      const run = ensureRun(ev);
      if (run.lastStep) $(".res", run.lastStep).textContent = [ev.result, ev.context].filter(Boolean).join(" · ").slice(0, 300);
      break;
    }
    case "scout_started": {
      const run = ensureRun(ev);
      run.steps.append(el("div", { class: "note" }, el("span", { class: "muted", text: `🔍 Scouting ${ev.domain} first: up to ${ev.steps} read-only actions`
        + (ev.sitemap_pages ? `, its sitemap lists ${ev.sitemap_pages} pages` : "") + "." })));
      break;
    }
    case "scout_finished": {
      const run = ensureRun(ev);
      run.steps.append(el("div", { class: "note" },
        el("span", { class: "muted", text: ev.rules.length ? `Saved ${ev.rules.length} rules for ${ev.domain} (${ev.pages} pages opened): ` : `Scouting ${ev.domain} found nothing to save.` }),
        ...ev.rules.map((t) => el("span", { class: "chip", text: t }))));
      run.steps.scrollTop = run.steps.scrollHeight;
      break;
    }
    case "file": {
      const run = ensureRun(ev);
      run.steps.append(el("div", { class: "note" }, el("span", { class: "muted", text: "📄 Saved " }),
        el("span", { class: "chip", text: ev.name, title: ev.path }), " ",
        el("button", { class: "btn small", onclick: () => api("/api/reveal", "POST", { path: ev.path }).catch((e) => toast(e.message)) }, "Show in Finder")));
      run.steps.scrollTop = run.steps.scrollHeight;
      break;
    }
    case "approval": requestCard(ev, "approval"); break;
    case "question": requestCard(ev, "question"); break;
    case "resolved":
      $$(`[data-req="${ev.request_id}"]`, messages).forEach((n) => { n.classList.add("done"); $$("button, input", n).forEach((b) => { b.disabled = true; }); });
      break;
    case "recalled": {
      const run = ensureRun(ev);
      run.steps.append(el("div", { class: "note" }, el("span", { class: "muted", text: `Recalled for ${ev.scopes.join(", ")}: ` }),
        ...ev.items.map((t) => el("span", { class: "chip", text: t }))));
      break;
    }
    case "learned": {
      const target = S.run ? S.run.card : messages;
      target.append(el("div", { class: "note", style: "padding:6px 14px" }, el("span", { class: "muted", text: "Learned: " }),
        ...ev.items.map((it) => el("span", { class: "chip", text: `${it.kind} · ${it.scope}: ${it.title}` }))));
      scrollChat();
      break;
    }
    case "learning":
      if (S.run) S.run.status.textContent = "Learning from this run…";
      break;
    case "learning_done":
      if (S.run && !S.running) S.run.status.textContent = "Done";
      break;
    case "run_finished": {
      const run = S.run;
      if (run) {
        run.status.textContent = { answered: "Done", stopped: "Stopped", failed: "Failed", step_limit: "Step limit" }[ev.status] || ev.status;
        run.card.querySelector(".run-head b").textContent = `${ev.steps} step${ev.steps === 1 ? "" : "s"}`
          + (ev.fast_steps ? ` · ⚡ ${ev.fast_steps} fast` : "");
      }
      hideEmpty();
      const msg = el("div", { class: `msg agent${ev.status === "failed" ? " failed" : ""}` }, el("div", { text: ev.answer || "(no answer)" }));
      if (ev.episode_id) msg.append(ratingButtons(ev.episode_id));
      messages.append(msg);
      setRunning(false);
      S.run = null;
      scrollChat();
      break;
    }
    case "download":
      if (S.state) { S.state.download = ev; showDownload(ev); if (ev.state !== "running") refreshState(); }
      break;
    case "server":
      if (S.state) { S.state.server = ev; renderServerPill(ev); }
      if (ev.state === "ready" || ev.state === "error") refreshState();
      break;
    case "model_selected":
      refreshState();
      toast(`Using ${modelName(ev.model_id)} ${ev.quant}${ev.backend === "mlx" ? " (MLX)" : ""}`);
      break;
    case "model_deleted":
    case "catalog":
      refreshState();
      break;
    case "bench":
      if (ev.state === "running") renderBench(ev);
      else {
        if (ev.state === "done") toast(`Benchmark: ${ev.result.warm_step_s ?? ev.result.cold_step_s} s per step`);
        loadBench();
      }
      break;
    case "install": {
      const log = $("#install-log");
      if (log) { log.classList.remove("hidden"); log.textContent += `${ev.line}\n`; log.scrollTop = log.scrollHeight; }
      if (ev.state !== "running") refreshState();
      break;
    }
    case "log":
      toast(ev.text, 6000);
      break;
    default:
      break;
  }
}

function connect() {
  const es = new EventSource("/api/events");
  es.onmessage = (m) => {
    try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); }
  };
  es.onerror = () => { /* EventSource reconnects on its own, resuming from Last-Event-ID */ };
}

refreshState().then(connect);
