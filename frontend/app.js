/* Verilog Copilot IDE Frontend */

const state = {
  userEmail: null,
  files: [],
  collapsedDirs: new Set(),
  openTabs: [], // [{ path, content, dirty }]
  activePath: null,
  modulesInfo: { all_modules: [], testbenches: [], design_modules: [], default_tb: null, default_design: null },
  moduleLocations: {},
  diagnostics: [],
  simResult: null,
  elabResult: null,
  waveZoom: 4,
  waveCursorTime: 0,
  radix: "hex",
  schemTransform: { x: 20, y: 20, scale: 1 },
  agentHistory: [],
  model: (() => {
    const saved = localStorage.getItem("vp_model");
    if (!saved || saved.startsWith("gemini-2.5-") || saved === "gemini-3.5-pro" || saved === "gemini-3.8-flash") return "gemini-3.5-flash-lite";
    return saved;
  })(),
  fontSize: parseInt(localStorage.getItem("vp_font_size") || "14", 10),
  tabSize: parseInt(localStorage.getItem("vp_tab_size") || "4", 10),
  autoSave: localStorage.getItem("vp_auto_save") === "true",
  splitPct: parseFloat(localStorage.getItem("vp_split_pct") || "62"),
};

const $ = (id) => document.getElementById(id);
const fileTreeEl = $("fileTree");
const modulesListEl = $("modulesList");
const editorTabsEl = $("editorTabs");
const saveStatusEl = $("saveStatus");
const simTopSelect = $("simTopSelect");
const elabTopSelect = $("elabTopSelect");
const consoleOutput = $("consoleOutput");
const agentFeed = $("agentFeed");
const agentPrompt = $("agentPrompt");
const agentSendBtn = $("agentSendBtn");
const settingsDialog = $("settingsDialog");
const diffDialog = $("diffDialog");

let cm = null;
let lintTimer = null;
let autoSaveTimer = null;
let suppressCmChange = false;
let pendingApplyCode = null;

// ---------------------------------------------------------------------------
// Initialization & API Helpers
// ---------------------------------------------------------------------------

async function api(url, opts = {}) {
  const res = await fetch(url, {
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

function initCodeMirror() {
  const host = $("cmHost");
  if (window.CodeMirror) {
    cm = window.CodeMirror(host, {
      mode: "verilog",
      lineNumbers: true,
      styleActiveLine: true,
      matchBrackets: true,
      autoCloseBrackets: true,
      foldGutter: true,
      gutters: ["CodeMirror-lint-markers", "CodeMirror-linenumbers", "CodeMirror-foldgutter"],
      lint: { getAnnotations: getCmAnnotations, async: false },
      indentUnit: state.tabSize,
      tabSize: state.tabSize,
      indentWithTabs: false,
      extraKeys: {
        "Ctrl-S": () => saveActiveFile(),
        "Cmd-S": () => saveActiveFile(),
        "Ctrl-Enter": () => runSimulation(),
        "Cmd-Enter": () => runSimulation(),
        Tab: (inst) => inst.replaceSelection(" ".repeat(state.tabSize)),
      },
    });
    cm.getWrapperElement().style.fontSize = `${state.fontSize}px`;

    cm.on("change", () => {
      if (suppressCmChange) return;
      const tab = state.openTabs.find((t) => t.path === state.activePath);
      if (tab) {
        tab.content = cm.getValue();
        tab.dirty = true;
        setSaveStatus(false);
        renderTabs();
      }
      scheduleLint();
      if (state.autoSave) scheduleAutoSave();
    });

    cm.on("cursorActivity", updateCursorPos);

    cm.getWrapperElement().addEventListener("contextmenu", (e) => {
      const sel = cm.getSelection();
      if (!sel || !sel.trim()) return;
      e.preventDefault();
      const menu = $("editorCtxMenu");
      menu.style.left = `${e.clientX}px`;
      menu.style.top = `${e.clientY}px`;
      menu.classList.remove("hidden");
    });
  }
}

function getCmAnnotations() {
  if (!state.activePath) return [];
  return state.diagnostics
    .filter((d) => d.file === state.activePath)
    .map((d) => {
      const lineIdx = Math.max(0, (d.line || 1) - 1);
      const lineText = cm ? (cm.getLine(lineIdx) || "") : "";
      return {
        from: window.CodeMirror.Pos(lineIdx, 0),
        to: window.CodeMirror.Pos(lineIdx, Math.max(1, lineText.length)),
        severity: d.severity === "warning" ? "warning" : "error",
        message: d.message,
      };
    });
}

let authMode = "login"; // "login" | "register"

function _clientCacheKey(suffix) {
  return `vp_${suffix}_${state.userEmail || "anon"}`;
}

function clientCacheGet(suffix) {
  try {
    const raw = localStorage.getItem(_clientCacheKey(suffix));
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function clientCacheSet(suffix, val) {
  try {
    localStorage.setItem(_clientCacheKey(suffix), JSON.stringify(val));
  } catch {
    // Ignore storage quota errors
  }
}

function resetWorkspaceUI() {
  state.files = [];
  state.collapsedDirs = new Set();
  state.openTabs = [];
  state.activePath = null;
  state.modulesInfo = { all_modules: [], testbenches: [], design_modules: [], default_tb: null, default_design: null };
  state.moduleLocations = {};
  state.diagnostics = [];
  state.simResult = null;
  state.elabResult = null;
  state.agentHistory = [];

  renderTabs();
  loadActiveTabToEditor();
  renderFileTree();
  renderModulesList();
  populateTopSelectors();
  renderProblemsPanel();

  $("waveformEmpty").classList.remove("hidden");
  $("waveformView").classList.add("hidden");
  $("waveSvg").innerHTML = "";
  $("waveSignalsCol").innerHTML = "";

  $("schematicEmpty").classList.remove("hidden");
  $("schematicWrap").classList.add("hidden");
  $("schematicSvg").innerHTML = "";
  $("elabStats").textContent = "";

  clearConsole();
  $("simTiming").textContent = "";
  setSimState("Idle", "idle");
  renderCopilotWelcome();
}

function setAuthUI(user) {
  const gate = $("authGate");
  const badge = $("userBadge");
  const logoutBtn = $("logoutBtn");
  if (user) {
    state.userEmail = user.email;
    gate.classList.add("hidden");
    badge.textContent = user.email;
    badge.classList.remove("hidden");
    logoutBtn.classList.remove("hidden");
    if (cm) cm.refresh();
  } else {
    state.userEmail = null;
    gate.classList.remove("hidden");
    badge.classList.add("hidden");
    logoutBtn.classList.add("hidden");
  }
}

function initAuth() {
  const tabLogin = $("authTabLogin");
  const tabReg = $("authTabRegister");
  const nameField = $("authNameField");
  const submitBtn = $("authSubmitBtn");
  const errEl = $("authError");

  function setMode(mode) {
    authMode = mode;
    tabLogin.classList.toggle("active", mode === "login");
    tabReg.classList.toggle("active", mode === "register");
    nameField.classList.toggle("hidden", mode === "login");
    submitBtn.textContent = mode === "login" ? "Sign in" : "Create account";
    errEl.classList.add("hidden");
  }

  tabLogin.onclick = () => setMode("login");
  tabReg.onclick = () => setMode("register");

  $("authForm").onsubmit = async (e) => {
    e.preventDefault();
    errEl.classList.add("hidden");
    submitBtn.disabled = true;
    const email = $("authEmail").value.trim();
    const password = $("authPassword").value;
    const name = $("authName").value.trim();

    try {
      const endpoint = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
      const data = await api(endpoint, {
        method: "POST",
        body: JSON.stringify(authMode === "login" ? { email, password } : { email, password, name }),
      });
      resetWorkspaceUI();
      setAuthUI(data.user);
      $("authPassword").value = "";
      await refreshWorkspace(true);
      await runLintNow();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
    }
  };

  $("logoutBtn").onclick = async () => {
    await api("/api/auth/logout", { method: "POST" });
    resetWorkspaceUI();
    setAuthUI(null);
  };
}

async function init() {
  initAuth();
  initCodeMirror();
  $("agentModelBadge").textContent = state.model;
  $("modelSelect").value = state.model;
  $("fontSizeInput").value = state.fontSize;
  $("tabSizeSelect").value = String(state.tabSize);
  $("autoSaveCheck").checked = state.autoSave;

  renderCopilotWelcome();

  let isAuthed = false;
  try {
    const me = await api("/api/auth/me");
    isAuthed = Boolean(me.authenticated && me.user);
    setAuthUI(isAuthed ? me.user : null);
  } catch {
    setAuthUI(null);
  }

  try {
    await api("/api/status");
  } catch (e) {
    appendConsoleLine(`Backend status error: ${e.message}`, "err");
  }

  if (isAuthed) {
    await refreshWorkspace(true);
    await runLintNow();
  }
}

async function refreshWorkspace(openFirst = false) {
  const cachedTree = clientCacheGet("tree");
  if (cachedTree && !state.files.length) {
    state.files = cachedTree.tree || [];
    state.modulesInfo = cachedTree.modules_info || state.modulesInfo;
    renderFileTree();
    populateTopSelectors();
  }

  const data = await api("/api/workspace/tree");
  state.files = data.tree || [];
  state.modulesInfo = data.modules_info || state.modulesInfo;
  clientCacheSet("tree", { tree: state.files, modules_info: state.modulesInfo });
  renderFileTree();
  populateTopSelectors();

  if (openFirst && !state.activePath) {
    const firstFile = state.files.find((f) => f.type === "file" && f.path.endsWith(".v"));
    if (firstFile) await openFile(firstFile.path);
  }
}

// ---------------------------------------------------------------------------
// Real-Time Linting & Problems Panel
// ---------------------------------------------------------------------------

function scheduleLint() {
  clearTimeout(lintTimer);
  lintTimer = setTimeout(runLintNow, 600);
}

function scheduleAutoSave() {
  clearTimeout(autoSaveTimer);
  autoSaveTimer = setTimeout(() => saveActiveFile(), 900);
}

async function runLintNow() {
  try {
    const unsaved = {};
    for (const t of state.openTabs) {
      if (t.dirty) unsaved[t.path] = t.content;
    }
    const res = await api("/api/lint", { method: "POST", body: JSON.stringify({ unsaved }) });
    state.diagnostics = res.diagnostics || [];
    state.moduleLocations = res.module_locations || {};
    state.modulesInfo = res.modules_info || state.modulesInfo;

    renderModulesList();
    populateTopSelectors();
    renderProblemsPanel();

    const errCount = res.error_count || 0;
    const warnCount = res.warning_count || 0;
    const errEl = $("statusErrors");
    const warnEl = $("statusWarnings");
    errEl.textContent = `${errCount} ${errCount === 1 ? "error" : "errors"}`;
    errEl.className = errCount > 0 ? "status-failed" : "";
    warnEl.textContent = `${warnCount} ${warnCount === 1 ? "warning" : "warnings"}`;
    warnEl.className = warnCount > 0 ? "status-warn" : "";

    const badge = $("problemsBadge");
    const total = errCount + warnCount;
    badge.textContent = String(total);
    badge.classList.toggle("hidden", total === 0);

    if (cm) cm.performLint();
  } catch (e) {
    console.error("Lint failed:", e);
  }
}

function renderProblemsPanel() {
  const list = $("problemsList");
  list.innerHTML = "";
  if (!state.diagnostics.length) {
    list.innerHTML = '<div class="empty-state-box"><p>No errors or warnings detected.</p></div>';
    return;
  }
  for (const d of state.diagnostics) {
    const row = document.createElement("div");
    row.className = "problem-row";
    row.innerHTML = `
      <div class="problem-info">
        <span class="problem-sev ${d.severity}">${d.severity}</span>
        <span class="problem-loc">${escapeHtml(d.file)}:${d.line}</span>
        <span class="problem-msg" title="${escapeHtml(d.message)}">${escapeHtml(d.message)}</span>
      </div>
      <button class="btn btn-secondary btn-xs fix-btn">Fix this error</button>
    `;
    row.querySelector(".problem-info").onclick = () => jumpToLocation(d.file, d.line);
    row.querySelector(".fix-btn").onclick = async (e) => {
      e.stopPropagation();
      await jumpToLocation(d.file, d.line);
      sendAgentPrompt(`Fix this ${d.severity} in ${d.file} at line ${d.line}: ${d.message}`);
    };
    list.appendChild(row);
  }
}

async function jumpToLocation(filePath, line = 1) {
  if (filePath && filePath !== state.activePath) {
    try {
      await openFile(filePath);
    } catch {
      return;
    }
  }
  if (cm) {
    const ln = Math.max(0, (line || 1) - 1);
    cm.setCursor({ line: ln, ch: 0 });
    cm.scrollIntoView({ line: ln, ch: 0 }, 120);
    cm.focus();
  }
}

// ---------------------------------------------------------------------------
// File Explorer & Code Editor
// ---------------------------------------------------------------------------

function isHiddenByCollapsedParent(path) {
  const parts = path.split("/");
  for (let i = 1; i < parts.length; i++) {
    const parent = parts.slice(0, i).join("/");
    if (state.collapsedDirs.has(parent)) return true;
  }
  return false;
}

function renderFileTree() {
  fileTreeEl.innerHTML = "";
  const folderSvg = '<svg class="tree-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M1.5 3.5h4.5l1.5 1.5h7v7.5h-13z"/></svg>';
  const fileSvg = (cls) => `<svg class="tree-icon ${cls}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M3.5 1.5h6l3 3v10h-9z"/><path d="M9.5 1.5v3h3"/></svg>`;

  for (const item of state.files) {
    if (isHiddenByCollapsedParent(item.path)) continue;
    const depth = item.path.split("/").length - 1;
    const row = document.createElement("div");
    row.className = "tree-item" + (item.path === state.activePath ? " active" : "");
    row.style.paddingLeft = `${10 + depth * 12}px`;

    const isDir = item.type === "dir";
    const isCollapsed = state.collapsedDirs.has(item.path);
    const arrow = isDir ? `<span class="tree-arrow">${isCollapsed ? "▸" : "▾"}</span>` : '<span class="tree-arrow"></span>';

    let iconCls = "";
    if (!isDir && (item.path.endsWith(".v") || item.path.endsWith(".sv"))) {
      iconCls = item.name.includes("tb") ? "tb" : "rtl";
    }
    const icon = isDir ? folderSvg : fileSvg(iconCls);

    const label = document.createElement("span");
    label.className = "tree-item-label";
    label.innerHTML = `${arrow}${icon}<span>${escapeHtml(item.name)}</span>`;

    const acts = document.createElement("div");
    acts.className = "tree-row-actions";

    if (!isDir) {
      const dupBtn = document.createElement("button");
      dupBtn.className = "tree-act-btn";
      dupBtn.textContent = "Dup";
      dupBtn.title = "Duplicate file";
      dupBtn.onclick = async (e) => {
        e.stopPropagation();
        const res = await api("/api/workspace/duplicate", { method: "POST", body: JSON.stringify({ path: item.path }) });
        await refreshWorkspace();
        await openFile(res.path, true);
      };
      acts.appendChild(dupBtn);
    }

    const renBtn = document.createElement("button");
    renBtn.className = "tree-act-btn";
    renBtn.textContent = "Ren";
    renBtn.title = "Rename";
    renBtn.onclick = async (e) => {
      e.stopPropagation();
      const newPath = prompt("Rename to:", item.path);
      if (!newPath || newPath === item.path) return;
      await api("/api/workspace/rename", { method: "POST", body: JSON.stringify({ old_path: item.path, new_path: newPath }) });
      const tab = state.openTabs.find((t) => t.path === item.path);
      if (tab) tab.path = newPath;
      if (state.activePath === item.path) state.activePath = newPath;
      await refreshWorkspace();
      renderTabs();
      updateContextChip();
    };
    acts.appendChild(renBtn);

    const delBtn = document.createElement("button");
    delBtn.className = "tree-act-btn del";
    delBtn.textContent = "✕";
    delBtn.title = "Delete";
    delBtn.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Delete ${item.path}?`)) return;
      await api(`/api/workspace/path?path=${encodeURIComponent(item.path)}`, { method: "DELETE" });
      state.openTabs = state.openTabs.filter((t) => t.path !== item.path && !t.path.startsWith(item.path + "/"));
      if (state.activePath === item.path) {
        state.activePath = state.openTabs[0]?.path || null;
      }
      await refreshWorkspace();
      renderTabs();
      loadActiveTabToEditor();
      await runLintNow();
    };
    acts.appendChild(delBtn);

    row.appendChild(label);
    row.appendChild(acts);

    row.onclick = () => {
      if (isDir) {
        if (state.collapsedDirs.has(item.path)) state.collapsedDirs.delete(item.path);
        else state.collapsedDirs.add(item.path);
        renderFileTree();
      } else {
        openFile(item.path);
      }
    };
    fileTreeEl.appendChild(row);
  }
}

function renderModulesList() {
  modulesListEl.innerHTML = "";
  const { design_modules = [], testbenches = [] } = state.modulesInfo;
  const all = [
    ...design_modules.map((m) => ({ name: m, isTb: false })),
    ...testbenches.map((m) => ({ name: m, isTb: true })),
  ];
  for (const item of all) {
    const loc = state.moduleLocations[item.name];
    const el = document.createElement("div");
    el.className = "mod-pill";
    el.innerHTML = `<span>${escapeHtml(item.name)}</span><span class="mod-tag ${item.isTb ? "tb" : ""}">${item.isTb ? "TB" : "RTL"}</span>`;
    el.title = loc ? `Jump to ${loc.file}:${loc.line}` : item.name;
    el.onclick = () => {
      if (loc) jumpToLocation(loc.file, loc.line);
      if (item.isTb) simTopSelect.value = item.name;
      else elabTopSelect.value = item.name;
    };
    modulesListEl.appendChild(el);

    if (loc && loc.instances?.length) {
      for (const inst of loc.instances) {
        const sub = document.createElement("div");
        sub.className = "mod-children";
        sub.textContent = `└ ${inst.inst}: ${inst.module}`;
        modulesListEl.appendChild(sub);
      }
    }
  }
}

function populateTopSelectors() {
  const { all_modules = [], default_tb, default_design } = state.modulesInfo;
  const prevSim = simTopSelect.value;
  const prevElab = elabTopSelect.value;

  simTopSelect.innerHTML = "";
  elabTopSelect.innerHTML = "";
  for (const m of all_modules) {
    simTopSelect.add(new Option(m, m));
    elabTopSelect.add(new Option(m, m));
  }
  if (all_modules.includes(prevSim)) simTopSelect.value = prevSim;
  else if (default_tb) simTopSelect.value = default_tb;

  if (all_modules.includes(prevElab)) elabTopSelect.value = prevElab;
  else if (default_design) elabTopSelect.value = default_design;
}

async function openFile(path, forceReload = false) {
  let tab = state.openTabs.find((t) => t.path === path);
  if (!tab || forceReload) {
    const data = await api(`/api/workspace/file?path=${encodeURIComponent(path)}`);
    if (tab) {
      tab.content = data.content;
      tab.dirty = false;
    } else {
      tab = { path, content: data.content, dirty: false };
      state.openTabs.push(tab);
    }
  }
  state.activePath = path;
  renderTabs();
  renderFileTree();
  loadActiveTabToEditor();
}

function renderTabs() {
  editorTabsEl.innerHTML = "";
  for (const tab of state.openTabs) {
    const el = document.createElement("div");
    el.className = "editor-tab" + (tab.path === state.activePath ? " active" : "");
    const name = tab.path.split("/").pop();
    const dot = tab.dirty ? '<span class="tab-dirty-dot" title="Unsaved changes"></span>' : "";
    el.innerHTML = `<span>${escapeHtml(name)}</span>${dot}`;
    const closeBtn = document.createElement("button");
    closeBtn.className = "tab-close";
    closeBtn.textContent = "×";
    closeBtn.title = "Close tab";
    closeBtn.onclick = (e) => {
      e.stopPropagation();
      state.openTabs = state.openTabs.filter((t) => t.path !== tab.path);
      if (state.activePath === tab.path) {
        state.activePath = state.openTabs[state.openTabs.length - 1]?.path || null;
      }
      renderTabs();
      loadActiveTabToEditor();
    };
    el.appendChild(closeBtn);
    el.onclick = () => {
      state.activePath = tab.path;
      renderTabs();
      renderFileTree();
      loadActiveTabToEditor();
    };
    editorTabsEl.appendChild(el);
  }
}

function setSaveStatus(isSaved) {
  saveStatusEl.textContent = isSaved ? "Saved" : "Unsaved changes";
  saveStatusEl.className = "save-status " + (isSaved ? "saved" : "unsaved");
}

function updateContextChip() {
  const chip = $("contextChip");
  if (chip) {
    chip.textContent = state.activePath ? `Context: ${state.activePath}` : "Context: none";
  }
}

function loadActiveTabToEditor() {
  const tab = state.openTabs.find((t) => t.path === state.activePath);
  const statusFileEl = $("statusFile");
  updateContextChip();
  if (!tab) {
    if (cm) {
      suppressCmChange = true;
      cm.setValue("");
      suppressCmChange = false;
    }
    saveStatusEl.textContent = "";
    if (statusFileEl) statusFileEl.textContent = "No file";
    return;
  }
  if (cm) {
    suppressCmChange = true;
    cm.setValue(tab.content);
    cm.clearHistory();
    suppressCmChange = false;
    cm.performLint();
  }
  setSaveStatus(!tab.dirty);
  if (statusFileEl) statusFileEl.textContent = tab.path;
  updateCursorPos();
}

function updateCursorPos() {
  if (!cm) return;
  const cur = cm.getCursor();
  const el = $("statusCursor");
  if (el) el.textContent = `Ln ${cur.line + 1}, Col ${cur.ch + 1}`;
}

async function saveActiveFile() {
  const tab = state.openTabs.find((t) => t.path === state.activePath);
  if (!tab) return;
  if (cm) tab.content = cm.getValue();
  await api("/api/workspace/file", {
    method: "POST",
    body: JSON.stringify({ path: tab.path, content: tab.content }),
  });
  tab.dirty = false;
  setSaveStatus(true);
  renderTabs();
  await refreshWorkspace();
  await runLintNow();
}

$("saveFileBtn").onclick = saveActiveFile;

$("newFileBtn").onclick = async () => {
  const path = prompt("Enter new file path (e.g., rtl/mux.v):");
  if (!path) return;
  await api("/api/workspace/file", { method: "POST", body: JSON.stringify({ path, content: "// New Verilog File\n" }) });
  await refreshWorkspace();
  await openFile(path, true);
  await runLintNow();
};

$("newFolderBtn").onclick = async () => {
  const path = prompt("Enter new folder path (e.g., rtl/submodules):");
  if (!path) return;
  await api("/api/workspace/folder", { method: "POST", body: JSON.stringify({ path }) });
  await refreshWorkspace();
};

$("templateSelect").onchange = async (e) => {
  const name = e.target.value;
  if (!name) return;
  await api("/api/workspace/template", { method: "POST", body: JSON.stringify({ name }) });
  state.openTabs = [];
  state.activePath = null;
  await refreshWorkspace(true);
  await runLintNow();
  e.target.value = "";
};

$("exportZipBtn").onclick = () => {
  window.location.href = "/api/workspace/export-zip";
};

// ---------------------------------------------------------------------------
// Workbench Tabs & Resizable Split
// ---------------------------------------------------------------------------

function switchWorkbenchTab(tabName) {
  document.querySelectorAll(".wb-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".wb-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${tabName}`));
  $("waveformTools").classList.toggle("hidden", tabName !== "waveform");
  $("schematicTools").classList.toggle("hidden", tabName !== "schematic");
  $("consoleTools").classList.toggle("hidden", tabName !== "console");
}

document.querySelectorAll(".wb-tab").forEach((btn) => {
  btn.onclick = () => switchWorkbenchTab(btn.dataset.tab);
});

$("statusProblemsBtn").onclick = () => switchWorkbenchTab("problems");

(function initResizer() {
  const ideMain = $("ideMain");
  const centerPane = $("centerPane");
  const editorSec = $("editorSection");
  const workbenchSec = $("workbenchSection");
  const splitter = $("centerSplitter");
  const maxEditorBtn = $("maxEditorBtn");
  const maxWbBtn = $("maxWorkbenchBtn");

  function applySplit(pct) {
    const clamped = Math.max(15, Math.min(85, pct));
    editorSec.style.flex = `0 0 ${clamped}%`;
    workbenchSec.style.flex = `1 1 ${100 - clamped}%`;
    if (cm) cm.refresh();
  }
  applySplit(state.splitPct);

  function exitFullScreen() {
    ideMain.classList.remove("full-editor", "full-workbench");
    maxEditorBtn.textContent = "Full screen";
    maxWbBtn.textContent = "Full screen";
    applySplit(state.splitPct);
    if (state.simResult?.signals?.length) {
      fitWaveformZoom();
      renderWaveform();
    }
  }

  splitter.addEventListener("mousedown", (e) => {
    e.preventDefault();
    splitter.classList.add("dragging");
    const rect = centerPane.getBoundingClientRect();

    const onMove = (ev) => {
      const y = ev.clientY - rect.top;
      state.splitPct = (y / rect.height) * 100;
      applySplit(state.splitPct);
    };
    const onUp = () => {
      splitter.classList.remove("dragging");
      localStorage.setItem("vp_split_pct", String(Math.round(state.splitPct)));
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });

  maxEditorBtn.onclick = () => {
    if (ideMain.classList.contains("full-editor")) {
      exitFullScreen();
    } else {
      ideMain.classList.remove("full-workbench");
      ideMain.classList.add("full-editor");
      maxEditorBtn.textContent = "Half screen";
      maxWbBtn.textContent = "Full screen";
      if (cm) cm.refresh();
    }
  };

  maxWbBtn.onclick = () => {
    if (ideMain.classList.contains("full-workbench")) {
      exitFullScreen();
    } else {
      ideMain.classList.remove("full-editor");
      ideMain.classList.add("full-workbench");
      maxWbBtn.textContent = "Half screen";
      maxEditorBtn.textContent = "Full screen";
      if (state.simResult?.signals?.length) {
        fitWaveformZoom();
        renderWaveform();
      }
    }
  };

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && (ideMain.classList.contains("full-editor") || ideMain.classList.contains("full-workbench"))) {
      exitFullScreen();
    }
  });

  $("toggleFilesBtn").onclick = () => $("sidebarLeft").classList.toggle("collapsed");
  $("toggleCopilotBtn").onclick = () => $("sidebarRight").classList.toggle("collapsed");
})();

// ---------------------------------------------------------------------------
// Console Helpers
// ---------------------------------------------------------------------------

function clearConsole() {
  consoleOutput.innerHTML = "";
}

function appendConsoleLine(text, cls = "") {
  const div = document.createElement("div");
  div.className = "con-line " + cls;
  div.textContent = text;
  consoleOutput.appendChild(div);
  consoleOutput.scrollTop = consoleOutput.scrollHeight;
}

$("clearConsoleBtn").onclick = clearConsole;

// ---------------------------------------------------------------------------
// Simulation & Waveform Viewer
// ---------------------------------------------------------------------------

function setSimState(status, dotCls) {
  $("statusSim").textContent = status;
  $("statusDot").className = `status-dot ${dotCls}`;
}

async function runSimulation() {
  const btn = $("runSimBtn");
  btn.disabled = true;
  $("simPlayIcon").classList.add("hidden");
  $("simSpinner").classList.remove("hidden");
  $("simBtnText").textContent = "Simulating...";
  setSimState("Simulating", "running");

  try {
    for (const tab of state.openTabs) {
      if (tab.dirty) {
        await api("/api/workspace/file", { method: "POST", body: JSON.stringify({ path: tab.path, content: tab.content }) });
        tab.dirty = false;
      }
    }
    setSaveStatus(true);
    renderTabs();

    const top = simTopSelect.value || null;
    const res = await api("/api/simulate", { method: "POST", body: JSON.stringify({ top_module: top, max_time: 2000 }) });
    applySimulationResult(res);
  } catch (err) {
    setSimState("Failed", "failed");
    appendConsoleLine(`Simulation request failed: ${err.message}`, "err");
    switchWorkbenchTab("console");
  } finally {
    btn.disabled = false;
    $("simPlayIcon").classList.remove("hidden");
    $("simSpinner").classList.add("hidden");
    $("simBtnText").textContent = "Simulate";
  }
}

function applySimulationResult(res) {
  state.simResult = res;
  clearConsole();
  const lines = res.logs?.length ? res.logs : (res.errors || []);
  for (const line of lines) {
    const low = line.toLowerCase();
    let cls = "";
    if (low.includes("error") || low.includes("fail")) cls = "err";
    else if (low.includes("warn")) cls = "warn";
    else if (low.includes("$finish") || low.includes("pass") || low.includes("final")) cls = "ok";
    appendConsoleLine(line, cls);
  }
  const elapsed = res.elapsed_s != null ? `Simulation finished in ${res.elapsed_s.toFixed(2)} s` : "";
  if (elapsed) {
    $("simTiming").textContent = elapsed;
    appendConsoleLine(elapsed, res.success ? "ok" : "err");
  }

  if (res.success) {
    setSimState("Done", "done");
  } else {
    setSimState("Failed", "failed");
  }

  if (!res.success || !res.signals?.length) {
    $("waveformEmpty").classList.remove("hidden");
    $("waveformView").classList.add("hidden");
    switchWorkbenchTab("console");
    return;
  }

  $("waveformEmpty").classList.add("hidden");
  $("waveformView").classList.remove("hidden");
  switchWorkbenchTab("waveform");
  fitWaveformZoom();
  renderWaveform();
}

function fitWaveformZoom() {
  const endT = Math.max(10, state.simResult?.end_time || 100);
  const wrapW = Math.max(450, $("waveCanvasWrap").clientWidth - 40);
  state.waveZoom = Math.max(1, Math.min(25, wrapW / endT));
}

function formatSignalValue(val, width, radix) {
  if (radix === "dec") return String(val);
  if (radix === "bin") return width <= 8 ? val.toString(2).padStart(width, "0") : "0b" + val.toString(2);
  const hexDigits = Math.max(1, Math.ceil(width / 4));
  return "0x" + val.toString(16).toUpperCase().padStart(hexDigits, "0");
}

function valueAtTime(changes, t) {
  let cur = changes[0]?.[1] ?? 0;
  for (const c of changes) {
    if (c[0] <= t) cur = c[1];
    else break;
  }
  return cur;
}

function renderWaveform() {
  const sim = state.simResult;
  if (!sim || !sim.signals?.length) return;

  const sigs = sim.signals;
  const endT = Math.max(10, sim.end_time || 100);
  const zoom = state.waveZoom;
  const widthPx = Math.max(600, Math.ceil(endT * zoom) + 40);
  const rowH = 34;
  const headerH = 28;
  const totalH = headerH + sigs.length * rowH;

  const sigCol = $("waveSignalsCol");
  sigCol.innerHTML = "";
  for (const s of sigs) {
    const val = valueAtTime(s.changes, state.waveCursorTime);
    const row = document.createElement("div");
    row.className = "wave-sig-row";
    const shortName = s.path.split(".").slice(1).join(".") || s.path;
    const widthTag = s.width > 1 ? `[${s.width - 1}:0]` : "";
    row.innerHTML = `<span class="wave-sig-name" title="${escapeHtml(s.path)}">${escapeHtml(shortName)} <span style="color:#6b6b6b">${widthTag}</span></span>
      <span class="wave-sig-val">${formatSignalValue(val, s.width, state.radix)}</span>`;
    sigCol.appendChild(row);
  }

  const svg = $("waveSvg");
  svg.setAttribute("width", widthPx);
  svg.setAttribute("height", totalH);
  svg.innerHTML = "";

  const ns = "http://www.w3.org/2000/svg";
  const addEl = (tag, attrs, parent = svg) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    parent.appendChild(el);
    return el;
  };

  addEl("rect", { x: 0, y: 0, width: widthPx, height: headerH, fill: "#0a0a0a" });
  const stepT = Math.max(1, Math.pow(10, Math.floor(Math.log10(80 / zoom))) * (80 / zoom > 50 ? 2 : 1));
  const niceStep = Math.max(5, Math.round(stepT / 5) * 5 || 5);
  for (let t = 0; t <= endT; t += niceStep) {
    const x = t * zoom + 10;
    addEl("line", { x1: x, y1: 18, x2: x, y2: totalH, stroke: "#1a1a1a", "stroke-width": 1 });
    const txt = addEl("text", { x: x + 3, y: 15, fill: "#8a8a8a", "font-size": 10, "font-family": "monospace" });
    txt.textContent = `${t}`;
  }

  sigs.forEach((s, idx) => {
    const yTop = headerH + idx * rowH;
    const yHi = yTop + 7;
    const yLo = yTop + rowH - 7;
    const yMid = (yHi + yLo) / 2;
    addEl("line", { x1: 0, y1: yTop + rowH, x2: widthPx, y2: yTop + rowH, stroke: "#1a1a1a", "stroke-width": 1 });

    const lowPath = s.path.toLowerCase();
    const isClk = lowPath.includes("clk");
    const isRst = lowPath.includes("rst") || lowPath.includes("reset");
    const sigColor = isClk ? "#22d3ee" : (isRst ? "#f87171" : "#a3e635");

    const changes = s.changes;
    if (s.width === 1) {
      let d = "";
      for (let i = 0; i < changes.length; i++) {
        const [t, v] = changes[i];
        const x = t * zoom + 10;
        const y = v ? yHi : yLo;
        if (i === 0) {
          d += `M ${x} ${y}`;
        } else {
          const prevY = changes[i - 1][1] ? yHi : yLo;
          d += ` L ${x} ${prevY} L ${x} ${y}`;
        }
      }
      const lastY = changes[changes.length - 1][1] ? yHi : yLo;
      d += ` L ${endT * zoom + 10} ${lastY}`;
      addEl("path", { d, fill: "none", stroke: sigColor, "stroke-width": 1.8 });
    } else {
      for (let i = 0; i < changes.length; i++) {
        const [t, v] = changes[i];
        const nextT = i + 1 < changes.length ? changes[i + 1][0] : endT;
        const x1 = t * zoom + 10;
        const x2 = Math.max(x1 + 4, nextT * zoom + 10);
        const slope = Math.min(4, (x2 - x1) / 3);
        const pts = `${x1},${yMid} ${x1 + slope},${yHi} ${x2 - slope},${yHi} ${x2},${yMid} ${x2 - slope},${yLo} ${x1 + slope},${yLo}`;
        addEl("polygon", { points: pts, fill: "#111111", stroke: "#a3e635", "stroke-width": 1 });
        if (x2 - x1 > 28) {
          const lbl = addEl("text", { x: x1 + slope + 4, y: yMid + 4, fill: "#e5e5e5", "font-size": 10.5, "font-family": "monospace" });
          lbl.textContent = formatSignalValue(v, s.width, state.radix);
        }
      }
    }
  });

  const cx = state.waveCursorTime * zoom + 10;
  addEl("line", { x1: cx, y1: 0, x2: cx, y2: totalH, stroke: "rgba(255, 255, 255, 0.6)", "stroke-width": 1.5 });

  svg.onclick = (e) => {
    const rect = svg.getBoundingClientRect();
    const x = e.clientX - rect.left - 10;
    state.waveCursorTime = Math.max(0, Math.min(endT, Math.round(x / zoom)));
    renderWaveform();
  };
}

$("radixSelect").onchange = (e) => { state.radix = e.target.value; renderWaveform(); };
$("waveZoomIn").onclick = () => { state.waveZoom = Math.min(40, state.waveZoom * 1.4); renderWaveform(); };
$("waveZoomOut").onclick = () => { state.waveZoom = Math.max(0.5, state.waveZoom / 1.4); renderWaveform(); };
$("waveZoomFit").onclick = () => { fitWaveformZoom(); renderWaveform(); };

$("exportVcdBtn").onclick = () => {
  if (!state.simResult?.signals?.length) return;
  const sigs = state.simResult.signals;
  let vcd = "$timescale 1ns $end\n$scope module top $end\n";
  sigs.forEach((s, i) => {
    const id = `s${i}`;
    vcd += `$var wire ${s.width} ${id} ${s.path.replace(/\./g, "_")} $end\n`;
  });
  vcd += "$upscope $end\n$enddefinitions $end\n";
  const events = [];
  sigs.forEach((s, i) => {
    const id = `s${i}`;
    for (const [t, v] of s.changes) events.push([t, id, s.width, v]);
  });
  events.sort((a, b) => a[0] - b[0]);
  let curT = -1;
  for (const [t, id, w, v] of events) {
    if (t !== curT) { vcd += `#${t}\n`; curT = t; }
    vcd += w === 1 ? `${v & 1}${id}\n` : `b${v.toString(2)} ${id}\n`;
  }
  downloadBlob(vcd, "waveform.vcd", "text/plain");
};

$("exportWavePngBtn").onclick = () => exportSvgAsPng($("waveSvg"), "waveform.png");
$("exportSchemSvgBtn").onclick = () => {
  const xml = new XMLSerializer().serializeToString($("schematicSvg"));
  downloadBlob(xml, "hardware_diagram.svg", "image/svg+xml");
};
$("exportSchemPngBtn").onclick = () => exportSvgAsPng($("schematicSvg"), "hardware_diagram.png");

function downloadBlob(content, filename, mime) {
  const blob = new Blob([content], { type: mime });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

function exportSvgAsPng(svgEl, filename) {
  const xml = new XMLSerializer().serializeToString(svgEl);
  const img = new Image();
  const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(svgBlob);
  img.onload = () => {
    const canvas = document.createElement("canvas");
    canvas.width = svgEl.clientWidth || 1000;
    canvas.height = svgEl.clientHeight || 500;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#0a0a0a";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0);
    URL.revokeObjectURL(url);
    canvas.toBlob((b) => {
      if (!b) return;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(b);
      a.download = filename;
      a.click();
    });
  };
  img.src = url;
}

// ---------------------------------------------------------------------------
// Hardware Diagram (Elaboration)
// ---------------------------------------------------------------------------

async function runElaboration(overrideTop = null) {
  for (const tab of state.openTabs) {
    if (tab.dirty) {
      await api("/api/workspace/file", { method: "POST", body: JSON.stringify({ path: tab.path, content: tab.content }) });
      tab.dirty = false;
    }
  }
  const top = overrideTop || elabTopSelect.value || null;
  const res = await api("/api/elaborate", { method: "POST", body: JSON.stringify({ top_module: top }) });
  applyElaborationResult(res);
}

function applyElaborationResult(res) {
  state.elabResult = res;
  if (!res.success) {
    clearConsole();
    (res.errors || ["Elaboration failed"]).forEach((e) => appendConsoleLine(e, "err"));
    switchWorkbenchTab("console");
    return;
  }
  const st = res.stats || {};
  $("elabStats").textContent = `${res.module} | In:${st.inputs} Out:${st.outputs} DFF:${st.flip_flops} Comb:${st.comb_blocks}`;
  $("schematicEmpty").classList.add("hidden");
  $("schematicWrap").classList.remove("hidden");
  switchWorkbenchTab("schematic");
  renderSchematic(res);
}

function renderSchematic(elab) {
  const svg = $("schematicSvg");
  svg.innerHTML = "";
  const ns = "http://www.w3.org/2000/svg";
  const addEl = (tag, attrs, parent) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    parent.appendChild(el);
    return el;
  };

  const defs = addEl("defs", {}, svg);
  const marker = addEl("marker", { id: "arrow", viewBox: "0 0 10 10", refX: "8", refY: "5", markerWidth: "6", markerHeight: "6", orient: "auto-start-reverse" }, defs);
  addEl("path", { d: "M 0 1 L 10 5 L 0 9 z", fill: "#22d3ee" }, marker);

  const g = addEl("g", { id: "schemRoot" }, svg);
  const applyTransform = () => {
    const { x, y, scale } = state.schemTransform;
    g.setAttribute("transform", `translate(${x}, ${y}) scale(${scale})`);
  };
  applyTransform();

  const cols = [[], [], [], []];
  for (const n of elab.nodes || []) {
    if (n.type === "input_port") cols[0].push(n);
    else if (n.type === "output_port") cols[3].push(n);
    else if (n.type === "dff") cols[2].push(n);
    else cols[1].push(n);
  }

  const colX = [40, 260, 520, 760];
  const nodePos = {};
  const nodeColors = {
    input_port: { fill: "#111111", stroke: "#a3e635", text: "#e5e5e5" },
    output_port: { fill: "#111111", stroke: "#f87171", text: "#e5e5e5" },
    dff: { fill: "#111111", stroke: "#fbbf24", text: "#e5e5e5" },
    comb: { fill: "#111111", stroke: "#22d3ee", text: "#e5e5e5" },
    gate: { fill: "#111111", stroke: "#22d3ee", text: "#e5e5e5" },
    submodule: { fill: "#111111", stroke: "#a3e635", text: "#e5e5e5" },
  };

  cols.forEach((colNodes, cIdx) => {
    let y = 40;
    for (const n of colNodes) {
      const w = n.type.endsWith("_port") ? 130 : 175;
      const h = n.type.endsWith("_port") ? 36 : 56;
      nodePos[n.id] = { x: colX[cIdx], y, w, h };
      y += h + 28;
    }
  });

  for (const e of elab.edges || []) {
    const src = nodePos[e.from];
    const dst = nodePos[e.to];
    if (!src || !dst) continue;
    const x1 = src.x + src.w;
    const y1 = src.y + src.h / 2;
    const x2 = dst.x;
    const y2 = dst.y + dst.h / 2;
    const dx = Math.max(40, Math.abs(x2 - x1) * 0.5);
    const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
    const isClk = e.kind === "clock";
    addEl("path", {
      d,
      fill: "none",
      stroke: isClk ? "#a3e635" : "#22d3ee",
      "stroke-width": e.width > 1 ? 2.2 : 1.4,
      "stroke-dasharray": isClk ? "4,3" : "none",
      "marker-end": "url(#arrow)",
    }, g);

    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2 - 4;
    const lbl = addEl("text", { x: mx, y: my, fill: "#8a8a8a", "font-size": 10, "font-family": "monospace", "text-anchor": "middle" }, g);
    lbl.textContent = e.width > 1 ? `${e.label}[${e.width - 1}:0]` : e.label;
  }

  for (const n of elab.nodes || []) {
    const pos = nodePos[n.id];
    if (!pos) continue;
    const pal = nodeColors[n.type] || nodeColors.comb;
    const grp = addEl("g", { style: n.type === "submodule" ? "cursor:pointer" : "" }, g);
    addEl("rect", {
      x: pos.x, y: pos.y, width: pos.w, height: pos.h,
      rx: 6, fill: pal.fill, stroke: pal.stroke, "stroke-width": 1.5,
    }, grp);

    const title = addEl("text", {
      x: pos.x + pos.w / 2, y: pos.y + 22,
      fill: pal.text, "font-size": 12, "font-weight": "500", "font-family": "monospace", "text-anchor": "middle",
    }, grp);
    const widthSuffix = n.width > 1 ? ` [${n.width - 1}:0]` : "";
    title.textContent = `${n.label}${widthSuffix}`;

    if (pos.h > 40) {
      const sub = addEl("text", {
        x: pos.x + pos.w / 2, y: pos.y + 40,
        fill: "#8a8a8a", "font-size": 10, "font-family": "monospace", "text-anchor": "middle",
      }, grp);
      sub.textContent = n.type === "dff" ? `CLK: ${n.clk}` : (n.type === "submodule" ? "Click to inspect" : n.type.toUpperCase());
    }

    if (n.type === "submodule" && n.module_name) {
      grp.onclick = () => runElaboration(n.module_name);
    }
  }

  const wrap = $("schematicWrap");
  let dragging = false, sx = 0, sy = 0;
  wrap.onmousedown = (e) => { dragging = true; sx = e.clientX - state.schemTransform.x; sy = e.clientY - state.schemTransform.y; };
  window.onmousemove = (e) => { if (!dragging) return; state.schemTransform.x = e.clientX - sx; state.schemTransform.y = e.clientY - sy; applyTransform(); };
  window.onmouseup = () => { dragging = false; };
  wrap.onwheel = (e) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    state.schemTransform.scale = Math.max(0.3, Math.min(2.5, state.schemTransform.scale * factor));
    applyTransform();
  };
}

$("schemZoomIn").onclick = () => { state.schemTransform.scale = Math.min(2.5, state.schemTransform.scale * 1.2); renderSchematic(state.elabResult); };
$("schemZoomOut").onclick = () => { state.schemTransform.scale = Math.max(0.3, state.schemTransform.scale / 1.2); renderSchematic(state.elabResult); };
$("schemReset").onclick = () => { state.schemTransform = { x: 20, y: 20, scale: 1 }; renderSchematic(state.elabResult); };

$("runSimBtn").onclick = runSimulation;
$("emptySimBtn").onclick = runSimulation;
$("runElabBtn").onclick = () => runElaboration();
$("emptyElabBtn").onclick = () => runElaboration();

// ---------------------------------------------------------------------------
// Copilot Panel (Welcome, Markdown + Verilog Highlighting, Copy/Apply, Diff)
// ---------------------------------------------------------------------------

function renderCopilotWelcome() {
  agentFeed.innerHTML = `
    <div class="copilot-welcome">
      <div class="welcome-head">
        <svg class="brand-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="6" y="6" width="12" height="12" rx="2"></rect>
          <path d="M9 1v5M15 1v5M9 18v5M15 18v5M1 9h5M1 15h5M18 9h5M18 15h5"></path>
        </svg>
        <span>Ask about your Verilog</span>
      </div>
      <p class="muted">Generate modules, write testbenches, debug syntax errors, or analyze simulation waveforms.</p>
      <div class="welcome-chips">
        <button class="chip" data-prompt="Explain this module">Explain this module</button>
        <button class="chip" data-prompt="Find bugs in my code">Find bugs in my code</button>
        <button class="chip" data-prompt="Generate a testbench">Generate a testbench</button>
        <button class="chip" data-prompt="Add an overflow flag">Add an overflow flag</button>
        <button class="chip" data-prompt="Optimize this design">Optimize this design</button>
        <button class="chip" data-prompt="Explain the waveform">Explain the waveform</button>
      </div>
    </div>
  `;
  agentFeed.querySelectorAll(".chip").forEach((c) => {
    c.onclick = () => sendAgentPrompt(c.dataset.prompt);
  });
}

$("clearChatBtn").onclick = () => {
  state.agentHistory = [];
  renderCopilotWelcome();
};

function highlightVerilogHtml(code) {
  let out = escapeHtml(code);
  out = out.replace(/(\/\/[^\n]*)/g, '<span class="tok-cmt">$1</span>');
  out = out.replace(/\b(module|endmodule|input|output|inout|wire|reg|logic|integer|parameter|localparam|assign|always|initial|begin|end|if|else|case|casex|casez|default|endcase|for|posedge|negedge)\b/g, '<span class="tok-kw">$1</span>');
  out = out.replace(/(\$[a-zA-Z_][a-zA-Z0-9_]*)/g, '<span class="tok-sys">$1</span>');
  out = out.replace(/\b(\d+'[bBoOdDhH][0-9a-fA-F_xXzZ]+|\d+)\b/g, '<span class="tok-num">$1</span>');
  return out;
}

function renderMarkdownMessage(text) {
  const parts = text.split(/```(\w*)\n([\s\S]*?)```/g);
  const container = document.createElement("div");
  container.className = "msg-agent";

  for (let i = 0; i < parts.length; i++) {
    if (i % 3 === 0) {
      const txt = parts[i].trim();
      if (!txt) continue;
      for (const para of txt.split(/\n\n+/)) {
        const p = document.createElement("p");
        let html = escapeHtml(para);
        html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
        html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
        html = html.replace(/\n/g, "<br/>");
        p.innerHTML = html;
        container.appendChild(p);
      }
    } else if (i % 3 === 2) {
      const lang = parts[i - 1] || "verilog";
      const code = parts[i].replace(/\n$/, "");
      const wrap = document.createElement("div");
      wrap.className = "ai-code-wrap";
      wrap.innerHTML = `
        <div class="ai-code-head">
          <span>${escapeHtml(lang)}</span>
          <div class="ai-code-actions">
            <button class="btn btn-ghost btn-xs copy-code-btn">Copy</button>
            <button class="btn btn-primary btn-xs apply-code-btn">Apply</button>
          </div>
        </div>
        <pre class="ai-code-pre">${highlightVerilogHtml(code)}</pre>
      `;
      wrap.querySelector(".copy-code-btn").onclick = (e) => {
        navigator.clipboard.writeText(code);
        e.target.textContent = "Copied";
        setTimeout(() => { e.target.textContent = "Copy"; }, 1200);
      };
      wrap.querySelector(".apply-code-btn").onclick = () => openDiffPreview(code);
      container.appendChild(wrap);
    }
  }
  return container;
}

function openDiffPreview(newCode) {
  if (!state.activePath || !cm) return;
  const oldLines = cm.getValue().split("\n");
  const newLines = newCode.split("\n");
  $("diffTargetFile").textContent = `Target file: ${state.activePath}`;
  const diffEl = $("diffPreview");
  diffEl.innerHTML = "";
  const maxLen = Math.max(oldLines.length, newLines.length);
  for (let i = 0; i < maxLen; i++) {
    const o = oldLines[i];
    const n = newLines[i];
    if (o === n) {
      const s = document.createElement("span");
      s.className = "diff-ctx";
      s.textContent = `  ${o}`;
      diffEl.appendChild(s);
    } else {
      if (o !== undefined) {
        const s = document.createElement("span");
        s.className = "diff-del";
        s.textContent = `- ${o}`;
        diffEl.appendChild(s);
      }
      if (n !== undefined) {
        const s = document.createElement("span");
        s.className = "diff-add";
        s.textContent = `+ ${n}`;
        diffEl.appendChild(s);
      }
    }
  }
  pendingApplyCode = newCode;
  diffDialog.showModal();
}

$("cancelDiffBtn").onclick = () => { pendingApplyCode = null; diffDialog.close(); };
$("confirmDiffBtn").onclick = async () => {
  if (pendingApplyCode != null && cm) {
    cm.setValue(pendingApplyCode);
    await saveActiveFile();
  }
  pendingApplyCode = null;
  diffDialog.close();
};

function appendAgentEl(cls, html) {
  const welcome = agentFeed.querySelector(".copilot-welcome");
  if (welcome) welcome.remove();
  const div = document.createElement("div");
  div.className = cls;
  div.innerHTML = html;
  agentFeed.appendChild(div);
  agentFeed.scrollTop = agentFeed.scrollHeight;
  return div;
}

async function sendAgentPrompt(promptText) {
  const text = promptText.trim();
  if (!text) return;

  appendAgentEl("msg-user", escapeHtml(text));
  agentPrompt.value = "";
  agentSendBtn.disabled = true;
  agentSendBtn.textContent = "Working...";

  state.agentHistory.push({ role: "user", content: text });

  const startMs = performance.now();
  const workingEl = appendAgentEl("msg-working", 'Working...... <span class="working-time">0.0s</span>');
  const timerId = setInterval(() => {
    const elapsed = ((performance.now() - startMs) / 1000).toFixed(1);
    const span = workingEl.querySelector(".working-time");
    if (span) span.textContent = `${elapsed}s`;
  }, 100);

  try {
    const res = await fetch("/api/agent/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt: text,
        model: state.model,
        history: state.agentHistory.slice(0, -1),
        active_file: state.activePath,
        active_content: cm ? cm.getValue() : null,
      }),
    });

    if (!res.ok) {
      const errTxt = await res.text().catch(() => res.statusText);
      throw new Error(`HTTP ${res.status}: ${errTxt.slice(0, 160)}`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let gotReply = false;
    let didWork = false;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n\n");
      buffer = lines.pop() || "";

      for (const chunk of lines) {
        if (!chunk.startsWith("data: ")) continue;
        const evt = JSON.parse(chunk.slice(6));
        if (evt.type === "message" || evt.type === "error") gotReply = true;
        if (evt.type === "workspace_changed" || evt.type === "simulation_result" || evt.type === "elaboration_result") didWork = true;
        await handleAgentEvent(evt);
      }
    }
    if (buffer.trim().startsWith("data: ")) {
      const evt = JSON.parse(buffer.trim().slice(6));
      if (evt.type === "message" || evt.type === "error") gotReply = true;
      if (evt.type === "workspace_changed" || evt.type === "simulation_result" || evt.type === "elaboration_result") didWork = true;
      await handleAgentEvent(evt);
    }
    if (!gotReply) {
      if (didWork) {
        const msgEl = renderMarkdownMessage("Updated workspace files and ran verification.");
        agentFeed.appendChild(msgEl);
      } else {
        appendAgentEl("msg-error", "Copilot finished without a text response. Please try again.");
      }
    }
  } catch (err) {
    appendAgentEl("msg-error", `Connection error: ${escapeHtml(err.message)}. Is the backend server running?`);
  } finally {
    clearInterval(timerId);
    workingEl.remove();
    agentSendBtn.disabled = false;
    agentSendBtn.textContent = "Send";
  }
}

async function handleAgentEvent(evt) {
  if (evt.type === "workspace_changed") {
    await refreshWorkspace();
    if (evt.action === "write_file" && evt.path) {
      await openFile(evt.path, true);
    }
    await runLintNow();
  } else if (evt.type === "simulation_result") {
    applySimulationResult(evt.data);
  } else if (evt.type === "elaboration_result") {
    applyElaborationResult(evt.data);
  } else if (evt.type === "message") {
    state.agentHistory.push({ role: "model", content: evt.content });
    const msgEl = renderMarkdownMessage(evt.content);
    agentFeed.appendChild(msgEl);
    agentFeed.scrollTop = agentFeed.scrollHeight;
  } else if (evt.type === "error") {
    appendAgentEl("msg-error", escapeHtml(evt.message));
  }
}

$("agentForm").onsubmit = (e) => {
  e.preventDefault();
  sendAgentPrompt(agentPrompt.value);
};

agentPrompt.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendAgentPrompt(agentPrompt.value);
  }
});

// Editor Right-Click Context Menu
window.addEventListener("click", () => $("editorCtxMenu").classList.add("hidden"));
$("ctxAskCopilot").onclick = () => {
  if (!cm) return;
  const sel = cm.getSelection().trim();
  if (sel) {
    sendAgentPrompt(`Explain this Verilog snippet:\n\`\`\`verilog\n${sel}\n\`\`\``);
  }
};

// ---------------------------------------------------------------------------
// Settings Modal
// ---------------------------------------------------------------------------

$("settingsBtn").onclick = () => settingsDialog.showModal();
$("closeSettingsBtn").onclick = () => settingsDialog.close();
$("saveSettingsBtn").onclick = (e) => {
  e.preventDefault();
  state.model = $("modelSelect").value;
  state.fontSize = Math.max(11, Math.min(20, parseInt($("fontSizeInput").value || "14", 10)));
  state.tabSize = parseInt($("tabSizeSelect").value || "4", 10);
  state.autoSave = $("autoSaveCheck").checked;

  localStorage.setItem("vp_model", state.model);
  localStorage.setItem("vp_font_size", String(state.fontSize));
  localStorage.setItem("vp_tab_size", String(state.tabSize));
  localStorage.setItem("vp_auto_save", String(state.autoSave));

  $("agentModelBadge").textContent = state.model;
  if (cm) {
    cm.getWrapperElement().style.fontSize = `${state.fontSize}px`;
    cm.setOption("tabSize", state.tabSize);
    cm.setOption("indentUnit", state.tabSize);
    cm.refresh();
  }
  settingsDialog.close();
};

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

init();
