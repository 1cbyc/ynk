# ynk Browser Extension (Chrome & Firefox, Manifest V3)

Built by [github.com/1cbyc](https://github.com/1cbyc). Docs at [ynk.nsisong.com](https://ynk.nsisong.com).

## Features
- **Dual mode (Auto / Local / Cloud):**
  - Automatically connects to your local `ynk serve` (`http://127.0.0.1:8765`) when running so downloads use your home IP, local SQLite deduplication, `~/ynk-downloads`, and saved Instagram session for unlimited batch downloads.
  - Falls back to Cloud mode when your local server is not running and saves 1 public video per request (MP4 or MP3) directly via browser Downloads.
- **Toolbar popup:** Auto-detects the active Instagram reel, post, or profile tab, supports Preview, Download, quality/MP3 selection, live job progress, Pause/Resume/Cancel, and Settings.
- **Floating inline button on Instagram:** Shadow-DOM isolated download pill on reels, posts, and profile pages (toggleable in Settings).
- **Right-click context menu:** Right-click any Instagram link or page and choose **Download video with ynk**.
- **Minimal permissions:** `activeTab`, `storage`, `downloads`, `contextMenus`, and `notifications` (no cookie access, no `<all_urls>`, zero telemetry).

## Load Unpacked in Chrome
1. Open `chrome://extensions` in Chrome.
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** and select this `extension/` folder.
4. Pin **ynk** to your Chrome toolbar.
5. Optional (for unlimited Local mode): run `ynk serve` on your machine (`http://127.0.0.1:8765`).

## Load Temporary Add-on in Firefox
1. Build the Firefox package:
   ```bash
   python3 scripts/build_extensions.py
   ```
2. Open `about:debugging#/runtime/this-firefox` in Firefox.
3. Click **Load Temporary Add-on...** and select `dist/firefox-amo/ynk-firefox-extension-v0.1.2.xpi` (or `dist/firefox-amo/unpacked/manifest.json`).
4. Optional (for the floating button on `instagram.com`): open the Extensions menu in Firefox and allow **ynk** on `instagram.com`.
5. Optional (for unlimited Local mode): run `ynk serve` on your machine (`http://127.0.0.1:8765`).

## Build Store Packages (Chrome ZIP & Firefox XPI)
```bash
python3 scripts/build_extensions.py
```
Outputs:
- `dist/chrome-web-store/ynk-chrome-extension-v<version>.zip`
- `dist/firefox-amo/ynk-firefox-extension-v<version>.xpi`
- `dist/firefox-amo/unpacked/`
