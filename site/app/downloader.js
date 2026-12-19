// ynk.nsisong.com/app | Built by github.com/1cbyc

(() => {
  const apiMeta = document.querySelector('meta[name="ynk-api-base"]');
  const API_BASE = (apiMeta ? apiMeta.content : "https://ynk-api.nsisong.com").replace(/\/+$/, "");

  const statusBadge = document.getElementById("api-status-badge");
  const inputsBox = document.getElementById("hosted-inputs");
  const errBox = document.getElementById("hosted-error");
  const previewBtn = document.getElementById("btn-hosted-preview");
  const downloadBtn = document.getElementById("btn-hosted-download");
  const previewCard = document.getElementById("hosted-preview-card");
  const previewBody = document.getElementById("hosted-preview-body");
  const jobCard = document.getElementById("hosted-job-card");
  const jobBody = document.getElementById("hosted-job-body");
  const cancelBtn = document.getElementById("btn-hosted-cancel");

  let currentJob = null;
  let activeStream = null;
  let pollTimer = null;

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    let idx = 0;
    let val = bytes;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  }

  function showError(msg) {
    if (!msg) {
      errBox.textContent = "";
      errBox.classList.add("hidden");
      return;
    }
    errBox.textContent = msg;
    errBox.classList.remove("hidden");
  }

  function getSelectedQuality() {
    const checked = document.querySelector('input[name="h-quality"]:checked');
    return checked ? checked.value : "best";
  }

  function collectOptions(qualityOverride = null) {
    const minDur = document.getElementById("h-min-dur").value;
    const maxDur = document.getElementById("h-max-dur").value;
    return {
      posts: document.getElementById("h-src-posts").checked,
      reels: document.getElementById("h-src-reels").checked,
      tagged: document.getElementById("h-src-tagged").checked,
      stories: false,
      highlights: false,
      limit: 1,
      since: document.getElementById("h-since").value || null,
      until: document.getElementById("h-until").value || null,
      min_duration: minDur !== "" ? Number(minDur) : null,
      max_duration: maxDur !== "" ? Number(maxDur) : null,
      oldest_first: document.getElementById("h-oldest").checked,
      quality: qualityOverride || getSelectedQuality(),
    };
  }

  async function apiFetch(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Request failed (${resp.status})`);
    }
    return data;
  }

  async function checkHealth() {
    try {
      const data = await apiFetch("/api/health");
      statusBadge.textContent = `API online · v${data.version || "0.1.5"}`;
      statusBadge.classList.add("is-ok");
    } catch {
      statusBadge.textContent = "API unreachable";
      statusBadge.classList.add("is-warn");
    }
  }

  function renderPreview(data) {
    previewCard.classList.remove("hidden");
    const targets = data.targets || [];
    if (!targets.length) {
      previewBody.innerHTML = '<p class="muted">No videos found.</p>';
      return;
    }
    previewBody.innerHTML = targets
      .map((entry) => {
        if (entry.error) {
          return `<div class="app-alert app-alert-warn"><strong>${escapeHtml(entry.target.value)}</strong>: ${escapeHtml(entry.error)}</div>`;
        }
        const profile = entry.profile;
        const title = profile
          ? `@${escapeHtml(profile.username)}${profile.full_name ? ` (${escapeHtml(profile.full_name)})` : ""}`
          : escapeHtml(entry.target.value);
        const counts = Object.entries(entry.counts_by_source || {})
          .map(([k, v]) => `${escapeHtml(k)}: ${v}`)
          .join(" · ");
        const itemsHtml = (entry.items || [])
          .map((item) => {
            const dims = item.width && item.height ? `${item.width}x${item.height}` : "";
            const hdLabel = dims ? `Download HD ${dims}` : "Download HD";
            const itemUrl =
              item.post_url ||
              (item.platform === "threads"
                ? `https://www.threads.com/t/${encodeURIComponent(item.shortcode)}`
                : item.platform === "youtube"
                  ? `https://www.youtube.com/watch?v=${encodeURIComponent(item.shortcode)}`
                  : item.platform === "twitter"
                    ? `https://x.com/i/web/status/${encodeURIComponent(item.shortcode)}`
                    : `https://www.instagram.com/p/${encodeURIComponent(item.shortcode)}/`);
            return `<div class="app-item-row">
              <div class="app-item-info">
                <span class="mono">${escapeHtml(item.shortcode)}${item.slide ? `#${item.slide}` : ""}</span>
                <span class="app-tag">${escapeHtml(item.source)}</span>
                ${dims ? `<span class="app-tag">${escapeHtml(dims)}</span>` : ""}
                <span class="muted">${escapeHtml((item.taken_at || "").slice(0, 10))}</span>
                <span class="app-caption">${escapeHtml(item.caption || "")}</span>
              </div>
              <div class="app-quality-actions">
                <button class="btn btn-sm btn-primary" type="button" data-quick-url="${escapeHtml(itemUrl)}" data-quick-quality="best">${escapeHtml(hdLabel)}</button>
                <button class="btn btn-sm" type="button" data-quick-url="${escapeHtml(itemUrl)}" data-quick-quality="720p">720p</button>
                <button class="btn btn-sm" type="button" data-quick-url="${escapeHtml(itemUrl)}" data-quick-quality="480p">480p</button>
                <button class="btn btn-sm" type="button" data-quick-url="${escapeHtml(itemUrl)}" data-quick-quality="360p">360p</button>
                <button class="btn btn-sm" type="button" data-quick-url="${escapeHtml(itemUrl)}" data-quick-quality="mp3">Convert to MP3</button>
              </div>
            </div>`;
          })
          .join("");
        return `<div class="app-preview-block">
          <div class="app-preview-head">
            <strong>${title}</strong>
            <span class="muted">${entry.total_videos} video(s)${counts ? ` · ${counts}` : ""}</span>
          </div>
          <div class="app-items-list">${itemsHtml || '<p class="muted">No matching videos.</p>'}</div>
        </div>`;
      })
      .join("");
  }

  function renderJob(job, token) {
    jobCard.classList.remove("hidden");
    const isRunning = job.status === "pending" || job.status === "running";
    cancelBtn.classList.toggle("hidden", !isRunning);

    const total = Math.max(1, job.found || 0);
    const done = (job.downloaded || 0) + (job.skipped || 0) + (job.failed || 0);
    const pct = job.status === "completed" ? 100 : Math.min(100, Math.round((done / total) * 100));

    const blockedHtml =
      job.status === "blocked"
        ? `<div class="app-alert app-alert-warn">
            <strong>Rate limit:</strong> ${escapeHtml(job.blocked_message || job.error || "Please wait a few minutes.")}
            Run <code>pip install ynk &amp;&amp; ynk serve --open</code> on your own machine to use your home IP and login session.
          </div>`
        : "";

    const errorHtml =
      job.error && job.status !== "blocked"
        ? `<div class="app-alert app-alert-error">${escapeHtml(job.error)}</div>`
        : "";

    const files = job.files || [];
    const bundleUrl = `${API_BASE}/api/public/jobs/${encodeURIComponent(job.id)}/bundle.zip?token=${encodeURIComponent(token)}`;
    const filesHtml = files.length
      ? `<div class="app-files">
          <div class="app-files-head">
            <strong>Ready files (${files.length})</strong>
            ${
              files.length > 1
                ? `<a class="btn btn-sm btn-primary" href="${bundleUrl}">Download All (.zip)</a>`
                : ""
            }
          </div>
          ${files
            .map((f) => {
              const fileUrl = `${API_BASE}/api/public/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(f.name)}?token=${encodeURIComponent(token)}`;
              const isAudio = f.name.toLowerCase().endsWith(".mp3");
              return `<div class="app-file-row">
                <span class="mono">${escapeHtml(f.name)}</span>
                <div class="app-file-actions">
                  <span class="muted">${formatBytes(f.size_bytes)}</span>
                  <a class="btn btn-sm" href="${fileUrl}">${isAudio ? "Download MP3" : "Download MP4"}</a>
                </div>
              </div>`;
            })
            .join("")}
        </div>`
      : "";

    const qualityBadge = job.quality
      ? `<span class="app-tag">${escapeHtml(job.quality === "best" ? "Original HD" : job.quality.toUpperCase())}</span>`
      : "";

    jobBody.innerHTML = `
      <div class="app-job-meta">
        <div>
          <span class="app-tag">${escapeHtml(job.status)}</span>
          ${qualityBadge}
        </div>
        <span class="muted">Found: ${job.found || 0} · Downloaded: ${job.downloaded || 0} · Failed: ${job.failed || 0} · ${formatBytes(job.total_bytes || 0)}</span>
      </div>
      <div class="app-progress-track"><div class="app-progress-fill" style="width:${pct}%"></div></div>
      ${job.current_file ? `<div class="muted mono">Downloading: ${escapeHtml(job.current_file)}</div>` : ""}
      ${blockedHtml}
      ${errorHtml}
      ${filesHtml}
    `;
  }

  function stopTracking() {
    if (activeStream) {
      activeStream.close();
      activeStream = null;
    }
    if (pollTimer) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function refreshJob(jobId, token) {
    try {
      const detail = await apiFetch(
        `/api/public/jobs/${encodeURIComponent(jobId)}?token=${encodeURIComponent(token)}`
      );
      renderJob(detail, token);
      if (!["pending", "running"].includes(detail.status)) {
        stopTracking();
      }
    } catch (err) {
      showError(err.message);
      stopTracking();
    }
  }

  function startTracking(jobId, token) {
    stopTracking();
    currentJob = { jobId, token };
    const sseUrl = `${API_BASE}/api/public/jobs/${encodeURIComponent(jobId)}/events?token=${encodeURIComponent(token)}`;
    try {
      activeStream = new EventSource(sseUrl);
      activeStream.addEventListener("snapshot", (ev) => {
        const snap = JSON.parse(ev.data);
        renderJob(snap, token);
        if (!["pending", "running"].includes(snap.status)) {
          stopTracking();
        }
      });
      for (const evtName of [
        "item_discovered",
        "item_progress",
        "item_downloaded",
        "item_failed",
        "blocked",
        "job_finished",
      ]) {
        activeStream.addEventListener(evtName, () => refreshJob(jobId, token));
      }
      activeStream.onerror = () => {
        if (activeStream) {
          activeStream.close();
          activeStream = null;
        }
      };
    } catch {
      pollTimer = null;
    }
    pollTimer = window.setInterval(() => refreshJob(jobId, token), 1500);
    refreshJob(jobId, token);
  }

  previewBtn?.addEventListener("click", async () => {
    const inputs = inputsBox.value.trim();
    if (!inputs) {
      showError("Paste a public Instagram, Meta Threads, YouTube, or Twitter/X URL or username.");
      return;
    }
    showError("");
    previewBtn.disabled = true;
    previewBtn.textContent = "Previewing...";
    try {
      const data = await apiFetch("/api/public/preview", {
        method: "POST",
        body: JSON.stringify({ inputs, options: collectOptions() }),
      });
      renderPreview(data);
    } catch (err) {
      showError(err.message);
    } finally {
      previewBtn.disabled = false;
      previewBtn.textContent = "Preview";
    }
  });

  async function startHostedDownload(inputs, qualityOverride = null, triggerBtn = null) {
    showError("");
    const activeBtn = triggerBtn || downloadBtn;
    const origText = activeBtn ? activeBtn.textContent : "";
    if (activeBtn) {
      activeBtn.disabled = true;
      activeBtn.textContent = qualityOverride === "mp3" ? "Converting..." : "Starting...";
    }
    try {
      const created = await apiFetch("/api/public/jobs", {
        method: "POST",
        body: JSON.stringify({ inputs, options: collectOptions(qualityOverride) }),
      });
      startTracking(created.job_id, created.token);
      jobCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showError(err.message);
    } finally {
      if (activeBtn) {
        activeBtn.disabled = false;
        activeBtn.textContent = origText;
      }
    }
  }

  downloadBtn?.addEventListener("click", async () => {
    const inputs = inputsBox.value.trim();
    if (!inputs) {
      showError("Paste a public Instagram, Meta Threads, YouTube, or Twitter/X URL or username.");
      return;
    }
    await startHostedDownload(inputs, null, downloadBtn);
  });

  previewBody?.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-quick-url]");
    if (!btn) return;
    const url = btn.getAttribute("data-quick-url");
    const quality = btn.getAttribute("data-quick-quality") || "best";
    if (!url) return;
    await startHostedDownload(url, quality, btn);
  });

  cancelBtn?.addEventListener("click", async () => {
    if (!currentJob) return;
    try {
      await apiFetch(
        `/api/public/jobs/${encodeURIComponent(currentJob.jobId)}/cancel?token=${encodeURIComponent(currentJob.token)}`,
        { method: "POST" }
      );
      await refreshJob(currentJob.jobId, currentJob.token);
    } catch (err) {
      showError(err.message);
    }
  });

  checkHealth();
})();
