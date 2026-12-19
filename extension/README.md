# ynk Browser Extensions (Manifest V3)

Built by [github.com/1cbyc](https://github.com/1cbyc). Docs at [ynk.nsisong.com](https://ynk.nsisong.com).

## Supported Browsers
- **Gecko (`.xpi`):** Firefox Desktop (140+), Firefox for Android (142+), Zen Browser, LibreWolf, Floorp, and Waterfox.
- **Chromium (`.zip`):** Microsoft Edge, Opera, Opera GX, Google Chrome, Brave, Arc, Vivaldi, and Chromium.

## Features
- **Dual mode (Auto / Local / Cloud):**
  - Connects automatically to your local `ynk serve` (`http://127.0.0.1:8765`) when running for unlimited local downloads using your home IP, SQLite deduplication, and saved browser session.
  - Falls back to Cloud mode (1 public video per request, MP4 or MP3) when your local server is not running.
- **Toolbar popup:** Auto-detects the active Instagram, Meta Threads, YouTube, or Twitter/X video, Short, reel, tweet, playlist, or profile tab, with Preview, Download, quality/MP3 selector, live job progress, Pause/Resume/Cancel, and Settings.
- **Floating inline button on Instagram, Threads, YouTube & X:** Shadow-DOM isolated download pill on Instagram reels/posts/profiles, `threads.com`/`threads.net` posts/profiles, `youtube.com`/`youtu.be` videos/Shorts/playlists/channels, and `x.com`/`twitter.com` tweets and profiles (toggleable in Settings).
- **Right-click context menu:** Right-click any Instagram, Threads, YouTube, or Twitter/X link or page and choose **Download video with ynk** (gracefully omitted on Firefox for Android where context menus are unavailable).
- **Minimal permissions:** `activeTab`, `storage`, `downloads`, `contextMenus`, and `notifications` (no cookie access, no `<all_urls>`, zero telemetry).

## Load Locally
- **Firefox / Zen / LibreWolf / Floorp / Waterfox:**
  1. Run `python3 scripts/build_extensions.py`
  2. Open `about:debugging#/runtime/this-firefox`
  3. Click **Load Temporary Add-on...** and select `dist/firefox-amo/ynk-firefox-extension-v0.1.5.xpi` (or `dist/firefox-amo/unpacked/manifest.json`)
- **Microsoft Edge:** Open `edge://extensions` -> enable **Developer mode** -> **Load unpacked** -> select `extension/`.
- **Opera / Opera GX:** Open `opera://extensions` -> enable **Developer mode** -> **Load unpacked** -> select `extension/`.
- **Chrome / Brave / Arc / Vivaldi:** Open `chrome://extensions` -> enable **Developer mode** -> **Load unpacked** -> select `extension/`.

## Build All Store Packages
```bash
python3 scripts/build_extensions.py
```
Outputs:
- `dist/firefox-amo/ynk-firefox-extension-v<version>.xpi` (Firefox Desktop & Android, Zen, LibreWolf, Floorp, Waterfox)
- `dist/edge-addons/ynk-edge-extension-v<version>.zip` (Microsoft Edge Add-ons)
- `dist/opera-addons/ynk-opera-extension-v<version>.zip` (Opera & Opera GX Add-ons)
- `dist/chrome-web-store/ynk-chrome-extension-v<version>.zip` (Chrome Web Store)
