// ynk Chrome extension Instagram overlay | Built by github.com/1cbyc

(function initYnkContent() {
  const SETTINGS_KEY = "ynkExtSettings";
  const HOST_ID = "ynk-ext-floating-host";

  let enabled = true;
  let dismissedUrl = "";
  let lastUrl = "";
  let currentTarget = null;
  let hostEl = null;
  let pillBtn = null;
  let labelEl = null;
  let busy = false;
  let resetTimer = null;

  function buildShadowUi() {
    if (hostEl) return;
    hostEl = document.createElement("div");
    hostEl.id = HOST_ID;
    hostEl.style.position = "fixed";
    hostEl.style.right = "18px";
    hostEl.style.bottom = "18px";
    hostEl.style.zIndex = "2147483640";
    hostEl.style.display = "none";

    const shadow = hostEl.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        :host {
          all: initial;
          font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
        }
        .wrap {
          display: inline-flex;
          align-items: center;
          gap: 2px;
          padding: 4px;
          border-radius: 999px;
          background: rgba(20, 20, 19, 0.92);
          color: #f3f3f1;
          border: 1px solid rgba(255, 255, 255, 0.14);
          box-shadow: 0 10px 28px rgba(0, 0, 0, 0.28);
          backdrop-filter: blur(10px);
          -webkit-backdrop-filter: blur(10px);
        }
        @media (prefers-color-scheme: light) {
          .wrap {
            background: rgba(255, 255, 255, 0.94);
            color: #141413;
            border-color: rgba(20, 20, 19, 0.12);
            box-shadow: 0 8px 24px rgba(20, 20, 19, 0.14);
          }
        }
        .dl-btn {
          display: inline-flex;
          align-items: center;
          gap: 7px;
          height: 32px;
          padding: 0 12px 0 8px;
          border: 0;
          border-radius: 999px;
          background: transparent;
          color: inherit;
          font-size: 12.5px;
          font-weight: 600;
          letter-spacing: -0.01em;
          cursor: pointer;
          transition: background-color 140ms ease, transform 140ms ease;
        }
        .dl-btn:hover:not(:disabled) {
          background: rgba(225, 48, 108, 0.14);
        }
        .dl-btn:active:not(:disabled) {
          transform: scale(0.96);
        }
        .dl-btn:disabled {
          opacity: 0.72;
          cursor: default;
        }
        .mark {
          width: 20px;
          height: 20px;
          border-radius: 6px;
          background: #141413;
          color: #e1306c;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          flex-shrink: 0;
        }
        .close-btn {
          width: 26px;
          height: 26px;
          border: 0;
          border-radius: 999px;
          background: transparent;
          color: inherit;
          opacity: 0.6;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          cursor: pointer;
          font-size: 14px;
          line-height: 1;
        }
        .close-btn:hover {
          opacity: 1;
          background: rgba(128, 128, 128, 0.16);
        }
        .is-ok .mark {
          color: #22c55e;
        }
        .is-err .mark {
          color: #ef4444;
        }
      </style>
      <div class="wrap" id="wrap">
        <button type="button" class="dl-btn" id="dl-btn">
          <span class="mark" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 4v11" />
              <path d="m7.5 10.5 4.5 4.5 4.5-4.5" />
              <path d="M5 19.5h14" />
            </svg>
          </span>
          <span id="dl-label">Download</span>
        </button>
        <button type="button" class="close-btn" id="close-btn" aria-label="Hide ynk button" title="Hide on this page">&times;</button>
      </div>
    `;

    pillBtn = shadow.getElementById("dl-btn");
    labelEl = shadow.getElementById("dl-label");
    const wrapEl = shadow.getElementById("wrap");
    const closeBtn = shadow.getElementById("close-btn");

    closeBtn.addEventListener("click", () => {
      dismissedUrl = window.location.href;
      hostEl.style.display = "none";
    });

    pillBtn.addEventListener("click", () => {
      if (busy || !currentTarget) return;
      busy = true;
      pillBtn.disabled = true;
      wrapEl.classList.remove("is-ok", "is-err");
      labelEl.textContent = "Queueing...";

      const options = {};
      if (currentTarget.sourceHint === "reels") {
        options.posts = false;
        options.reels = true;
      } else if (currentTarget.sourceHint === "tagged") {
        options.posts = false;
        options.reels = false;
        options.tagged = true;
      }

      chrome.runtime.sendMessage(
        { type: "startDownload", inputs: currentTarget.input, options },
        (response) => {
          busy = false;
          pillBtn.disabled = false;
          if (chrome.runtime.lastError || !response?.ok) {
            wrapEl.classList.add("is-err");
            labelEl.textContent = response?.error || "Failed to start";
          } else {
            wrapEl.classList.add("is-ok");
            const modeTag = response.job?.backend === "local" ? "Local" : "Cloud";
            labelEl.textContent = `Queued (${modeTag})`;
          }
          clearTimeout(resetTimer);
          resetTimer = setTimeout(() => {
            wrapEl.classList.remove("is-ok", "is-err");
            if (currentTarget) {
              labelEl.textContent = currentTarget.buttonLabel;
            }
          }, 2600);
        }
      );
    });

    (document.body || document.documentElement).appendChild(hostEl);
  }

  function syncForUrl() {
    const href = window.location.href;
    if (href === lastUrl && hostEl) {
      hostEl.style.display = enabled && currentTarget && dismissedUrl !== href ? "block" : "none";
      return;
    }
    lastUrl = href;
    currentTarget = window.YnkTarget ? window.YnkTarget.parseInstagramUrl(href) : null;

    if (!enabled || !currentTarget || dismissedUrl === href) {
      if (hostEl) hostEl.style.display = "none";
      return;
    }

    buildShadowUi();
    if (!busy && labelEl) {
      labelEl.textContent = currentTarget.buttonLabel;
    }
    hostEl.style.display = "block";
  }

  chrome.storage.local.get(SETTINGS_KEY, (stored) => {
    const settings = stored?.[SETTINGS_KEY] || {};
    enabled = settings.inlineButtons !== false;
    syncForUrl();
  });

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local" || !changes[SETTINGS_KEY]) return;
    const next = changes[SETTINGS_KEY].newValue || {};
    enabled = next.inlineButtons !== false;
    syncForUrl();
  });

  window.addEventListener("popstate", syncForUrl);
  setInterval(syncForUrl, 700);
})();
