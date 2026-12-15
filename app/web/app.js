const HISTORY_KEY = "docuflow:conversions:v1";
const MAX_HISTORY_BYTES = 4 * 1024 * 1024;
const PERSISTED_STATE_KEYS = [
  "processing_status",
  "documented_source",
  "readme_content",
  "file_analysis",
  "function_metadata",
  "function_call_graph",
  "review_result",
  "review_feedback",
  "rewrite_count",
  "approval_status",
  "source_integrity_status",
  "guardrail_errors",
  "revision_history",
  "human_feedback_history",
  "revision_error",
  "provider",
  "model_name",
];

const ui = {
  sidebar: document.querySelector("#sidebar"),
  mobileMenu: document.querySelector("#mobile-menu"),
  scrim: document.querySelector("#sidebar-scrim"),
  newButton: document.querySelector("#new-conversion"),
  provider: document.querySelector("#provider"),
  modelName: document.querySelector("#model-name"),
  historyList: document.querySelector("#history-list"),
  historyCount: document.querySelector("#history-count"),
  historyEmpty: document.querySelector("#history-empty"),
  historyError: document.querySelector("#history-error"),
  uploadSection: document.querySelector("#upload-section"),
  fileInput: document.querySelector("#source-files"),
  dropzone: document.querySelector("#upload-dropzone"),
  selectedFiles: document.querySelector("#selected-files"),
  generateButton: document.querySelector("#generate-button"),
  uploadHint: document.querySelector("#upload-hint"),
  conversionContent: document.querySelector("#conversion-content"),
  workflowImage: document.querySelector("#workflow-image"),
  toast: document.querySelector("#toast"),
};

const appState = {
  conversions: {},
  activeConversionId: null,
  config: null,
  modelByProvider: {},
  selectedFiles: [],
  busy: false,
  actionBusy: new Set(),
  feedbackDrafts: {},
  activeTabs: {},
  historyError: "",
  toastTimer: null,
  pollTimer: null,
  pollInProgress: false,
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function createId() {
  if (crypto.randomUUID) return crypto.randomUUID().replaceAll("-", "");
  return Array.from(crypto.getRandomValues(new Uint8Array(16)))
    .map((value) => value.toString(16).padStart(2, "0"))
    .join("");
}

async function apiRequest(url, options = {}) {
  const response = await fetch(url, options);
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : null;
  if (!response.ok) {
    throw new Error(body?.error || `Request failed (${response.status}).`);
  }
  return body;
}

function isConversionRunning(conversion) {
  return (conversion.files || []).some((file) =>
    ["queued", "processing"].includes(file.state?.processing_status),
  );
}

function anyConversionRunning() {
  return Object.values(appState.conversions).some(isConversionRunning);
}

function conversationStatus(conversion) {
  const files = conversion.files || [];
  if (files.length === 1) {
    const state = files[0].state || {};
    if (state.__interrupt__) return "awaiting approval";
    return state.processing_status || "unknown";
  }
  const processing = files.filter((file) =>
    ["queued", "processing"].includes(file.state?.processing_status),
  ).length;
  const awaiting = files.filter((file) => file.state?.__interrupt__).length;
  if (processing) return `${files.length} files · ${processing} processing`;
  if (awaiting) return `${files.length} files · ${awaiting} awaiting approval`;
  return `${files.length} files · complete`;
}

function minimalAnalysis(analysis) {
  if (!analysis || typeof analysis !== "object") return analysis;
  return {
    filename: analysis.filename || "",
    functions: (analysis.functions || []).map((fn) => ({ name: fn.name || "" })),
    classes: (analysis.classes || []).map((item) => ({
      name: item.name || "",
      methods: (item.methods || []).map((method) => ({ name: method.name || "" })),
    })),
    calls: analysis.calls || [],
  };
}

function persistableState(state = {}) {
  const saved = {};
  for (const key of PERSISTED_STATE_KEYS) {
    if (Object.hasOwn(state, key)) saved[key] = state[key];
  }
  if (saved.file_analysis) saved.file_analysis = minimalAnalysis(saved.file_analysis);
  return saved;
}

function encodeHistory() {
  const items = Object.values(appState.conversions).map((conversion) => ({
    id: conversion.id,
    filename: conversion.filename || "Untitled",
    created_at: conversion.created_at || "",
    files: (conversion.files || []).map((file) => ({
      id: file.id,
      filename: file.filename || "Untitled",
      created_at: file.created_at || conversion.created_at || "",
      provider: file.provider || file.state?.provider || "",
      model_name: file.model_name || file.state?.model_name || "",
      state: persistableState(file.state),
      awaiting_approval: Boolean(file.state?.__interrupt__),
      action_message: file.action_message || "",
      action_error: file.action_error || "",
    })),
  }));
  return JSON.stringify({ version: 1, items });
}

function persistHistory() {
  try {
    const value = encodeHistory();
    if (value.length * 2 > MAX_HISTORY_BYTES) {
      appState.historyError =
        "Browser history storage is full. Remove older conversions before saving this result.";
      renderHistory();
      return;
    }
    localStorage.setItem(HISTORY_KEY, value);
    appState.historyError = "";
    renderHistory();
  } catch (error) {
    appState.historyError = `Could not save browser history: ${error.message}`;
    renderHistory();
  }
}

async function decodeStoredHistory(value) {
  let document = value;
  if (value.startsWith("z1:")) {
    if (typeof DecompressionStream === "undefined") {
      throw new Error("This browser cannot read compressed history saved by the previous version.");
    }
    const bytes = Uint8Array.from(atob(value.slice(3)), (character) =>
      character.charCodeAt(0),
    );
    const stream = new Blob([bytes]).stream().pipeThrough(
      new DecompressionStream("deflate"),
    );
    document = await new Response(stream).text();
  }

  const payload = JSON.parse(document);
  if (payload?.version !== 1 || !Array.isArray(payload.items)) {
    throw new Error("Saved browser history uses an unsupported format.");
  }

  const restored = {};
  for (const record of payload.items) {
    if (!record || typeof record.id !== "string" || !/^[0-9a-f]{32}$/.test(record.id)) {
      throw new Error("Saved browser history contains an invalid conversion.");
    }
    const files = Array.isArray(record.files)
      ? record.files
      : [{
          id: record.id,
          filename: record.filename,
          created_at: record.created_at,
          state: record.state,
          awaiting_approval: record.awaiting_approval,
          action_message: record.action_message,
          action_error: record.action_error,
        }];
    if (!files.length) throw new Error("Saved browser history contains an empty conversion.");

    const restoredFiles = files.map((file) => {
      if (!file || typeof file.id !== "string" || !/^[0-9a-f]{32}$/.test(file.id)) {
        throw new Error("Saved browser history contains an invalid file.");
      }
      const state = file.state && typeof file.state === "object" ? file.state : {};
      if (["queued", "processing"].includes(state.processing_status)) {
        state.processing_status = "interrupted";
        file.action_error =
          "Processing was interrupted before completion. Start a new conversion to retry.";
      }
      if (file.awaiting_approval) state.__interrupt__ = true;
      return {
        id: file.id,
        filename: file.filename || "Untitled",
        created_at: file.created_at || record.created_at || "",
        provider: file.provider || state.provider || "",
        model_name: file.model_name || state.model_name || "",
        state,
        action_message: file.action_message || "",
        action_error: file.action_error || "",
      };
    });

    restored[record.id] = {
      id: record.id,
      filename: record.filename || restoredFiles[0].filename,
      created_at: record.created_at || "",
      files: restoredFiles,
    };
  }
  return restored;
}

function renderHistory() {
  const conversions = Object.values(appState.conversions).sort((a, b) =>
    String(b.created_at).localeCompare(String(a.created_at)),
  );
  const running = anyConversionRunning();
  ui.historyCount.textContent = String(conversions.length);
  ui.historyEmpty.hidden = conversions.length > 0;
  ui.historyList.innerHTML = conversions.map((conversion) => {
    const active = conversion.id === appState.activeConversionId;
    const filename = conversion.filename || "Untitled";
    const label = filename.length > 23 ? `${filename.slice(0, 20)}...` : filename;
    const date = String(conversion.created_at || "").slice(0, 10);
    return `
      <div class="history-entry">
        <div class="history-row">
          <button class="history-select${active ? " active" : ""}" type="button"
            data-conversion="${escapeHtml(conversion.id)}" title="${escapeHtml(filename)}"
            ${running ? "disabled" : ""}>${escapeHtml(label)}</button>
          <button class="history-delete" type="button" data-delete="${escapeHtml(conversion.id)}"
            aria-label="Remove ${escapeHtml(filename)} from browser history"
            title="Remove from browser history" ${running ? "disabled" : ""}>×</button>
        </div>
        <div class="history-meta">${escapeHtml(conversationStatus(conversion))}${date ? ` · ${escapeHtml(date)}` : ""}</div>
      </div>`;
  }).join("");
  ui.historyError.textContent = appState.historyError;
  ui.historyError.hidden = !appState.historyError;
  ui.newButton.disabled = running;
}

function renderUpload() {
  const isNew = appState.activeConversionId === null;
  ui.uploadSection.hidden = !isNew;
  if (!isNew) return;

  ui.selectedFiles.innerHTML = appState.selectedFiles.length
    ? appState.selectedFiles.map((file) =>
        `<span class="selected-file">${escapeHtml(file.name)} (${(file.size / 1024).toFixed(1)} KB)</span>`,
      ).join("")
    : '<span class="muted">No files selected</span>';
  const modelValid = ui.modelName.value.trim().length > 0;
  ui.generateButton.disabled = appState.busy || !appState.selectedFiles.length || !modelValid;
  if (appState.busy) {
    ui.uploadHint.textContent = "Starting conversion…";
  } else if (!modelValid) {
    ui.uploadHint.textContent = "Enter a model name in Model settings.";
  } else {
    ui.uploadHint.textContent = "";
  }
}

function markdownInline(value) {
  return value
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>");
}

function renderMarkdown(markdown) {
  const codeBlocks = [];
  let source = escapeHtml(markdown || "").replace(
    /```([a-zA-Z0-9_-]*)\n?([\s\S]*?)```/g,
    (_match, _language, code) => {
      const token = `DOCUFLOWCODE${codeBlocks.length}BLOCK`;
      codeBlocks.push(`<pre><code>${code}</code></pre>`);
      return token;
    },
  );
  const blocks = source.split(/\n{2,}/).filter(Boolean).map((block) => {
    const codeMatch = block.match(/^DOCUFLOWCODE(\d+)BLOCK$/);
    if (codeMatch) return codeBlocks[Number(codeMatch[1])];
    const heading = block.match(/^(#{1,3})\s+([\s\S]+)$/);
    if (heading) {
      const level = heading[1].length;
      return `<h${level}>${markdownInline(heading[2])}</h${level}>`;
    }
    const lines = block.split("\n");
    if (lines.every((line) => /^\s*[-*]\s+/.test(line))) {
      return `<ul>${lines.map((line) =>
        `<li>${markdownInline(line.replace(/^\s*[-*]\s+/, ""))}</li>`,
      ).join("")}</ul>`;
    }
    return `<p>${markdownInline(block).replace(/\n/g, "<br>")}</p>`;
  });
  return blocks.join("");
}

function renderReview(review = {}) {
  const passed = Boolean(review.passed);
  const summary = `<p class="review-summary">${passed ? "✓ Review passed" : "⚠ Review needs attention"}</p>`;
  return `${summary}<pre class="json-block">${escapeHtml(JSON.stringify(review, null, 2))}</pre>`;
}

function renderFeedbackHistory(history = []) {
  if (!history.length) return '<p class="muted">No feedback prompts have been submitted for this file.</p>';
  return history.map((entry, index) => `
    <div class="feedback-entry">
      <strong>Feedback prompt ${index + 1}</strong>
      <p>${escapeHtml(entry.feedback || "")}</p>
      <div class="feedback-status">Status: ${escapeHtml(entry.status || "submitted")}</div>
      ${entry.error ? `<div class="feedback-error">${escapeHtml(entry.error)}</div>` : ""}
    </div>`).join("");
}

function renderAutomaticRevisions(history = []) {
  if (!history.length) return '<p class="muted">No automatic rewrite attempts.</p>';
  return history.map((entry) => `
    <details class="auto-revision">
      <summary>Automatic retry ${escapeHtml(entry.rewrite_count ?? "")} — ${escapeHtml(entry.status || "complete")}</summary>
      <p>${escapeHtml(entry.feedback || "")}</p>
      ${entry.error ? `<p class="feedback-error">${escapeHtml(entry.error)}</p>` : ""}
    </details>`).join("");
}

function renderFile(file) {
  const state = file.state || {};
  const id = file.id;
  const status = state.processing_status || "unknown";
  const provider = state.provider || file.provider || "";
  const modelName = state.model_name || file.model_name || "";
  const rewriteCount = state.rewrite_count || 0;
  const warning = ["blocked", "guardrail_failed"].includes(status)
    ? '<div class="notice warning">Human approval is unavailable because this file did not pass input validation or source-integrity checks.</div>'
    : status === "error"
      ? '<div class="notice warning">Processing failed before review. Check the error details and model settings.</div>'
      : "";
  const notices = [
    state.guardrail_errors?.length
      ? `<div class="notice error">${escapeHtml(state.guardrail_errors.join("\n"))}</div>`
      : "",
    warning,
    state.revision_error
      ? `<div class="notice error">${escapeHtml(state.revision_error)}</div>`
      : "",
    file.action_error
      ? `<div class="notice error">${escapeHtml(file.action_error)}</div>`
      : "",
    file.action_message
      ? `<div class="notice success">${escapeHtml(file.action_message)}</div>`
      : "",
  ].join("");

  let tabs = "";
  if (state.documented_source) {
    const availableTabs = [
      ["source", "Documented source"],
      ["readme", "README"],
      ["graph", "Call graph"],
      ["review", "Review"],
      ["feedback", "Feedback history"],
    ];
    const activeTab = appState.activeTabs[id] || "source";
    tabs = `
      <div class="tabs" role="tablist" aria-label="Documentation results">
        ${availableTabs.map(([key, label]) => `
          <button class="tab-button${activeTab === key ? " active" : ""}" role="tab"
            aria-selected="${activeTab === key}" type="button" data-file-tab="${escapeHtml(id)}"
            data-tab="${key}">${label}</button>`).join("")}
      </div>
      <div class="tab-panel" role="tabpanel">
        ${activeTab === "source"
          ? `<pre class="code-block"><code>${escapeHtml(state.documented_source)}</code></pre>`
          : ""}
        ${activeTab === "readme"
          ? `<div class="markdown-body">${renderMarkdown(state.readme_content || "")}</div>`
          : ""}
        ${activeTab === "graph"
          ? `<iframe class="graph-frame" title="Python function call graph" sandbox
              data-graph-file="${escapeHtml(id)}" src="about:blank"></iframe>`
          : ""}
        ${activeTab === "review" ? renderReview(state.review_result || {}) : ""}
        ${activeTab === "feedback" ? renderFeedbackHistory(state.human_feedback_history || []) : ""}
      </div>`;
  }

  let approval = "";
  if (state.__interrupt__) {
    const busy = appState.actionBusy.has(id);
    const retryNotice = rewriteCount >= (appState.config?.max_rewrite_attempts ?? 2)
      ? '<div class="notice warning">The automatic rewrite limit has been reached. You can still submit feedback as many times as needed.</div>'
      : "";
    approval = `
      <section class="human-review">
        <h3>Human review</h3>
        <p>Documentation is ready for your approval.</p>
        <p>Approve, reject, or request revisions as many times as needed.</p>
        ${retryNotice}
        <div class="review-actions">
          <button class="button button-primary" type="button" data-action="approve" data-file="${escapeHtml(id)}" ${busy ? "disabled" : ""}>
            ${busy ? "Working…" : "Approve and save"}
          </button>
          <button class="button button-danger" type="button" data-action="reject" data-file="${escapeHtml(id)}" ${busy ? "disabled" : ""}>
            Reject
          </button>
        </div>
        <label for="feedback-${escapeHtml(id)}" class="muted">Revision feedback</label>
        <textarea class="feedback-input" id="feedback-${escapeHtml(id)}" data-feedback="${escapeHtml(id)}"
          maxlength="5000" placeholder="Describe what should change in the documentation."
          ${busy ? "disabled" : ""}>${escapeHtml(appState.feedbackDrafts[id] || "")}</textarea>
        <div class="feedback-submit-row">
          <button class="button button-secondary" type="button" data-action="revise" data-file="${escapeHtml(id)}"
            ${busy || !(appState.feedbackDrafts[id] || "").trim() ? "disabled" : ""}>
            ${busy ? "Applying revision…" : "Request revision"}
          </button>
          <span class="muted">Human feedback is not limited by the automatic rewrite count.</span>
        </div>
      </section>`;
  }

  const showDownload = status === "saved";
  return `
    <article class="file-card card">
      <div class="file-card-header">
        <div>
          <div class="file-card-title">${escapeHtml(file.filename)}</div>
          <div class="file-status">Status: ${escapeHtml(status)}</div>
          ${provider || modelName
            ? `<div class="file-model">Model: ${escapeHtml(provider)} / ${escapeHtml(modelName)}</div>`
            : ""}
        </div>
        <div class="rewrite-counter">Automatic rewrites: ${escapeHtml(rewriteCount)} / ${escapeHtml(appState.config?.max_rewrite_attempts ?? 2)}</div>
      </div>
      ${notices}
      ${status === "queued" || status === "processing"
        ? '<p class="loading-dots">Generating documentation…</p>'
        : ""}
      ${tabs}
      ${state.revision_history?.length
        ? `<details class="auto-revision"><summary>Automatic rewrite attempts (${state.revision_history.length})</summary>${renderAutomaticRevisions(state.revision_history)}</details>`
        : ""}
      ${approval}
      ${showDownload
        ? `<button class="button button-secondary download-approved" type="button" data-action="download" data-file="${escapeHtml(id)}">Download approved output ZIP</button>`
        : ""}
    </article>`;
}

function renderConversion() {
  renderUpload();
  const conversion = appState.conversions[appState.activeConversionId];
  if (!conversion) {
    ui.conversionContent.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon" aria-hidden="true">↗</div>
        <strong>Select a conversion from history or upload source files</strong>
        <span>Each upload batch opens one conversation containing all selected files.</span>
      </div>`;
    return;
  }
  ui.conversionContent.innerHTML = (conversion.files || []).map(renderFile).join("");
  loadVisibleGraphs();
}

function renderAll() {
  renderHistory();
  renderConversion();
}

function showToast(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add("visible");
  clearTimeout(appState.toastTimer);
  appState.toastTimer = setTimeout(() => ui.toast.classList.remove("visible"), 4500);
}

function setActiveConversion(conversionId) {
  appState.activeConversionId = conversionId;
  appState.selectedFiles = [];
  ui.fileInput.value = "";
  renderAll();
  persistHistory();
  closeSidebar();
}

function updateSelectedFiles(files) {
  appState.selectedFiles = [...files].filter((file) =>
    /\.(py|pyi)$/i.test(file.name),
  );
  renderUpload();
  if (files.length !== appState.selectedFiles.length) {
    showToast("Only Python source files (.py and .pyi) can be selected.");
  }
}

async function startConversion() {
  const files = appState.selectedFiles;
  const provider = ui.provider.value;
  const modelName = ui.modelName.value.trim();
  if (!files.length || !modelName || appState.busy) return;
  if (files.length > (appState.config?.max_files ?? 20)) {
    showToast(`Choose no more than ${appState.config.max_files} files at once.`);
    return;
  }

  const conversationId = createId();
  const createdAt = new Date().toISOString();
  const fileItems = files.map((file, index) => ({
    id: createId(),
    filename: file.name,
    created_at: createdAt,
    provider,
    model_name: modelName,
    state: {
      processing_status: index === 0 ? "processing" : "queued",
      provider,
      model_name: modelName,
    },
    action_message: "",
    action_error: "",
  }));
  const firstName = fileItems[0].filename;
  appState.conversions[conversationId] = {
    id: conversationId,
    filename: fileItems.length === 1 ? firstName : `${firstName} + ${fileItems.length - 1} more`,
    created_at: createdAt,
    files: fileItems,
  };
  appState.activeConversionId = conversationId;
  appState.busy = true;
  renderAll();
  persistHistory();

  const form = new FormData();
  form.append("conversation_id", conversationId);
  form.append("provider", provider);
  form.append("model_name", modelName);
  form.append("file_ids", JSON.stringify(fileItems.map((file) => file.id)));
  files.forEach((file) => form.append("files", file, file.name));
  try {
    const conversion = await apiRequest("/api/conversions", { method: "POST", body: form });
    appState.conversions[conversationId] = conversion;
    appState.historyError = "";
  } catch (error) {
    const conversion = appState.conversions[conversationId];
    conversion.files.forEach((file) => {
      file.state = {
        processing_status: "error",
        provider,
        model_name: modelName,
        guardrail_errors: [`Processing failed: ${error.message}`],
      };
    });
    showToast(error.message);
  } finally {
    appState.busy = false;
    appState.selectedFiles = [];
    ui.fileInput.value = "";
    renderAll();
    persistHistory();
    schedulePolling();
  }
}

async function refreshConversion(conversion) {
  try {
    const result = await apiRequest(`/api/conversions/${encodeURIComponent(conversion.id)}`);
    appState.conversions[conversion.id] = result;
    return;
  } catch (error) {
    if (!error.message.includes("not active")) throw error;
  }

  await Promise.all((conversion.files || []).map(async (file) => {
    try {
      const result = await apiRequest(`/api/files/${encodeURIComponent(file.id)}`);
      file.state = result.state;
      file.action_error = "";
    } catch (error) {
      if (error.message.includes("No saved conversion")) {
        if (["queued", "processing"].includes(file.state?.processing_status)) {
          file.state.processing_status = "interrupted";
          file.action_error =
            "Processing was interrupted before completion. Start a new conversion to retry.";
        }
      } else {
        file.action_error = error.message;
      }
    }
  }));
}

async function syncHistory() {
  if (appState.pollInProgress) return;
  appState.pollInProgress = true;
  try {
    const conversions = Object.values(appState.conversions);
    await Promise.all(conversions.map((conversion) => refreshConversion(conversion)));
    renderAll();
    persistHistory();
  } finally {
    appState.pollInProgress = false;
    schedulePolling();
  }
}

function schedulePolling() {
  clearTimeout(appState.pollTimer);
  if (!anyConversionRunning()) return;
  appState.pollTimer = setTimeout(syncHistory, 1300);
}

async function performAction(fileId, action) {
  const conversion = Object.values(appState.conversions).find((entry) =>
    entry.files.some((file) => file.id === fileId),
  );
  const file = conversion?.files.find((entry) => entry.id === fileId);
  if (!file) return;
  const feedback = appState.feedbackDrafts[fileId] || "";
  if (action === "revise" && !feedback.trim()) return;

  appState.actionBusy.add(fileId);
  file.action_error = "";
  renderAll();
  try {
    const result = await apiRequest(`/api/files/${encodeURIComponent(fileId)}/actions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ action, feedback: action === "revise" ? feedback.trim() : "" }),
    });
    file.state = result.state;
    file.action_message = result.action_message || "";
    file.action_error = result.action_error || "";
    if (action === "revise") {
      appState.feedbackDrafts[fileId] = "";
      appState.activeTabs[fileId] = "feedback";
    }
  } catch (error) {
    file.action_error = error.message;
  } finally {
    appState.actionBusy.delete(fileId);
    renderAll();
    persistHistory();
    schedulePolling();
  }
}

async function downloadApproved(fileId) {
  try {
    const response = await fetch(`/api/files/${encodeURIComponent(fileId)}/download.zip`);
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(body?.error || `Download failed (${response.status}).`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    const file = Object.values(appState.conversions)
      .flatMap((conversion) => conversion.files || [])
      .find((entry) => entry.id === fileId);
    const stem = file?.filename?.replace(/\.[^.]+$/, "") || "documentation";
    link.download = `${stem}_approved.zip`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  } catch (error) {
    showToast(error.message);
  }
}

async function loadVisibleGraphs() {
  const frames = [...document.querySelectorAll("iframe[data-graph-file]")];
  await Promise.all(frames.map(async (frame) => {
    if (frame.dataset.loaded === "true") return;
    frame.dataset.loaded = "true";
    try {
      const response = await fetch(`/api/files/${encodeURIComponent(frame.dataset.graphFile)}/call-graph.svg`);
      if (!response.ok) throw new Error("Call graph is not available yet.");
      const svg = await response.text();
      frame.srcdoc = svg;
    } catch (error) {
      frame.srcdoc = `<p style="font:12px Segoe UI,sans-serif;color:#7889a6;padding:12px">${escapeHtml(error.message)}</p>`;
    }
  }));
}

function closeSidebar() {
  ui.sidebar.classList.remove("open");
  ui.scrim.classList.remove("visible");
  ui.mobileMenu.setAttribute("aria-expanded", "false");
}

async function loadWorkflowDiagram() {
  try {
    const response = await fetch("/api/workflow.svg");
    if (!response.ok) throw new Error(`Could not load workflow diagram (${response.status}).`);
    const svg = await response.text();
    const frame = document.createElement("iframe");
    frame.title = "Code documentation workflow diagram";
    frame.setAttribute("sandbox", "");
    frame.srcdoc = svg;
    ui.workflowImage.replaceChildren(frame);
  } catch (error) {
    ui.workflowImage.textContent = error.message;
  }
}

function loadConfig(config) {
  appState.config = config;
  ui.provider.value = config.provider;
  appState.modelByProvider = { ...config.models };
  ui.modelName.value = appState.modelByProvider[config.provider];
  renderUpload();
}

async function initialize() {
  const [configResult, historyResult] = await Promise.allSettled([
    apiRequest("/api/config"),
    (async () => {
      const saved = localStorage.getItem(HISTORY_KEY);
      return saved ? decodeStoredHistory(saved) : {};
    })(),
  ]);
  if (configResult.status === "fulfilled") {
    loadConfig(configResult.value);
  } else {
    appState.historyError = `Could not load application settings: ${configResult.reason.message}`;
  }
  if (historyResult.status === "fulfilled") {
    appState.conversions = historyResult.value;
    const latest = Object.values(appState.conversions).sort((a, b) =>
      String(b.created_at).localeCompare(String(a.created_at)),
    )[0];
    appState.activeConversionId = latest?.id ?? null;
  } else {
    appState.historyError = `Could not read saved browser history: ${historyResult.reason.message}`;
  }
  renderAll();
  loadWorkflowDiagram();
  if (Object.keys(appState.conversions).length) {
    await syncHistory();
  }
}

ui.newButton.addEventListener("click", () => {
  appState.activeConversionId = null;
  appState.selectedFiles = [];
  appState.feedbackDrafts = {};
  ui.fileInput.value = "";
  renderAll();
  closeSidebar();
});

ui.provider.addEventListener("change", () => {
  const currentProvider = ui.provider.value;
  ui.modelName.value =
    appState.modelByProvider[currentProvider] || appState.config?.models[currentProvider] || "";
  renderUpload();
});

ui.modelName.addEventListener("input", () => {
  appState.modelByProvider[ui.provider.value] = ui.modelName.value;
  renderUpload();
});

ui.fileInput.addEventListener("change", () => updateSelectedFiles(ui.fileInput.files));
ui.generateButton.addEventListener("click", startConversion);
ui.dropzone.addEventListener("dragover", (event) => {
  event.preventDefault();
  ui.dropzone.classList.add("dragover");
});
ui.dropzone.addEventListener("dragleave", () => ui.dropzone.classList.remove("dragover"));
ui.dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  ui.dropzone.classList.remove("dragover");
  updateSelectedFiles(event.dataTransfer.files);
});

ui.historyList.addEventListener("click", (event) => {
  const select = event.target.closest("[data-conversion]");
  const remove = event.target.closest("[data-delete]");
  if (select) {
    setActiveConversion(select.dataset.conversion);
  } else if (remove) {
    delete appState.conversions[remove.dataset.delete];
    if (appState.activeConversionId === remove.dataset.delete) {
      appState.activeConversionId = null;
    }
    renderAll();
    persistHistory();
  }
});

ui.conversionContent.addEventListener("input", (event) => {
  const field = event.target.closest("[data-feedback]");
  if (!field) return;
  appState.feedbackDrafts[field.dataset.feedback] = field.value;
  const submit = ui.conversionContent.querySelector(
    `[data-action="revise"][data-file="${CSS.escape(field.dataset.feedback)}"]`,
  );
  if (submit) submit.disabled = appState.actionBusy.has(field.dataset.feedback) || !field.value.trim();
});

ui.conversionContent.addEventListener("click", (event) => {
  const tab = event.target.closest("[data-file-tab]");
  const button = event.target.closest("[data-action]");
  if (tab) {
    appState.activeTabs[tab.dataset.fileTab] = tab.dataset.tab;
    renderConversion();
  } else if (button) {
    const { action, file } = button.dataset;
    if (action === "download") downloadApproved(file);
    else performAction(file, action);
  }
});

ui.mobileMenu.addEventListener("click", () => {
  const open = ui.sidebar.classList.toggle("open");
  ui.scrim.classList.toggle("visible", open);
  ui.mobileMenu.setAttribute("aria-expanded", String(open));
});
ui.scrim.addEventListener("click", closeSidebar);

initialize().catch((error) => {
  appState.historyError = error.message;
  renderAll();
});
