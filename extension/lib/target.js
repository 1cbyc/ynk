// ynk Chrome extension target parser | Built by github.com/1cbyc

(function initTargetLib(globalScope) {
  const RESERVED_SEGMENTS = new Set([
    "",
    "p",
    "reel",
    "reels",
    "tv",
    "stories",
    "explore",
    "direct",
    "accounts",
    "about",
    "legal",
    "developer",
    "developers",
    "privacy",
    "terms",
    "api",
    "static",
    "graphql",
    "challenge",
    "session",
    "web",
    "directory",
    "nametag",
    "create",
    "emails",
    "settings",
  ]);

  const POST_PREFIXES = new Set(["p", "reel", "reels", "tv"]);
  const SHORTCODE_RE = /^[A-Za-z0-9_-]{5,64}$/;
  const USERNAME_RE = /^[A-Za-z0-9._]{1,30}$/;

  function isValidUsername(name) {
    if (!name || !USERNAME_RE.test(name)) return false;
    if (name.startsWith(".") || name.endsWith(".") || name.includes("..")) return false;
    return !RESERVED_SEGMENTS.has(name.toLowerCase());
  }

  function parseInstagramUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return null;
    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch {
      return null;
    }

    const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
    if (host !== "instagram.com" && host !== "instagr.am") {
      return null;
    }

    const segments = parsed.pathname.split("/").filter(Boolean);
    if (!segments.length) return null;

    const first = segments[0].toLowerCase();
    if (POST_PREFIXES.has(first)) {
      const code = segments[1];
      if (!code || !SHORTCODE_RE.test(code)) return null;
      const kind = first === "p" ? "post" : "reel";
      return {
        kind,
        value: code,
        input: `https://www.instagram.com/${first}/${code}/`,
        label: kind === "reel" ? `Reel ${code}` : `Post ${code}`,
        buttonLabel: kind === "reel" ? "Download reel" : "Download post",
      };
    }

    if (segments.length >= 3 && POST_PREFIXES.has(segments[1].toLowerCase())) {
      const code = segments[2];
      if (SHORTCODE_RE.test(code)) {
        const prefix = segments[1].toLowerCase();
        const kind = prefix === "p" ? "post" : "reel";
        return {
          kind,
          value: code,
          input: `https://www.instagram.com/${prefix}/${code}/`,
          label: kind === "reel" ? `Reel ${code}` : `Post ${code}`,
          buttonLabel: kind === "reel" ? "Download reel" : "Download post",
        };
      }
    }

    if (isValidUsername(segments[0])) {
      const username = segments[0].toLowerCase();
      const sub = (segments[1] || "").toLowerCase();
      if (!sub || sub === "reels" || sub === "tagged" || sub === "feed") {
        return {
          kind: "profile",
          value: username,
          input: username,
          label: `@${username}`,
          buttonLabel: `Download @${username}`,
          sourceHint: sub === "reels" ? "reels" : sub === "tagged" ? "tagged" : null,
        };
      }
    }

    return null;
  }

  function formatBytes(bytes) {
    const num = Number(bytes || 0);
    if (num <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    let val = num;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return idx === 0 ? `${Math.round(val)} B` : `${val.toFixed(1)} ${units[idx]}`;
  }

  const api = {
    isValidUsername,
    parseInstagramUrl,
    formatBytes,
  };

  globalScope.YnkTarget = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof self !== "undefined" ? self : globalThis);
