// ynk Chrome extension background worker | Built by github.com/1cbyc

if (typeof importScripts === "function") {
  importScripts("lib/target.js");
}

const CLOUD_API_BASE = "https://ynk-api.nsisong.com";
const SETTINGS_KEY = "ynkExtSettings";
const JOBS_KEY = "ynkExtJobs";
const CONTEXT_MENU_ID = "ynk-download-target";
const MAX_STORED_JOBS = 15;
const TERMINAL_STATUSES = new Set(["completed", "partial", "failed", "cancelled", "blocked"]);

const DEFAULT_SETTINGS = {
  mode: "auto",
  localUrl: "http://127.0.0.1:8765",
  inlineButtons: true,
  autoSaveCloud: true,
  defaultLimit: 5,
  defaultQuality: "best",
  posts: true,
  reels: true,
  tagged: false,
};

let cachedCsrfUrl = "";
let cachedCsrfToken = "";
let pollTimer = null;

function sanitizeLocalUrl(raw) {
  const value = String(raw || DEFAULT_SETTINGS.localUrl).trim().replace(/\/+$/, "");
  try {
    const parsed = new URL(value);
    if (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" || parsed.hostname === "::1")
    ) {
      return `${parsed.protocol}//${parsed.host}`;
    }
  } catch {
    return DEFAULT_SETTINGS.localUrl;
  }
  return DEFAULT_SETTINGS.localUrl;
}

async function getSettings() {
  const stored = await chrome.storage.local.get(SETTINGS_KEY);
  const merged = { ...DEFAULT_SETTINGS, ...(stored[SETTINGS_KEY] || {}) };
  merged.localUrl = sanitizeLocalUrl(merged.localUrl);
  merged.defaultLimit = Math.max(1, Math.min(50, Number(merged.defaultLimit) || 5));
  return merged;
}

async function saveSettings(patch) {
  const current = await getSettings();
  const next = { ...current, ...patch };
  next.localUrl = sanitizeLocalUrl(next.localUrl);
  next.defaultLimit = Math.max(1, Math.min(50, Number(next.defaultLimit) || 5));
  if (!["auto", "local", "cloud"].includes(next.mode)) {
    next.mode = "auto";
  }
  if (!["best", "720p", "480p", "360p", "mp3"].includes(next.defaultQuality)) {
    next.defaultQuality = "best";
  }
  await chrome.storage.local.set({ [SETTINGS_KEY]: next });
  cachedCsrfToken = "";
  return next;
}

async function getStoredJobs() {
  const stored = await chrome.storage.local.get(JOBS_KEY);
  return Array.isArray(stored[JOBS_KEY]) ? stored[JOBS_KEY] : [];
}

async function setStoredJobs(jobs) {
  const trimmed = jobs.slice(0, MAX_STORED_JOBS);
  await chrome.storage.local.set({ [JOBS_KEY]: trimmed });
  updateBadge(trimmed);
  return trimmed;
}

async function upsertJob(job) {
  const jobs = await getStoredJobs();
  const idx = jobs.findIndex((item) => item.id === job.id && item.backend === job.backend);
  if (idx >= 0) {
    jobs[idx] = { ...jobs[idx], ...job };
  } else {
    jobs.unshift(job);
  }
  return setStoredJobs(jobs);
}

function updateBadge(jobs) {
  if (!chrome.action?.setBadgeText) return;
  const activeCount = jobs.filter((j) => j.status === "pending" || j.status === "running").length;
  if (activeCount > 0) {
    if (chrome.action.setBadgeBackgroundColor) {
      chrome.action.setBadgeBackgroundColor({ color: "#E1306C" });
    }
    chrome.action.setBadgeText({ text: String(activeCount) });
  } else {
    chrome.action.setBadgeText({ text: "" });
  }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 4000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function checkLocalHealth(localUrl) {
  try {
    const res = await fetchWithTimeout(`${localUrl}/api/health`, {}, 1500);
    if (!res.ok) return { ok: false, version: null, session: null };
    const health = await res.json().catch(() => ({}));
    let session = null;
    try {
      const sRes = await fetchWithTimeout(`${localUrl}/api/session`, {}, 1500);
      if (sRes.ok) {
        session = await sRes.json();
      }
    } catch {
      session = null;
    }
    return {
      ok: health.status === "ok",
      version: health.version || null,
      session,
    };
  } catch {
    return { ok: false, version: null, session: null };
  }
}

async function checkCloudHealth() {
  try {
    const res = await fetchWithTimeout(`${CLOUD_API_BASE}/api/health`, {}, 3000);
    if (!res.ok) return { ok: false, version: null };
    const data = await res.json().catch(() => ({}));
    return { ok: data.status === "ok", version: data.version || null };
  } catch {
    return { ok: false, version: null };
  }
}

async function fetchLocalCsrfToken(localUrl, force = false) {
  if (!force && cachedCsrfToken && cachedCsrfUrl === localUrl) {
    return cachedCsrfToken;
  }
  const res = await fetchWithTimeout(`${localUrl}/`, { cache: "no-store" }, 3000);
  if (!res.ok) {
    throw new Error("Could not connect to local ynk server.");
  }
  const html = await res.text();
  const match = html.match(/name="ynk-token"\s+content="([^"]+)"/i);
  if (!match || !match[1] || match[1] === "__YNK_TOKEN__") {
    throw new Error("Local ynk server did not provide a valid session token.");
  }
  cachedCsrfUrl = localUrl;
  cachedCsrfToken = match[1];
  return cachedCsrfToken;
}

async function localApi(localUrl, path, options = {}, retried = false) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (method !== "GET") {
    headers["X-YNK-Token"] = await fetchLocalCsrfToken(localUrl, retried);
  }
  const res = await fetchWithTimeout(`${localUrl}${path}`, { ...options, method, headers }, 15000);
  if (res.status === 403 && method !== "GET" && !retried) {
    cachedCsrfToken = "";
    return localApi(localUrl, path, options, true);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Local request failed (${res.status})`);
  }
  return data;
}

async function cloudApi(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetchWithTimeout(
    `${CLOUD_API_BASE}${path}`,
    { ...options, method, headers },
    25000
  );
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Cloud request failed (${res.status})`);
  }
  return data;
}

async function resolveBackend(settings) {
  if (settings.mode === "cloud") {
    return "cloud";
  }
  const local = await checkLocalHealth(settings.localUrl);
  if (local.ok) {
    return "local";
  }
  if (settings.mode === "local") {
    throw new Error("Local ynk server is offline. Run `ynk serve` or switch to Auto/Cloud mode.");
  }
  return "cloud";
}

function buildOptions(settings, override = {}, isCloud = false) {
  const validQualities = new Set(["best", "720p", "480p", "360p", "mp3"]);
  const rawQuality = override.quality || settings.defaultQuality || "best";
  const quality = validQualities.has(rawQuality) ? rawQuality : "best";
  const opts = {
    posts: override.posts !== undefined ? Boolean(override.posts) : Boolean(settings.posts),
    reels: override.reels !== undefined ? Boolean(override.reels) : Boolean(settings.reels),
    tagged: override.tagged !== undefined ? Boolean(override.tagged) : Boolean(settings.tagged),
    stories: isCloud ? false : Boolean(override.stories),
    highlights: isCloud ? false : Boolean(override.highlights),
    oldest_first: Boolean(override.oldest_first),
    quality,
  };
  const limit = override.limit !== undefined ? Number(override.limit) : Number(settings.defaultLimit);
  if (isCloud) {
    opts.limit = 1;
  } else if (Number.isFinite(limit) && limit >= 1) {
    opts.limit = Math.round(limit);
  }
  return opts;
}

function safeDownloadFilename(rawName) {
  const cleaned = String(rawName || "video.mp4").replace(/[^A-Za-z0-9._-]/g, "_");
  return cleaned || "video.mp4";
}

function saveUrlToBrowser(url, filename) {
  if (chrome.downloads?.download) {
    chrome.downloads.download({
      url,
      filename,
      saveAs: false,
    });
    return;
  }
  if (chrome.tabs?.create) {
    chrome.tabs.create({ url });
  }
}

function triggerCloudDownload(job, specificFileName = null) {
  if (!job || !job.id || !job.token) return;
  const files = Array.isArray(job.files) ? job.files : [];
  if (specificFileName) {
    const url = `${CLOUD_API_BASE}/api/public/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(specificFileName)}?token=${encodeURIComponent(job.token)}`;
    saveUrlToBrowser(url, `ynk/${safeDownloadFilename(specificFileName)}`);
    return;
  }
  if (files.length === 1) {
    const first = files[0].name;
    const url = `${CLOUD_API_BASE}/api/public/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(first)}?token=${encodeURIComponent(job.token)}`;
    saveUrlToBrowser(url, `ynk/${safeDownloadFilename(first)}`);
  } else if (files.length > 1) {
    const url = `${CLOUD_API_BASE}/api/public/jobs/${encodeURIComponent(job.id)}/bundle.zip?token=${encodeURIComponent(job.token)}`;
    saveUrlToBrowser(url, `ynk/ynk-${safeDownloadFilename(job.id)}.zip`);
  }
}

function notifyUser(title, message) {
  if (!chrome.notifications?.create) return;
  chrome.notifications.create({
    type: "basic",
    iconUrl: chrome.runtime.getURL("icons/icon128.png"),
    title,
    message,
  });
}

async function pollActiveJobs() {
  const settings = await getSettings();
  const jobs = await getStoredJobs();
  let hasActive = false;
  let changed = false;

  for (let i = 0; i < jobs.length; i += 1) {
    const job = jobs[i];
    if (TERMINAL_STATUSES.has(job.status)) continue;

    try {
      if (job.backend === "local") {
        const detail = await localApi(settings.localUrl, `/api/jobs/${encodeURIComponent(job.id)}`);
        jobs[i] = {
          ...job,
          status: detail.status,
          found: detail.found || 0,
          downloaded: detail.downloaded || 0,
          skipped: detail.skipped || 0,
          failed: detail.failed || 0,
          total_bytes: detail.total_bytes || 0,
          current_file: detail.current_file || "",
          error: detail.error || null,
        };
        changed = true;
        if (detail.status === "completed") {
          notifyUser("ynk download complete", `Saved ${detail.downloaded || 0} video(s) locally for ${job.input}`);
        }
      } else if (job.backend === "cloud" && job.token) {
        const detail = await cloudApi(
          `/api/public/jobs/${encodeURIComponent(job.id)}?token=${encodeURIComponent(job.token)}`
        );
        const updated = {
          ...job,
          status: detail.status,
          found: detail.found || 0,
          downloaded: detail.downloaded || 0,
          skipped: detail.skipped || 0,
          failed: detail.failed || 0,
          total_bytes: detail.total_bytes || 0,
          current_file: detail.current_file || "",
          error: detail.error || null,
          blocked_message: detail.blocked_message || null,
          files: detail.files || [],
        };
        if (
          (detail.status === "completed" || detail.status === "partial") &&
          updated.files.length > 0 &&
          settings.autoSaveCloud &&
          !updated.savedToChrome
        ) {
          updated.savedToChrome = true;
          triggerCloudDownload(updated);
          notifyUser(
            "ynk download ready",
            `Saving ${updated.files.length} file(s) to your Downloads folder.`
          );
        }
        jobs[i] = updated;
        changed = true;
      }
    } catch (err) {
      if (job.backend === "cloud" && String(err.message).includes("404")) {
        jobs[i] = { ...job, status: "failed", error: "Download expired." };
        changed = true;
      }
    }

    if (!TERMINAL_STATUSES.has(jobs[i].status)) {
      hasActive = true;
    }
  }

  if (changed) {
    await setStoredJobs(jobs);
  } else {
    updateBadge(jobs);
  }

  if (!hasActive && pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function ensurePolling() {
  if (pollTimer) return;
  pollTimer = setInterval(() => {
    pollActiveJobs().catch(() => {});
  }, 1500);
}

async function startDownload(inputs, optionsOverride = {}) {
  const cleanInputs = String(inputs || "").trim();
  if (!cleanInputs) {
    throw new Error("Enter an Instagram username, reel URL, or post URL.");
  }

  const settings = await getSettings();
  const backend = await resolveBackend(settings);

  if (backend === "local") {
    const opts = buildOptions(settings, optionsOverride, false);
    const created = await localApi(settings.localUrl, "/api/jobs", {
      method: "POST",
      body: JSON.stringify({ inputs: cleanInputs, options: opts }),
    });
    const record = {
      id: created.job_id,
      backend: "local",
      token: null,
      input: cleanInputs,
      status: "pending",
      found: 0,
      downloaded: 0,
      skipped: 0,
      failed: 0,
      total_bytes: 0,
      current_file: "",
      error: null,
      files: [],
      savedToChrome: false,
      createdAt: Date.now(),
    };
    await upsertJob(record);
    ensurePolling();
    pollActiveJobs().catch(() => {});
    return record;
  }

  const opts = buildOptions(settings, optionsOverride, true);
  const created = await cloudApi("/api/public/jobs", {
    method: "POST",
    body: JSON.stringify({ inputs: cleanInputs, options: opts }),
  });
  const record = {
    id: created.job_id,
    backend: "cloud",
    token: created.token,
    input: cleanInputs,
    status: "pending",
    found: 0,
    downloaded: 0,
    skipped: 0,
    failed: 0,
    total_bytes: 0,
    current_file: "",
    error: null,
    blocked_message: null,
    files: [],
    savedToChrome: false,
    createdAt: Date.now(),
  };
  await upsertJob(record);
  ensurePolling();
  pollActiveJobs().catch(() => {});
  return record;
}

async function previewTarget(inputs, optionsOverride = {}) {
  const cleanInputs = String(inputs || "").trim();
  if (!cleanInputs) {
    throw new Error("Enter an Instagram username, reel URL, or post URL.");
  }
  const settings = await getSettings();
  const backend = await resolveBackend(settings);
  if (backend === "local") {
    const opts = buildOptions(settings, optionsOverride, false);
    const data = await localApi(settings.localUrl, "/api/preview", {
      method: "POST",
      body: JSON.stringify({ inputs: cleanInputs, options: opts }),
    });
    return { backend: "local", targets: data.targets || [] };
  }
  const opts = buildOptions(settings, optionsOverride, true);
  const data = await cloudApi("/api/public/preview", {
    method: "POST",
    body: JSON.stringify({ inputs: cleanInputs, options: opts }),
  });
  return { backend: "cloud", targets: data.targets || [] };
}

async function performJobAction(jobId, backend, action) {
  const settings = await getSettings();
  const jobs = await getStoredJobs();
  const target = jobs.find((j) => j.id === jobId && j.backend === backend);
  if (!target) {
    throw new Error("Job not found.");
  }

  if (backend === "local") {
    await localApi(
      settings.localUrl,
      `/api/jobs/${encodeURIComponent(jobId)}/${encodeURIComponent(action)}`,
      { method: "POST" }
    );
  } else if (backend === "cloud" && action === "cancel" && target.token) {
    await cloudApi(
      `/api/public/jobs/${encodeURIComponent(jobId)}/cancel?token=${encodeURIComponent(target.token)}`,
      { method: "POST" }
    );
  }
  await pollActiveJobs();
  return getStoredJobs();
}

async function setupContextMenu() {
  if (!chrome.contextMenus?.create) return;
  await chrome.contextMenus.removeAll();
  chrome.contextMenus.create({
    id: CONTEXT_MENU_ID,
    title: "Download video with ynk",
    contexts: ["page", "link", "video"],
    documentUrlPatterns: [
      "https://www.instagram.com/*",
      "https://instagram.com/*",
      "https://www.threads.net/*",
      "https://threads.net/*",
      "https://www.threads.com/*",
      "https://threads.com/*",
      "https://www.youtube.com/*",
      "https://m.youtube.com/*",
      "https://music.youtube.com/*",
      "https://youtu.be/*",
      "https://x.com/*",
      "https://www.x.com/*",
      "https://twitter.com/*",
      "https://www.twitter.com/*",
      "https://mobile.twitter.com/*",
    ],
  });
}

chrome.runtime.onInstalled.addListener(() => {
  setupContextMenu().catch(() => {});
  getStoredJobs().then(updateBadge).catch(() => {});
});

chrome.runtime.onStartup.addListener(() => {
  setupContextMenu().catch(() => {});
  getStoredJobs()
    .then((jobs) => {
      updateBadge(jobs);
      if (jobs.some((j) => !TERMINAL_STATUSES.has(j.status))) {
        ensurePolling();
      }
    })
    .catch(() => {});
});

if (chrome.contextMenus?.onClicked) {
  chrome.contextMenus.onClicked.addListener(async (info, tab) => {
    if (info.menuItemId !== CONTEXT_MENU_ID) return;
    const candidate = info.linkUrl || info.pageUrl || tab?.url || "";
    const parsed = self.YnkTarget.parseSupportedUrl(candidate);
    if (!parsed) {
      notifyUser(
        "ynk",
        "Open an Instagram, Threads, YouTube, or Twitter/X video, post, or profile first."
      );
      return;
    }
    try {
      const job = await startDownload(parsed.input);
      const label = job.backend === "local" ? "Queued on local ynk" : "Started cloud download";
      notifyUser("ynk", `${label} for ${parsed.label}`);
    } catch (err) {
      notifyUser("ynk download error", err.message || "Could not start download.");
    }
  });
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    const type = message?.type;
    if (type === "getState") {
      const settings = await getSettings();
      const [local, cloud, jobs] = await Promise.all([
        checkLocalHealth(settings.localUrl),
        checkCloudHealth(),
        getStoredJobs(),
      ]);
      const activeBackend =
        settings.mode === "cloud"
          ? "cloud"
          : settings.mode === "local"
            ? "local"
            : local.ok
              ? "local"
              : "cloud";
      if (jobs.some((j) => !TERMINAL_STATUSES.has(j.status))) {
        ensurePolling();
      }
      return { ok: true, settings, status: { local, cloud, activeBackend }, jobs };
    }

    if (type === "saveSettings") {
      const settings = await saveSettings(message.patch || {});
      return { ok: true, settings };
    }

    if (type === "previewTarget") {
      const result = await previewTarget(message.inputs, message.options || {});
      return { ok: true, ...result };
    }

    if (type === "startDownload") {
      const job = await startDownload(message.inputs, message.options || {});
      return { ok: true, job };
    }

    if (type === "jobAction") {
      const jobs = await performJobAction(message.jobId, message.backend, message.action);
      return { ok: true, jobs };
    }

    if (type === "downloadCloudFile") {
      const jobs = await getStoredJobs();
      const job = jobs.find((j) => j.id === message.jobId && j.backend === "cloud");
      if (!job) throw new Error("Download no longer available.");
      triggerCloudDownload(job, message.filename || null);
      return { ok: true };
    }

    if (type === "openLocalFolder") {
      const settings = await getSettings();
      await localApi(settings.localUrl, "/api/open-folder", {
        method: "POST",
        body: JSON.stringify({ path: null }),
      });
      return { ok: true };
    }

    if (type === "clearFinished") {
      const settings = await getSettings();
      const jobs = await getStoredJobs();
      const remaining = jobs.filter((j) => !TERMINAL_STATUSES.has(j.status));
      await setStoredJobs(remaining);
      try {
        await localApi(settings.localUrl, "/api/jobs/clear-finished", { method: "POST" });
      } catch {
        return { ok: true, jobs: remaining };
      }
      return { ok: true, jobs: remaining };
    }

    return { ok: false, error: "Unknown message type." };
  })()
    .then(sendResponse)
    .catch((err) => {
      sendResponse({ ok: false, error: err?.message || "Unexpected error." });
    });
  return true;
});
