// ynk Chrome extension popup controller | Built by github.com/1cbyc

const JOBS_KEY = "ynkExtJobs";
const TERMINAL_STATUSES = new Set(["completed", "partial", "failed", "cancelled", "blocked"]);

const MODE_HINTS = {
  auto: "Uses your local ynk server when running, otherwise downloads through Cloud mode.",
  local: "Talks only to your local ynk server (ynk serve). Keeps videos in your local archive.",
  cloud: "Downloads 1 public video per request to your browser Downloads without a local server. Run ynk locally for unlimited batch downloads.",
};

const uiState = {
  settings: null,
  status: null,
  jobs: [],
  detected: null,
  selectedMode: "auto",
};

function createEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = String(text);
  return el;
}

function sendMsg(payload) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(payload, (response) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
        return;
      }
      if (!response?.ok) {
        reject(new Error(response?.error || "Request failed."));
        return;
      }
      resolve(response);
    });
  });
}

function showError(msg) {
  const el = document.getElementById("error-box");
  if (!msg) {
    el.textContent = "";
    el.classList.add("hidden");
  } else {
    el.textContent = msg;
    el.classList.remove("hidden");
  }
}

function switchTab(name) {
  for (const btn of document.querySelectorAll(".tab[data-tab]")) {
    const active = btn.dataset.tab === name;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  }
  for (const id of ["download", "jobs", "settings"]) {
    document.getElementById(`panel-${id}`).classList.toggle("hidden", id !== name);
  }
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

function renderBackendStatus() {
  const pill = document.getElementById("backend-pill");
  const openUiBtn = document.getElementById("btn-open-ui");
  const openFolderBtn = document.getElementById("btn-open-folder");
  const st = uiState.status;
  if (!st) return;

  openUiBtn.classList.toggle("hidden", !st.local?.ok);
  openFolderBtn.classList.toggle("hidden", !st.local?.ok);

  if (st.activeBackend === "local" && st.local?.ok) {
    const user = st.local.session?.logged_in ? `@${st.local.session.username}` : "Local";
    pill.textContent = `Local · ${user === "Local" ? "Ready" : user}`;
    pill.className = "pill pill-ok";
  } else if (st.activeBackend === "local" && !st.local?.ok) {
    pill.textContent = "Local offline";
    pill.className = "pill pill-warn";
  } else if (st.cloud?.ok) {
    pill.textContent = "Cloud ready";
    pill.className = "pill pill-accent";
  } else {
    pill.textContent = "Offline";
    pill.className = "pill pill-err";
  }
}

function renderJobs() {
  const container = document.getElementById("jobs-list");
  const badge = document.getElementById("jobs-badge");
  const clearBtn = document.getElementById("btn-clear-finished");
  const jobs = uiState.jobs || [];

  const activeCount = jobs.filter((j) => !TERMINAL_STATUSES.has(j.status)).length;
  const finishedCount = jobs.length - activeCount;

  badge.textContent = String(activeCount || jobs.length);
  badge.classList.toggle("hidden", jobs.length === 0);
  clearBtn.classList.toggle("hidden", finishedCount === 0);

  if (!jobs.length) {
    container.replaceChildren();
    const empty = createEl("div", "empty-state");
    empty.appendChild(createEl("strong", "", "No downloads yet"));
    empty.appendChild(createEl("div", "", "Pick a reel, post, or profile in the Download tab."));
    container.appendChild(empty);
    return;
  }

  container.replaceChildren();
  for (const job of jobs) {
    const total = job.found || 0;
    const done = (job.downloaded || 0) + (job.skipped || 0) + (job.failed || 0);
    const pct =
      job.status === "completed"
        ? 100
        : total > 0
          ? Math.min(100, Math.round((done / total) * 100))
          : 0;

    const actionButtons = [];
    const makeActionBtn = (label, dataset) => {
      const btn = createEl("button", "btn btn-sm", label);
      btn.type = "button";
      for (const [k, v] of Object.entries(dataset)) {
        btn.dataset[k] = v;
      }
      return btn;
    };

    if (job.status === "pending" || job.status === "running") {
      if (job.backend === "local") {
        actionButtons.push(
          makeActionBtn("Pause", { jobAction: "pause", id: job.id, backend: job.backend })
        );
      }
      actionButtons.push(
        makeActionBtn("Cancel", { jobAction: "cancel", id: job.id, backend: job.backend })
      );
    } else if (job.status === "paused" && job.backend === "local") {
      actionButtons.push(
        makeActionBtn("Resume", { jobAction: "resume", id: job.id, backend: "local" }),
        makeActionBtn("Cancel", { jobAction: "cancel", id: job.id, backend: "local" })
      );
    } else if (job.backend === "cloud" && Array.isArray(job.files) && job.files.length > 0) {
      const isMp3 = job.files.length === 1 && String(job.files[0].name || "").endsWith(".mp3");
      const label =
        job.files.length > 1 ? `Save ZIP (${job.files.length})` : isMp3 ? "Save MP3" : "Save MP4";
      actionButtons.push(makeActionBtn(label, { cloudSave: job.id }));
    } else if (job.backend === "local" && uiState.status?.local?.ok) {
      actionButtons.push(makeActionBtn("Open folder", { openLocalFolder: "1" }));
    }

    const card = createEl("article", "job-card");
    const head = createEl("div", "job-head");
    const titleWrap = createEl("div", "job-title");
    const inputSpan = createEl("span", "job-input", job.input || "");
    inputSpan.title = job.input || "";
    titleWrap.append(
      inputSpan,
      createEl("span", "pill pill-muted", job.backend === "local" ? "Local" : "Cloud")
    );
    head.append(titleWrap, createEl("span", statusPillClass(job.status), job.status || ""));

    const track = createEl("div", "progress-track");
    const fill = createEl("div", "progress-fill");
    fill.style.width = `${pct}%`;
    track.appendChild(fill);

    const meta = createEl("div", "job-meta");
    meta.append(
      createEl(
        "span",
        "",
        `Found ${total} · Downloaded ${job.downloaded || 0} · Failed ${job.failed || 0}`
      ),
      createEl("span", "", window.YnkTarget.formatBytes(job.total_bytes || 0))
    );

    card.append(head, track, meta);

    const errText = job.blocked_message || job.error;
    if (errText) {
      const errEl = createEl(
        "div",
        `alert ${job.status === "blocked" ? "alert-warn" : "alert-error"}`,
        errText
      );
      errEl.style.marginTop = "6px";
      card.appendChild(errEl);
    }

    if (actionButtons.length) {
      const actionsRow = createEl("div", "job-actions");
      actionsRow.append(...actionButtons);
      card.appendChild(actionsRow);
    }

    container.appendChild(card);
  }
}

function renderSettingsForm() {
  const s = uiState.settings;
  if (!s) return;
  uiState.selectedMode = s.mode || "auto";
  for (const btn of document.querySelectorAll(".mode-btn[data-mode]")) {
    btn.classList.toggle("is-active", btn.dataset.mode === uiState.selectedMode);
  }
  document.getElementById("mode-hint").textContent = MODE_HINTS[uiState.selectedMode] || "";
  document.getElementById("set-local-url").value = s.localUrl || "http://127.0.0.1:8765";
  document.getElementById("set-default-limit").value = s.defaultLimit ?? 5;
  document.getElementById("set-default-quality").value = s.defaultQuality || "best";
  document.getElementById("set-inline-buttons").checked = s.inlineButtons !== false;
  document.getElementById("set-auto-save").checked = s.autoSaveCloud !== false;

  document.getElementById("opt-posts").checked = s.posts !== false;
  document.getElementById("opt-reels").checked = s.reels !== false;
  document.getElementById("opt-tagged").checked = Boolean(s.tagged);
  document.getElementById("opt-limit").value = s.defaultLimit ?? 5;
  document.getElementById("opt-quality").value = s.defaultQuality || "best";
}

async function detectActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const parsed = tab?.url ? window.YnkTarget.parseInstagramUrl(tab.url) : null;
  uiState.detected = parsed;

  const bar = document.getElementById("detected-bar");
  const text = document.getElementById("detected-text");
  const box = document.getElementById("input-targets");

  if (parsed) {
    text.textContent = `Current tab: ${parsed.label}`;
    bar.classList.remove("hidden");
    if (!box.value.trim()) {
      box.value = parsed.input;
    }
    if (parsed.sourceHint === "reels") {
      document.getElementById("opt-posts").checked = false;
      document.getElementById("opt-reels").checked = true;
    } else if (parsed.sourceHint === "tagged") {
      document.getElementById("opt-posts").checked = false;
      document.getElementById("opt-reels").checked = false;
      document.getElementById("opt-tagged").checked = true;
    }
  } else {
    bar.classList.add("hidden");
  }
}

function readComposerOptions() {
  return {
    posts: document.getElementById("opt-posts").checked,
    reels: document.getElementById("opt-reels").checked,
    tagged: document.getElementById("opt-tagged").checked,
    limit: Number(document.getElementById("opt-limit").value) || 5,
    quality: document.getElementById("opt-quality").value || "best",
  };
}

async function loadState() {
  const res = await sendMsg({ type: "getState" });
  uiState.settings = res.settings;
  uiState.status = res.status;
  uiState.jobs = res.jobs || [];
  renderBackendStatus();
  renderSettingsForm();
  renderJobs();
}

for (const btn of document.querySelectorAll(".tab[data-tab]")) {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
}

document.getElementById("btn-open-ui").addEventListener("click", () => {
  const url = uiState.settings?.localUrl || "http://127.0.0.1:8765";
  chrome.tabs.create({ url });
});

document.getElementById("btn-use-detected").addEventListener("click", () => {
  if (!uiState.detected) return;
  document.getElementById("input-targets").value = uiState.detected.input;
  showError("");
});

document.getElementById("btn-close-preview").addEventListener("click", () => {
  document.getElementById("preview-box").classList.add("hidden");
});

document.getElementById("btn-preview").addEventListener("click", async () => {
  showError("");
  const inputs = document.getElementById("input-targets").value.trim();
  if (!inputs) return showError("Enter an Instagram username or URL.");

  const btn = document.getElementById("btn-preview");
  btn.disabled = true;
  btn.textContent = "Scanning...";
  try {
    const res = await sendMsg({
      type: "previewTarget",
      inputs,
      options: readComposerOptions(),
    });
    const box = document.getElementById("preview-box");
    const items = document.getElementById("preview-items");
    const title = document.getElementById("preview-title");
    const targets = res.targets || [];
    title.textContent = `Preview (${res.backend === "local" ? "Local" : "Cloud"})`;
    items.replaceChildren();
    for (const entry of targets) {
      if (entry.error) {
        items.appendChild(
          createEl(
            "div",
            "alert alert-error",
            `${entry.target?.value || "Target"}: ${entry.error}`
          )
        );
        continue;
      }
      const name = entry.profile?.username
        ? `@${entry.profile.username}`
        : entry.target?.value || "Target";
      const row = createEl("div", "preview-row");
      row.append(
        createEl("strong", "mono", name),
        createEl("span", "pill pill-accent", `${Number(entry.total_videos || 0)} video(s)`)
      );
      items.appendChild(row);
    }
    box.classList.remove("hidden");
  } catch (err) {
    showError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Preview";
  }
});

document.getElementById("btn-download").addEventListener("click", async () => {
  showError("");
  const inputs = document.getElementById("input-targets").value.trim();
  if (!inputs) return showError("Enter an Instagram username or URL.");

  const btn = document.getElementById("btn-download");
  btn.disabled = true;
  btn.textContent = "Starting...";
  try {
    await sendMsg({
      type: "startDownload",
      inputs,
      options: readComposerOptions(),
    });
    await loadState();
    switchTab("jobs");
  } catch (err) {
    showError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Download videos";
  }
});

document.getElementById("jobs-list").addEventListener("click", async (e) => {
  const actionBtn = e.target.closest("button[data-job-action]");
  if (actionBtn) {
    actionBtn.disabled = true;
    try {
      const res = await sendMsg({
        type: "jobAction",
        jobId: actionBtn.dataset.id,
        backend: actionBtn.dataset.backend,
        action: actionBtn.dataset.jobAction,
      });
      uiState.jobs = res.jobs || [];
      renderJobs();
    } catch (err) {
      showError(err.message);
    } finally {
      actionBtn.disabled = false;
    }
    return;
  }

  const cloudBtn = e.target.closest("button[data-cloud-save]");
  if (cloudBtn) {
    await sendMsg({ type: "downloadCloudFile", jobId: cloudBtn.dataset.cloudSave }).catch(() => {});
    return;
  }

  const folderBtn = e.target.closest("button[data-open-local-folder]");
  if (folderBtn) {
    await sendMsg({ type: "openLocalFolder" }).catch(() => {});
  }
});

document.getElementById("btn-open-folder").addEventListener("click", () => {
  sendMsg({ type: "openLocalFolder" }).catch(() => {});
});

document.getElementById("btn-clear-finished").addEventListener("click", async () => {
  const res = await sendMsg({ type: "clearFinished" }).catch(() => null);
  if (res) {
    uiState.jobs = res.jobs || [];
    renderJobs();
  }
});

for (const modeBtn of document.querySelectorAll(".mode-btn[data-mode]")) {
  modeBtn.addEventListener("click", () => {
    uiState.selectedMode = modeBtn.dataset.mode;
    for (const btn of document.querySelectorAll(".mode-btn[data-mode]")) {
      btn.classList.toggle("is-active", btn.dataset.mode === uiState.selectedMode);
    }
    document.getElementById("mode-hint").textContent = MODE_HINTS[uiState.selectedMode] || "";
  });
}

document.getElementById("btn-save-settings").addEventListener("click", async () => {
  const feedback = document.getElementById("settings-feedback");
  feedback.textContent = "";
  try {
    await sendMsg({
      type: "saveSettings",
      patch: {
        mode: uiState.selectedMode,
        localUrl: document.getElementById("set-local-url").value.trim(),
        defaultLimit: Number(document.getElementById("set-default-limit").value) || 5,
        defaultQuality: document.getElementById("set-default-quality").value || "best",
        inlineButtons: document.getElementById("set-inline-buttons").checked,
        autoSaveCloud: document.getElementById("set-auto-save").checked,
      },
    });
    await loadState();
    feedback.textContent = "Saved.";
  } catch (err) {
    feedback.textContent = err.message;
  }
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes[JOBS_KEY]) {
    uiState.jobs = changes[JOBS_KEY].newValue || [];
    renderJobs();
  }
});

(async function init() {
  try {
    await Promise.all([loadState(), detectActiveTab()]);
  } catch (err) {
    showError(err.message);
  }
})();
