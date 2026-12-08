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
