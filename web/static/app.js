// ynk web frontend | Built by github.com/1cbyc

const TOKEN = document.querySelector('meta[name="ynk-token"]')?.getAttribute("content") || "";
const TERMINAL_STATUSES = new Set(["completed", "partial", "failed", "cancelled"]);
const THEME_KEY = "ynk-theme";

const state = {
  loggedIn: false,
  username: null,
  settings: {},
  jobs: new Map(),
  history: [],
  activeTab: "queue",
  lastPreviewInputs: "",
};

let refreshJobsTimer = null;
let refreshHistoryTimer = null;

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeImageUrl(url) {
  if (!url) return "";
  try {
    const parsed = new URL(url, window.location.origin);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
  } catch {
    return "";
  }
  return "";
}

function formatBytes(bytes) {
  const num = Number(bytes || 0);
  if (num <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = num;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${Math.round(value)} B` : `${value.toFixed(1)} ${units[idx]}`;
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "-";
  const total = Math.max(0, Math.round(Number(seconds)));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return mins > 0 ? `${mins}:${String(secs).padStart(2, "0")}` : `${secs}s`;
}

function formatTimestamp(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(0, 16);
  return dt.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function statusPillClass(status) {
  switch (status) {
    case "completed":
      return "pill pill-ok";
    case "running":
    case "pending":
      return "pill pill-accent";
    case "paused":
    case "blocked":
    case "partial":
      return "pill pill-warn";
    case "failed":
      return "pill pill-err";
    default:
      return "pill pill-muted";
  }
}

function showToast(message, { error = false } = {}) {
  const region = document.getElementById("toast-region");
  const el = document.createElement("div");
  el.className = error ? "toast toast-error" : "toast";
  el.textContent = message;
  region.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, 3200);
}

function setBusy(button, busy, busyLabel) {
  if (!button) return;
  const labelTarget = button.querySelector("span") || button;
  if (busy) {
    if (!button.dataset.idleLabel) {
      button.dataset.idleLabel = labelTarget.textContent.trim();
    }
    button.disabled = true;
    button.classList.add("is-loading");
    if (busyLabel) labelTarget.textContent = busyLabel;
  } else {
    button.disabled = false;
    button.classList.remove("is-loading");
    if (button.dataset.idleLabel) {
      labelTarget.textContent = button.dataset.idleLabel;
    }
  }
}

function setFeedback(el, message, kind = "") {
  el.textContent = message || "";
  el.className = "feedback-line";
  if (kind === "ok") el.classList.add("is-ok");
  if (kind === "error") el.classList.add("is-error");
}

function applyTheme(theme) {
  const style = document.createElement("style");
  style.textContent = "*,*::before,*::after{transition:none !important}";
  document.head.appendChild(style);
  if (theme === "dark" || theme === "light") {
    document.documentElement.setAttribute("data-theme", theme);
  } else {
    document.documentElement.removeAttribute("data-theme");
  }
  void document.documentElement.offsetHeight;
  window.requestAnimationFrame(() => style.remove());
}

function initTheme() {
  const saved = window.localStorage.getItem(THEME_KEY);
  if (saved === "dark" || saved === "light") {
    document.documentElement.setAttribute("data-theme", saved);
  }
}

function toggleTheme() {
  const explicit = document.documentElement.getAttribute("data-theme");
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const currentlyDark = explicit ? explicit === "dark" : prefersDark;
  const next = currentlyDark ? "light" : "dark";
  window.localStorage.setItem(THEME_KEY, next);
  applyTheme(next);
}

function switchTab(tabName) {
  state.activeTab = tabName;
  for (const btn of document.querySelectorAll(".tab[data-tab]")) {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  }
  for (const name of ["queue", "history", "settings"]) {
    document.getElementById(`tab-${name}`).classList.toggle("hidden", name !== tabName);
  }
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (options.method && options.method !== "GET") {
    headers["X-YNK-Token"] = TOKEN;
  }
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Request failed (${res.status})`);
  }
  return data;
}

function getOptions() {
  const checkedQuality = document.querySelector('input[name="opt-quality"]:checked');
  const opts = {
    posts: document.getElementById("src-posts").checked,
    reels: document.getElementById("src-reels").checked,
    tagged: document.getElementById("src-tagged").checked,
    stories: document.getElementById("src-stories").checked,
    highlights: document.getElementById("src-highlights").checked,
    oldest_first: document.getElementById("flt-oldest").checked,
    quality: checkedQuality ? checkedQuality.value : "best",
  };
  const since = document.getElementById("flt-since").value;
  const until = document.getElementById("flt-until").value;
  const limit = document.getElementById("flt-limit").value;
  const minDur = document.getElementById("flt-min-dur").value;
  const maxDur = document.getElementById("flt-max-dur").value;
  if (since) opts.since = since;
  if (until) opts.until = until;
  if (limit) opts.limit = Number(limit);
  if (minDur) opts.min_duration = Number(minDur);
  if (maxDur) opts.max_duration = Number(maxDur);
  return opts;
}

function hasAnySourceSelected(opts) {
  return opts.posts || opts.reels || opts.tagged || opts.stories || opts.highlights;
}

function updateFilterBadge() {
  const badge = document.getElementById("filters-count");
  let count = 0;
  if (document.getElementById("flt-since").value) count += 1;
  if (document.getElementById("flt-until").value) count += 1;
  if (document.getElementById("flt-limit").value) count += 1;
  if (document.getElementById("flt-min-dur").value) count += 1;
  if (document.getElementById("flt-max-dur").value) count += 1;
  if (document.getElementById("flt-oldest").checked) count += 1;
  badge.textContent = String(count);
  badge.classList.toggle("hidden", count === 0);
}

function updateClearInputButton() {
  const hasValue = document.getElementById("inputs-box").value.trim().length > 0;
  document.getElementById("btn-clear-input").classList.toggle("hidden", !hasValue);
}

function showInputError(msg) {
  const el = document.getElementById("input-error");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
  } else {
    el.textContent = msg;
    el.classList.remove("hidden");
  }
}

async function refreshBrowsers() {
  const select = document.getElementById("browser-select");
  if (!select) return;
  try {
    const data = await api("/api/session/browsers");
    const browsers = Array.isArray(data.browsers) ? data.browsers : [];
    const current = select.value || "auto";
    select.innerHTML = '<option value="auto">Auto-detect browser</option>';
    const detected = browsers.filter((b) => b.detected);
    const others = browsers.filter((b) => !b.detected);
    for (const browser of [...detected, ...others]) {
      const opt = document.createElement("option");
      opt.value = browser.id;
      opt.textContent = browser.detected ? `${browser.label} (detected)` : browser.label;
      select.appendChild(opt);
    }
    if ([...select.options].some((o) => o.value === current)) {
      select.value = current;
    }
  } catch {
    return;
  }
}

async function refreshSession() {
  const data = await api("/api/session");
  state.loggedIn = Boolean(data.logged_in);
  state.username = data.username || null;

  const pill = document.getElementById("session-pill");
  const statusCard = document.getElementById("login-status-card");
  const browserPanel = document.getElementById("browser-login-panel");
  const passwordDetails = document.getElementById("password-login-details");
  const loginForm = document.getElementById("login-form");
  const twofaForm = document.getElementById("twofa-form");
  const logoutBtn = document.getElementById("btn-logout");
  const srcStories = document.getElementById("src-stories");
  const srcHighlights = document.getElementById("src-highlights");
  const wrapStories = document.getElementById("wrap-stories");
  const wrapHighlights = document.getElementById("wrap-highlights");

  if (state.loggedIn) {
    pill.textContent = `@${state.username}`;
    pill.className = "pill pill-ok pill-interactive";
    statusCard.textContent = `Logged in as @${state.username}. Stories and Highlights are unlocked.`;
    if (browserPanel) browserPanel.classList.add("hidden");
    if (passwordDetails) passwordDetails.classList.add("hidden");
    loginForm.classList.add("hidden");
    twofaForm.classList.add("hidden");
    logoutBtn.classList.remove("hidden");
    srcStories.disabled = false;
    srcHighlights.disabled = false;
    wrapStories.classList.remove("chip-locked");
    wrapHighlights.classList.remove("chip-locked");
    wrapStories.title = "Include Stories";
    wrapHighlights.title = "Include Highlights";
  } else {
    pill.textContent = "Anonymous";
    pill.className = "pill pill-muted pill-interactive";
    statusCard.textContent = "Not logged in (anonymous mode). Import your browser session to unlock Stories, Highlights, and higher rate limits.";
    if (browserPanel) browserPanel.classList.remove("hidden");
    if (passwordDetails) passwordDetails.classList.remove("hidden");
    loginForm.classList.remove("hidden");
    twofaForm.classList.add("hidden");
    logoutBtn.classList.add("hidden");
    srcStories.checked = false;
    srcHighlights.checked = false;
    srcStories.disabled = true;
    srcHighlights.disabled = true;
    wrapStories.classList.add("chip-locked");
    wrapHighlights.classList.add("chip-locked");
    wrapStories.title = "Log in to download Stories";
    wrapHighlights.title = "Log in to download Highlights";
  }
}

async function refreshSettings() {
  const data = await api("/api/settings");
  state.settings = data;
  document.getElementById("set-output-dir").value = data.output_dir || "";
  document.getElementById("set-template").value = data.filename_template || "";
  document.getElementById("set-delay-min").value = data.request_delay_min ?? 2;
  document.getElementById("set-delay-max").value = data.request_delay_max ?? 5;
  document.getElementById("set-metadata").checked = Boolean(data.write_metadata);
  document.getElementById("set-thumbnails").checked = Boolean(data.download_thumbnails);
}

function renderJobActions(job) {
  const id = escapeHtml(job.id);
  const encodedInput = encodeURIComponent(job.input || "");
  if (job.status === "pending" || job.status === "running") {
    return `
      <button type="button" class="btn btn-sm" data-action="pause" data-id="${id}">Pause</button>
      <button type="button" class="btn btn-sm btn-danger" data-action="cancel" data-id="${id}">Cancel</button>
    `;
  }
  if (job.status === "paused" || job.status === "blocked") {
    return `
      <button type="button" class="btn btn-sm btn-primary" data-action="resume" data-id="${id}">Resume</button>
      <button type="button" class="btn btn-sm btn-danger" data-action="cancel" data-id="${id}">Cancel</button>
    `;
  }
  return `
    <button type="button" class="btn btn-sm" data-resync="${encodedInput}">Re-sync</button>
    <button type="button" class="btn btn-sm" data-open-folder="1">Open folder</button>
  `;
}

function renderJobs() {
  const container = document.getElementById("jobs-list");
  const badge = document.getElementById("badge-queue");
  const clearBtn = document.getElementById("btn-clear-finished");
  const jobs = Array.from(state.jobs.values());

  const activeCount = jobs.filter((j) => !TERMINAL_STATUSES.has(j.status)).length;
  const finishedCount = jobs.length - activeCount;

  badge.textContent = String(activeCount || jobs.length);
  badge.classList.toggle("hidden", jobs.length === 0);
  clearBtn.classList.toggle("hidden", finishedCount === 0);

  if (!jobs.length) {
    container.innerHTML = `
      <div class="empty-state">
        <strong>Queue is empty</strong>
        <p>Enter a username or reel URL to start downloading.</p>
      </div>
    `;
    return;
  }

  container.innerHTML = "";
  for (const job of jobs) {
    const done = (job.downloaded || 0) + (job.skipped || 0) + (job.failed || 0);
    const total = job.found || 0;
    const isRunning = job.status === "running" || job.status === "pending";
    const indeterminate = isRunning && total === 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : job.status === "completed" ? 100 : 0;

    const speedPart =
      isRunning && job.speed_bps > 0 ? ` · ${formatBytes(job.speed_bps)}/s` : "";
    const bytesPart = job.total_bytes > 0 ? ` · ${formatBytes(job.total_bytes)}` : "";

    let alertHtml = "";
    if (job.status === "blocked") {
      alertHtml = `<div class="alert alert-warn">${escapeHtml(
        job.error || "Instagram is rate-limiting requests. Wait a few minutes or log in to continue."
      )}</div>`;
    } else if (job.error && (job.status === "failed" || job.status === "partial")) {
      alertHtml = `<div class="alert alert-error">${escapeHtml(job.error)}</div>`;
    }

    const fileChip = job.current_file
      ? `<div class="file-chip" title="${escapeHtml(job.current_file)}">${escapeHtml(job.current_file)}</div>`
      : "";

    const card = document.createElement("article");
    card.className = "job-card";
    card.innerHTML = `
      <div class="job-header">
        <div class="job-title">
          <span class="job-input">${escapeHtml(job.input)}</span>
          <span class="${statusPillClass(job.status)}">${escapeHtml(job.status)}</span>
        </div>
        <div class="actions">${renderJobActions(job)}</div>
      </div>
      <div class="progress-bar ${indeterminate ? "is-indeterminate" : ""}" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100">
        <div class="progress-fill" style="width:${pct}%"></div>
      </div>
      <div class="job-meta">
        <span class="stat-row">
          <span class="stat-item">Found ${total}</span>
          <span class="stat-item">Downloaded ${job.downloaded || 0}</span>
          <span class="stat-item">Skipped ${job.skipped || 0}</span>
          <span class="stat-item">Failed ${job.failed || 0}</span>
        </span>
        <span class="stat-item">${indeterminate ? "Scanning..." : `${pct}%`}${escapeHtml(bytesPart)}${escapeHtml(speedPart)}</span>
      </div>
      ${fileChip}
      ${alertHtml}
    `;
    container.appendChild(card);
  }
}

async function refreshJobs() {
  const data = await api("/api/jobs");
  const next = new Map();
  for (const j of data.jobs || []) {
    next.set(j.id, j);
  }
  state.jobs = next;
  renderJobs();
}

function renderHistory() {
  const container = document.getElementById("history-list");
  const badge = document.getElementById("badge-history");
  const jobs = state.history;

  badge.textContent = String(jobs.length);
  badge.classList.toggle("hidden", jobs.length === 0);

  if (!jobs.length) {
    container.innerHTML = `
      <div class="empty-state">
        <strong>No past downloads yet</strong>
        <p>Completed jobs appear here so you can re-sync new videos with one click.</p>
      </div>
    `;
    return;
  }

  container.innerHTML = "";
  for (const job of jobs) {
    const row = document.createElement("article");
    row.className = "history-row";
    row.innerHTML = `
      <div class="history-head">
        <div class="job-title">
          <span class="job-input">${escapeHtml(job.input)}</span>
          <span class="${statusPillClass(job.status)}">${escapeHtml(job.status)}</span>
        </div>
        <span class="muted">${escapeHtml(formatTimestamp(job.created_at))}</span>
      </div>
      <div class="history-foot">
        <span class="stat-row">
          <span class="stat-item">Found ${job.found || 0}</span>
          <span class="stat-item">Downloaded ${job.downloaded || 0}</span>
          <span class="stat-item">Skipped ${job.skipped || 0}</span>
          <span class="stat-item">Failed ${job.failed || 0}</span>
        </span>
        <div class="actions">
          <button type="button" class="btn btn-sm" data-resync="${encodeURIComponent(job.input || "")}">Re-sync</button>
          <button type="button" class="btn btn-sm" data-open-folder="1">Open folder</button>
        </div>
      </div>
    `;
    container.appendChild(row);
  }
}

async function refreshHistory() {
  const data = await api("/api/history?limit=30");
  state.history = data.jobs || [];
  renderHistory();
}

function scheduleJobsSync() {
  if (refreshJobsTimer) return;
  refreshJobsTimer = window.setTimeout(() => {
    refreshJobsTimer = null;
    refreshJobs().catch(() => {});
  }, 200);
}

function scheduleHistorySync() {
  if (refreshHistoryTimer) return;
  refreshHistoryTimer = window.setTimeout(() => {
    refreshHistoryTimer = null;
    refreshHistory().catch(() => {});
  }, 250);
}

function setConnectionState(mode) {
  const badge = document.getElementById("connection-status");
  const label = badge.querySelector(".conn-label");
  badge.classList.remove("is-live", "is-reconnecting");
  if (mode === "live") {
    badge.classList.add("is-live");
    label.textContent = "Live";
  } else if (mode === "reconnecting") {
    badge.classList.add("is-reconnecting");
    label.textContent = "Reconnecting";
  } else {
    label.textContent = "Connecting";
  }
}

function applyStreamEvent(type, payload) {
  const jobId = payload?.job_id;
  const data = payload?.data || {};
  const existing = jobId ? state.jobs.get(jobId) : null;

  if (!existing) {
    scheduleJobsSync();
    if (type === "job_finished" || type === "cancelled") {
      scheduleHistorySync();
    }
    return;
  }

  if (type === "job_started") {
    existing.status = "running";
  } else if (type === "item_discovered") {
    existing.found = (existing.found || 0) + Number(data.count || 0);
  } else if (type === "item_progress") {
    existing.current_file = String(data.filename || "");
    existing.speed_bps = Number(data.speed_bps || 0);
  } else if (type === "item_downloaded") {
    existing.downloaded = (existing.downloaded || 0) + 1;
    existing.total_bytes = (existing.total_bytes || 0) + Number(data.bytes || 0);
  } else if (type === "item_skipped") {
    existing.skipped = (existing.skipped || 0) + 1;
  } else if (type === "item_failed") {
    existing.failed = (existing.failed || 0) + 1;
  } else if (type === "blocked") {
    existing.status = "blocked";
    existing.error = String(data.message || "");
  } else if (type === "paused") {
    existing.status = "paused";
  } else if (type === "resumed") {
    existing.status = "running";
    existing.error = null;
  } else if (type === "cancelled") {
    existing.status = "cancelled";
    existing.current_file = "";
    existing.speed_bps = 0;
    scheduleHistorySync();
  } else if (type === "job_finished") {
    existing.status = String(data.status || "completed");
    existing.found = Number(data.found ?? existing.found ?? 0);
    existing.downloaded = Number(data.downloaded ?? existing.downloaded ?? 0);
    existing.skipped = Number(data.skipped ?? existing.skipped ?? 0);
    existing.failed = Number(data.failed ?? existing.failed ?? 0);
    existing.total_bytes = Number(data.total_bytes ?? existing.total_bytes ?? 0);
    existing.current_file = "";
    existing.speed_bps = 0;
    scheduleJobsSync();
    scheduleHistorySync();
  }

  renderJobs();
}

function connectEvents() {
  const es = new EventSource("/api/events");
  es.addEventListener("connected", () => setConnectionState("live"));
  es.onopen = () => setConnectionState("live");
  es.onerror = () => setConnectionState("reconnecting");

  const eventTypes = [
    "job_started",
    "item_discovered",
    "item_progress",
    "item_downloaded",
    "item_skipped",
    "item_failed",
    "blocked",
    "paused",
    "resumed",
    "cancelled",
    "job_finished",
  ];
  for (const ev of eventTypes) {
    es.addEventListener(ev, (msg) => {
      try {
        const parsed = JSON.parse(msg.data);
        applyStreamEvent(ev, parsed);
      } catch {
        scheduleJobsSync();
      }
    });
  }
}

function renderPreview(targets) {
  const section = document.getElementById("preview-section");
  const summaryEl = document.getElementById("preview-summary");
  const list = document.getElementById("preview-list");
  list.innerHTML = "";

  const totalVideos = targets.reduce((acc, t) => acc + (t.total_videos || 0), 0);
  summaryEl.textContent = `${targets.length} target${targets.length === 1 ? "" : "s"} · ${totalVideos} video${totalVideos === 1 ? "" : "s"} matched`;

  for (const item of targets) {
    const card = document.createElement("article");
    card.className = "preview-card";
    if (item.error) {
      card.innerHTML = `<div class="alert alert-error" style="margin-top:0">${escapeHtml(
        item.target?.value || "Target"
      )}: ${escapeHtml(item.error)}</div>`;
      list.appendChild(card);
      continue;
    }

    const prof = item.profile || {};
    const displayName = prof.full_name || item.target?.value || "Target";
    const handle = prof.username || item.target?.value || "";
    const pic = safeImageUrl(prof.profile_pic_url);
    const initial = (handle || displayName).slice(0, 1).toUpperCase();
    const avatarHtml = pic
      ? `<img class="avatar" src="${escapeHtml(pic)}" alt="" loading="lazy" />`
      : `<div class="avatar-fallback" aria-hidden="true">${escapeHtml(initial)}</div>`;

    const countChips = Object.entries(item.counts_by_source || {})
      .map(([k, v]) => `<span class="pill pill-muted">${escapeHtml(k)}: ${Number(v)}</span>`)
      .join(" ");

    const items = Array.isArray(item.items) ? item.items : [];
    const itemsHtml = items.length
      ? `
        <details class="preview-items">
          <summary>Inspect ${items.length} matching video${items.length === 1 ? "" : "s"}</summary>
          <div class="preview-table">
            ${items
              .slice(0, 50)
              .map(
                (v) => `
                <div class="preview-item-row">
                  <div class="preview-item-main">
                    <span class="pill pill-muted">${escapeHtml(v.source)}</span>
                    <span class="mono-input">${escapeHtml(v.shortcode)}</span>
                    <span class="preview-caption">${escapeHtml((v.caption || "").slice(0, 60))}</span>
                  </div>
                  <span class="muted">${escapeHtml(formatDuration(v.duration))} · ${escapeHtml(
                  String(v.taken_at || "").slice(0, 10)
                )}</span>
                </div>
              `
              )
              .join("")}
          </div>
        </details>
      `
      : "";

    card.innerHTML = `
      <div class="preview-head">
        ${avatarHtml}
        <div>
          <div><strong>${escapeHtml(displayName)}</strong> <span class="muted">@${escapeHtml(handle)}</span></div>
          <div class="actions" style="margin-top:5px">
            <span class="pill pill-accent">${Number(item.total_videos || 0)} videos</span>
            ${countChips}
          </div>
        </div>
      </div>
      ${itemsHtml}
    `;
    list.appendChild(card);
  }

  section.classList.remove("hidden");
}

async function queueDownload(rawInputs, button) {
  showInputError("");
  const inputs = (rawInputs || "").trim();
  if (!inputs) {
    showInputError("Enter at least one Instagram username or URL.");
    document.getElementById("inputs-box").focus();
    return;
  }
  const options = getOptions();
  if (!hasAnySourceSelected(options)) {
    showInputError("Select at least one video source.");
    return;
  }

  setBusy(button, true, "Queueing...");
  try {
    await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify({ inputs, options }),
    });
    switchTab("queue");
    await refreshJobs();
    showToast("Download added to queue");
  } catch (err) {
    showInputError(err.message);
  } finally {
    setBusy(button, false);
  }
}

async function openOutputFolder() {
  try {
    await api("/api/open-folder", {
      method: "POST",
      body: JSON.stringify({ path: state.settings.output_dir || null }),
    });
    showToast("Opened downloads folder");
  } catch (err) {
    showToast(err.message, { error: true });
  }
}

document.getElementById("btn-theme").addEventListener("click", toggleTheme);

document.getElementById("session-pill").addEventListener("click", () => {
  switchTab("settings");
  if (!state.loggedIn) {
    const btn = document.getElementById("btn-browser-login");
    if (btn) {
      btn.focus();
    } else {
      document.getElementById("login-user").focus();
    }
  }
});

document.getElementById("btn-open-root").addEventListener("click", openOutputFolder);

document.getElementById("inputs-box").addEventListener("input", () => {
  updateClearInputButton();
  showInputError("");
});

document.getElementById("inputs-box").addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
    e.preventDefault();
    const btn = document.getElementById("btn-download");
    queueDownload(document.getElementById("inputs-box").value, btn);
  }
});

document.getElementById("btn-clear-input").addEventListener("click", () => {
  const box = document.getElementById("inputs-box");
  box.value = "";
  updateClearInputButton();
  showInputError("");
  box.focus();
});

for (const id of ["flt-since", "flt-until", "flt-limit", "flt-min-dur", "flt-max-dur", "flt-oldest"]) {
  document.getElementById(id).addEventListener("input", updateFilterBadge);
  document.getElementById(id).addEventListener("change", updateFilterBadge);
}

for (const tabBtn of document.querySelectorAll(".tab[data-tab]")) {
  tabBtn.addEventListener("click", () => switchTab(tabBtn.dataset.tab));
  tabBtn.addEventListener("keydown", (e) => {
    const tabs = Array.from(document.querySelectorAll(".tab[data-tab]"));
    const idx = tabs.indexOf(tabBtn);
    if (e.key === "ArrowRight") {
      e.preventDefault();
      const next = tabs[(idx + 1) % tabs.length];
      switchTab(next.dataset.tab);
      next.focus();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
      switchTab(prev.dataset.tab);
      prev.focus();
    }
  });
}

document.getElementById("btn-preview").addEventListener("click", async () => {
  showInputError("");
  const inputs = document.getElementById("inputs-box").value.trim();
  if (!inputs) {
    showInputError("Enter at least one Instagram username or URL.");
    document.getElementById("inputs-box").focus();
    return;
  }
  const options = getOptions();
  if (!hasAnySourceSelected(options)) {
    showInputError("Select at least one video source.");
    return;
  }

  const btn = document.getElementById("btn-preview");
  setBusy(btn, true, "Scanning...");
  try {
    const data = await api("/api/preview", {
      method: "POST",
      body: JSON.stringify({ inputs, options }),
    });
    state.lastPreviewInputs = inputs;
    renderPreview(data.targets || []);
  } catch (err) {
    showInputError(err.message);
  } finally {
    setBusy(btn, false);
  }
});

document.getElementById("btn-preview-close").addEventListener("click", () => {
  document.getElementById("preview-section").classList.add("hidden");
});

document.getElementById("btn-preview-download").addEventListener("click", async () => {
  const btn = document.getElementById("btn-preview-download");
  const inputs = state.lastPreviewInputs || document.getElementById("inputs-box").value;
  await queueDownload(inputs, btn);
});

document.getElementById("btn-download").addEventListener("click", async () => {
  const btn = document.getElementById("btn-download");
  await queueDownload(document.getElementById("inputs-box").value, btn);
});

document.getElementById("btn-clear-finished").addEventListener("click", async () => {
  try {
    const res = await api("/api/jobs/clear-finished", { method: "POST" });
    await refreshJobs();
    if (res.cleared > 0) {
      showToast(`Cleared ${res.cleared} finished job${res.cleared === 1 ? "" : "s"}`);
    }
  } catch (err) {
    showToast(err.message, { error: true });
  }
});

document.getElementById("btn-refresh-history").addEventListener("click", async () => {
  try {
    await refreshHistory();
    showToast("History refreshed");
  } catch (err) {
    showToast(err.message, { error: true });
  }
});

document.getElementById("jobs-list").addEventListener("click", async (e) => {
  const actionBtn = e.target.closest("button[data-action]");
  if (actionBtn) {
    const { action, id } = actionBtn.dataset;
    actionBtn.disabled = true;
    try {
      await api(`/api/jobs/${encodeURIComponent(id)}/${encodeURIComponent(action)}`, {
        method: "POST",
      });
      await refreshJobs();
    } catch (err) {
      showToast(err.message, { error: true });
    } finally {
      actionBtn.disabled = false;
    }
    return;
  }

  const resyncBtn = e.target.closest("button[data-resync]");
  if (resyncBtn) {
    await queueDownload(decodeURIComponent(resyncBtn.dataset.resync), resyncBtn);
    return;
  }

  const openBtn = e.target.closest("button[data-open-folder]");
  if (openBtn) {
    await openOutputFolder();
  }
});

document.getElementById("history-list").addEventListener("click", async (e) => {
  const resyncBtn = e.target.closest("button[data-resync]");
  if (resyncBtn) {
    await queueDownload(decodeURIComponent(resyncBtn.dataset.resync), resyncBtn);
    return;
  }
  const openBtn = e.target.closest("button[data-open-folder]");
  if (openBtn) {
    await openOutputFolder();
  }
});

document.querySelector(".token-row").addEventListener("click", (e) => {
  const chip = e.target.closest("button[data-token]");
  if (!chip) return;
  const input = document.getElementById("set-template");
  const token = chip.dataset.token;
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? input.value.length;
  input.value = input.value.slice(0, start) + token + input.value.slice(end);
  const nextPos = start + token.length;
  input.focus();
  input.setSelectionRange(nextPos, nextPos);
});

document.getElementById("btn-save-settings").addEventListener("click", async () => {
  const btn = document.getElementById("btn-save-settings");
  const msg = document.getElementById("settings-msg");
  setFeedback(msg, "");
  setBusy(btn, true, "Saving...");
  try {
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        output_dir: document.getElementById("set-output-dir").value.trim(),
        filename_template: document.getElementById("set-template").value.trim(),
        request_delay_min: Number(document.getElementById("set-delay-min").value),
        request_delay_max: Number(document.getElementById("set-delay-max").value),
        write_metadata: document.getElementById("set-metadata").checked,
        download_thumbnails: document.getElementById("set-thumbnails").checked,
      }),
    });
    await refreshSettings();
    setFeedback(msg, "Saved.", "ok");
    showToast("Settings saved");
  } catch (err) {
    setFeedback(msg, err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

document.getElementById("btn-browser-login")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-browser-login");
  const select = document.getElementById("browser-select");
  const msg = document.getElementById("login-msg");
  const browser = select ? select.value : "auto";
  setFeedback(msg, "");
  setBusy(btn, true, "Importing...");
  try {
    const data = await api("/api/login/browser", {
      method: "POST",
      body: JSON.stringify({ browser }),
    });
    const via = data.browser ? ` from ${data.browser}` : "";
    setFeedback(msg, `Connected as @${data.username}${via}.`, "ok");
    await refreshSession();
    showToast(`Imported session for @${data.username}`);
  } catch (err) {
    setFeedback(msg, err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

document.getElementById("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("btn-login-submit");
  const msg = document.getElementById("login-msg");
  const username = document.getElementById("login-user").value.trim();
  const password = document.getElementById("login-pass").value;
  document.getElementById("login-pass").value = "";
  setFeedback(msg, "");
  setBusy(btn, true, "Signing in...");
  try {
    const data = await api("/api/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    if (data.needs_2fa) {
      const browserPanel = document.getElementById("browser-login-panel");
      const passwordDetails = document.getElementById("password-login-details");
      if (browserPanel) browserPanel.classList.add("hidden");
      if (passwordDetails) passwordDetails.classList.add("hidden");
      document.getElementById("login-form").classList.add("hidden");
      document.getElementById("twofa-form").classList.remove("hidden");
      setFeedback(msg, "Enter your 2FA verification code.");
      document.getElementById("login-2fa-code").focus();
    } else {
      setFeedback(msg, `Signed in as @${data.username}.`, "ok");
      await refreshSession();
      showToast(`Logged in as @${data.username}`);
    }
  } catch (err) {
    setFeedback(msg, err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

document.getElementById("twofa-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("btn-twofa-submit");
  const msg = document.getElementById("login-msg");
  const code = document.getElementById("login-2fa-code").value.trim();
  setFeedback(msg, "");
  setBusy(btn, true, "Verifying...");
  try {
    const data = await api("/api/login/2fa", {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    document.getElementById("login-2fa-code").value = "";
    setFeedback(msg, `Signed in as @${data.username}.`, "ok");
    await refreshSession();
    showToast(`Logged in as @${data.username}`);
  } catch (err) {
    setFeedback(msg, err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

document.getElementById("btn-twofa-cancel").addEventListener("click", () => {
  document.getElementById("twofa-form").classList.add("hidden");
  const browserPanel = document.getElementById("browser-login-panel");
  const passwordDetails = document.getElementById("password-login-details");
  if (browserPanel) browserPanel.classList.remove("hidden");
  if (passwordDetails) {
    passwordDetails.classList.remove("hidden");
    passwordDetails.open = true;
  }
  document.getElementById("login-form").classList.remove("hidden");
  setFeedback(document.getElementById("login-msg"), "");
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  const btn = document.getElementById("btn-logout");
  const msg = document.getElementById("login-msg");
  setBusy(btn, true, "Logging out...");
  try {
    await api("/api/logout", { method: "POST" });
    await refreshSession();
    setFeedback(msg, "Logged out.");
    showToast("Session removed");
  } catch (err) {
    setFeedback(msg, err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

(async function init() {
  initTheme();
  updateFilterBadge();
  updateClearInputButton();
  try {
    await Promise.all([
      refreshSession(),
      refreshBrowsers(),
      refreshSettings(),
      refreshJobs(),
      refreshHistory(),
    ]);
  } catch (err) {
    showToast(err.message || "Failed to load initial state", { error: true });
  }
  connectEvents();
})();
