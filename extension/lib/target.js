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

  const THREADS_RESERVED_SEGMENTS = new Set([
    "",
    "login",
    "search",
    "activity",
    "settings",
    "explore",
    "about",
    "privacy",
    "terms",
    "api",
    "graphql",
    "following",
    "for_you",
    "liked",
    "saved",
    "intent",
    "t",
    "post",
  ]);
  const THREADS_POST_PREFIXES = new Set(["t", "post"]);
  const THREADS_PROFILE_TABS = new Set(["media", "replies", "reposts"]);

  function isValidThreadsUsername(name) {
    if (!name || !USERNAME_RE.test(name)) return false;
    if (name.startsWith(".") || name.endsWith(".") || name.includes("..")) return false;
    return !THREADS_RESERVED_SEGMENTS.has(name.toLowerCase());
  }

  function parseThreadsUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return null;
    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch {
      return null;
    }

    const host = parsed.hostname.toLowerCase().replace(/^(www\.|m\.)/, "");
    if (host !== "threads.net" && host !== "threads.com") {
      return null;
    }

    const segments = parsed.pathname.split("/").filter(Boolean);
    if (!segments.length) return null;

    const first = segments[0].toLowerCase();
    if (THREADS_POST_PREFIXES.has(first)) {
      const code = segments[1];
      if (!code || !SHORTCODE_RE.test(code)) return null;
      return {
        platform: "threads",
        kind: "post",
        value: code,
        input: `https://www.threads.com/t/${code}`,
        label: `Thread ${code}`,
        buttonLabel: "Download thread",
      };
    }

    if (segments.length >= 3 && THREADS_POST_PREFIXES.has(segments[1].toLowerCase())) {
      const owner = segments[0].replace(/^@/, "");
      const code = segments[2];
      if (isValidThreadsUsername(owner) && SHORTCODE_RE.test(code)) {
        const cleanOwner = owner.toLowerCase();
        return {
          platform: "threads",
          kind: "post",
          value: code,
          input: `https://www.threads.com/@${cleanOwner}/post/${code}`,
          label: `Thread ${code}`,
          buttonLabel: "Download thread",
        };
      }
    }

    const candidate = segments[0].replace(/^@/, "");
    if (isValidThreadsUsername(candidate)) {
      const username = candidate.toLowerCase();
      const sub = (segments[1] || "").toLowerCase();
      if (!sub || THREADS_PROFILE_TABS.has(sub)) {
        return {
          platform: "threads",
          kind: "profile",
          value: username,
          input: `https://www.threads.com/@${username}`,
          label: `Threads @${username}`,
          buttonLabel: `Download @${username}`,
          sourceHint: null,
        };
      }
    }

    return null;
  }

  const YOUTUBE_VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
  const YOUTUBE_PLAYLIST_ID_RE = /^[A-Za-z0-9_-]{10,64}$/;
  const YOUTUBE_CHANNEL_ID_RE = /^UC[A-Za-z0-9_-]{20,32}$/;
  const YOUTUBE_HANDLE_RE = /^[A-Za-z0-9._-]{2,64}$/;
  const YOUTUBE_VIDEO_PREFIXES = new Set(["shorts", "embed", "live", "v"]);
  const YOUTUBE_CHANNEL_TABS = new Set(["videos", "shorts", "streams", "featured", "playlists", "releases"]);

  function parseYouTubeUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return null;
    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch {
      return null;
    }

    const host = parsed.hostname.toLowerCase().replace(/^(www\.|m\.|music\.)/, "");
    if (host !== "youtube.com" && host !== "youtu.be") {
      return null;
    }

    const segments = parsed.pathname.split("/").filter(Boolean);

    if (host === "youtu.be") {
      const id = segments[0];
      if (!id || !YOUTUBE_VIDEO_ID_RE.test(id)) return null;
      return {
        platform: "youtube",
        kind: "post",
        value: id,
        input: `https://www.youtube.com/watch?v=${id}`,
        label: `YouTube ${id}`,
        buttonLabel: "Download video",
      };
    }

    if (!segments.length) return null;
    const first = segments[0].toLowerCase();

    if (first === "watch") {
      const id = parsed.searchParams.get("v");
      if (!id || !YOUTUBE_VIDEO_ID_RE.test(id)) return null;
      return {
        platform: "youtube",
        kind: "post",
        value: id,
        input: `https://www.youtube.com/watch?v=${id}`,
        label: `YouTube ${id}`,
        buttonLabel: "Download video",
      };
    }

    if (first === "playlist") {
      const listId = parsed.searchParams.get("list");
      if (!listId || !YOUTUBE_PLAYLIST_ID_RE.test(listId)) return null;
      return {
        platform: "youtube",
        kind: "profile",
        value: `playlist:${listId}`,
        input: `https://www.youtube.com/playlist?list=${listId}`,
        label: `Playlist ${listId}`,
        buttonLabel: "Download playlist",
      };
    }

    if (YOUTUBE_VIDEO_PREFIXES.has(first)) {
      const id = segments[1];
      if (!id || !YOUTUBE_VIDEO_ID_RE.test(id)) return null;
      const isShort = first === "shorts";
      return {
        platform: "youtube",
        kind: "post",
        value: id,
        input: isShort
          ? `https://www.youtube.com/shorts/${id}`
          : `https://www.youtube.com/watch?v=${id}`,
        label: isShort ? `Short ${id}` : `YouTube ${id}`,
        buttonLabel: isShort ? "Download Short" : "Download video",
      };
    }

    if (first === "channel" && segments[1] && YOUTUBE_CHANNEL_ID_RE.test(segments[1])) {
      return {
        platform: "youtube",
        kind: "profile",
        value: `channel/${segments[1]}`,
        input: `https://www.youtube.com/channel/${segments[1]}`,
        label: `Channel ${segments[1]}`,
        buttonLabel: "Download channel",
      };
    }

    if (segments[0].startsWith("@")) {
      const handle = segments[0].slice(1);
      const sub = (segments[1] || "").toLowerCase();
      if (YOUTUBE_HANDLE_RE.test(handle) && (!sub || YOUTUBE_CHANNEL_TABS.has(sub))) {
        const clean = handle.toLowerCase();
        return {
          platform: "youtube",
          kind: "profile",
          value: clean,
          input: `https://www.youtube.com/@${clean}`,
          label: `YouTube @${clean}`,
          buttonLabel: `Download @${clean}`,
        };
      }
    }

    return null;
  }

  const TWITTER_TWEET_ID_RE = /^\d{1,20}$/;
  const TWITTER_HANDLE_RE = /^[A-Za-z0-9_]{1,50}$/;
  const TWITTER_RESERVED_SEGMENTS = new Set([
    "", "login", "logout", "signup", "search", "explore", "notifications",
    "messages", "settings", "home", "about", "privacy", "tos", "i",
    "intent", "help", "who_to_follow", "lists", "moments", "communities",
    "hashtag", "share", "compose", "account", "premium", "jobs", "bookmarks",
  ]);

  function isValidTwitterHandle(name) {
    if (!name || !TWITTER_HANDLE_RE.test(name)) return false;
    return !TWITTER_RESERVED_SEGMENTS.has(name.toLowerCase());
  }

  function parseTwitterUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== "string") return null;
    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch {
      return null;
    }

    const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
    if (host !== "twitter.com" && host !== "x.com" && host !== "mobile.twitter.com") {
      return null;
    }

    const segments = parsed.pathname.split("/").filter(Boolean);
    if (!segments.length) return null;

    const first = segments[0].toLowerCase();
    if (
      first === "i" &&
      segments.length >= 3 &&
      (segments[segments.length - 2].toLowerCase() === "status" ||
        segments[segments.length - 2].toLowerCase() === "statuses")
    ) {
      const tweetId = segments[segments.length - 1];
      if (!TWITTER_TWEET_ID_RE.test(tweetId)) return null;
      return {
        platform: "twitter",
        kind: "post",
        value: tweetId,
        input: `https://x.com/i/web/status/${tweetId}`,
        label: `Tweet ${tweetId}`,
        buttonLabel: "Download tweet video",
      };
    }

    if (
      segments.length >= 2 &&
      (segments[1].toLowerCase() === "status" || segments[1].toLowerCase() === "statuses")
    ) {
      if (segments.length < 3) return null;
      const handle = segments[0].replace(/^@/, "");
      const tweetId = segments[2];
      if (!isValidTwitterHandle(handle) || !TWITTER_TWEET_ID_RE.test(tweetId)) return null;
      const cleanHandle = handle.toLowerCase();
      return {
        platform: "twitter",
        kind: "post",
        value: tweetId,
        input: `https://x.com/${cleanHandle}/status/${tweetId}`,
        label: `Tweet ${tweetId}`,
        buttonLabel: "Download tweet video",
      };
    }

    if (TWITTER_RESERVED_SEGMENTS.has(first)) return null;

    const handle = segments[0].replace(/^@/, "");
    if (!isValidTwitterHandle(handle)) return null;
    const cleanHandle = handle.toLowerCase();
    return {
      platform: "twitter",
      kind: "profile",
      value: cleanHandle,
      input: `twitter:${cleanHandle}`,
      label: `@${cleanHandle} on Twitter`,
      buttonLabel: `Download @${cleanHandle}`,
      sourceHint: null,
    };
  }

  function parseSupportedUrl(rawUrl) {
    return parseInstagramUrl(rawUrl) || parseThreadsUrl(rawUrl) || parseYouTubeUrl(rawUrl) || parseTwitterUrl(rawUrl);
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
    parseThreadsUrl,
    parseYouTubeUrl,
    parseTwitterUrl,
    parseSupportedUrl,
    formatBytes,
  };

  globalScope.YnkTarget = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof self !== "undefined" ? self : globalThis);
