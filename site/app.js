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

for (const tab of document.querySelectorAll(".mode-tab[data-mode]")) {
  tab.addEventListener("click", () => {
    const mode = tab.dataset.mode;
    for (const btn of document.querySelectorAll(".mode-tab[data-mode]")) {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    }
    document.getElementById("mode-cli")?.classList.toggle("hidden", mode !== "cli");
    document.getElementById("mode-web")?.classList.toggle("hidden", mode !== "web");
  });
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
