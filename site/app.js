// ynk.nsisong.com | Built by github.com/1cbyc

const THEME_KEY = "ynk-site-theme";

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

const savedTheme = window.localStorage.getItem(THEME_KEY);
if (savedTheme === "dark" || savedTheme === "light") {
  document.documentElement.setAttribute("data-theme", savedTheme);
}

document.getElementById("btn-theme")?.addEventListener("click", () => {
  const explicit = document.documentElement.getAttribute("data-theme");
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const next = (explicit ? explicit === "dark" : prefersDark) ? "light" : "dark";
  window.localStorage.setItem(THEME_KEY, next);
  applyTheme(next);
});

const menuBtn = document.getElementById("btn-mobile-menu");
const mobileDrawer = document.getElementById("mobile-drawer");
menuBtn?.addEventListener("click", () => {
  const open = mobileDrawer?.classList.toggle("is-open");
  menuBtn.setAttribute("aria-expanded", String(Boolean(open)));
});

for (const group of document.querySelectorAll("[data-tab-group]")) {
  const tabs = group.querySelectorAll("[data-tab-target]");
  for (const tab of tabs) {
    tab.addEventListener("click", () => {
      const targetId = tab.dataset.tabTarget;
      for (const btn of tabs) {
        const active = btn.dataset.tabTarget === targetId;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", String(active));
        const panel = document.getElementById(btn.dataset.tabTarget);
        panel?.classList.toggle("hidden", !active);
      }
    });
  }
}

for (const btn of document.querySelectorAll(".copy-btn[data-copy-target]")) {
  btn.addEventListener("click", async () => {
    const target = document.getElementById(btn.dataset.copyTarget);
    if (!target) return;
    const text = target.textContent.trim();
    try {
      await navigator.clipboard.writeText(text);
      const prev = btn.textContent;
      btn.textContent = "Copied";
      window.setTimeout(() => {
        btn.textContent = prev;
      }, 1500);
    } catch {
      btn.textContent = "Failed";
      window.setTimeout(() => {
        btn.textContent = "Copy";
      }, 1500);
    }
  });
}

const BROWSER_EXTENSION_INFO = {
  chrome: {
    title: "Chrome & Chromium (MV3)",
    meta: "Chrome, Arc, Vivaldi · Dual Local/Cloud mode · Zero telemetry",
    parts: [
      "Open ",
      { code: "chrome://extensions" },
      ", enable Developer mode, and load ",
      { code: "extension/" },
      " — or build ",
      { code: "dist/chrome-web-store/ynk-chrome-extension-v0.1.4.zip" },
      ".",
    ],
  },
  firefox: {
    title: "Firefox & Gecko Browsers (MV3)",
    meta: "Firefox Desktop 140+, Android 142+, Zen, LibreWolf, Floorp & Waterfox",
    parts: [
      "Run ",
      { code: "python3 scripts/build_extensions.py" },
      ", open ",
      { code: "about:debugging#/runtime/this-firefox" },
      ", and load ",
      { code: "dist/firefox-amo/ynk-firefox-extension-v0.1.4.xpi" },
      ".",
    ],
  },
  brave: {
    title: "Brave Browser (MV3)",
    meta: "Same Chromium MV3 package · Local unlimited + Cloud fallback",
    parts: [
      "Open ",
      { code: "brave://extensions" },
      ", enable Developer mode, and load ",
      { code: "extension/" },
      " — or install via the Chrome Web Store package.",
    ],
  },
  opera: {
    title: "Opera & Opera GX (MV3)",
    meta: "Opera & Opera GX · Local unlimited + Cloud fallback",
    parts: [
      "Open ",
      { code: "opera://extensions" },
      ", enable Developer mode, and load ",
      { code: "extension/" },
      " — or build ",
      { code: "dist/opera-addons/ynk-opera-extension-v0.1.4.zip" },
      ".",
    ],
  },
  edge: {
    title: "Microsoft Edge (MV3)",
    meta: "Microsoft Edge Add-ons package · Local unlimited + Cloud fallback",
    parts: [
      "Open ",
      { code: "edge://extensions" },
      ", enable Developer mode, and load ",
      { code: "extension/" },
      " — or build ",
      { code: "dist/edge-addons/ynk-edge-extension-v0.1.4.zip" },
      ".",
    ],
  },
};

function detectBrowserKey() {
  const ua = navigator.userAgent || "";
  if (/Firefox|Waterfox|LibreWolf|Floorp|Zen/i.test(ua)) return "firefox";
  if (/Edg\//i.test(ua)) return "edge";
  if (/OPR\//i.test(ua)) return "opera";
  if (navigator.brave) return "brave";
  return "chrome";
}

function initBrowserShowcase() {
  const tiles = document.querySelectorAll("[data-browser-tile]");
  const titleEl = document.getElementById("ext-detail-title");
  const metaEl = document.getElementById("ext-detail-meta");
  const stepsEl = document.getElementById("ext-detail-steps");
  if (!tiles.length || !titleEl || !metaEl || !stepsEl) return;

  function selectBrowser(key) {
    const info = BROWSER_EXTENSION_INFO[key] || BROWSER_EXTENSION_INFO.chrome;
    for (const tile of tiles) {
      const active = tile.dataset.browserTile === key;
      tile.classList.toggle("is-selected", active);
      tile.setAttribute("aria-pressed", String(active));
    }
    titleEl.textContent = info.title;
    metaEl.textContent = info.meta;
    stepsEl.replaceChildren();
    for (const part of info.parts) {
      if (typeof part === "string") {
        stepsEl.appendChild(document.createTextNode(part));
      } else {
        const code = document.createElement("code");
        code.textContent = part.code;
        stepsEl.appendChild(code);
      }
    }
  }

  for (const tile of tiles) {
    tile.addEventListener("click", () => selectBrowser(tile.dataset.browserTile));
  }

  selectBrowser(detectBrowserKey());
}

initBrowserShowcase();
