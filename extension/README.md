# ynk Chrome Extension (Manifest V3)

Built by [github.com/1cbyc](https://github.com/1cbyc). Docs at [ynk.nsisong.com](https://ynk.nsisong.com).

## Features
- **Dual mode (Auto / Local / Cloud):**
  - Automatically connects to your local `ynk serve` (`http://127.0.0.1:8765`) when running so downloads use your home IP, local SQLite deduplication, `~/ynk-downloads`, and saved Instagram session.
  - Falls back to Cloud mode when your local server is not running and saves MP4s (or ZIP bundles) directly via Chrome Downloads.
- **Toolbar popup:** Auto-detects the active Instagram reel, post, or profile tab, supports Preview, Download, live job progress, Pause/Resume/Cancel, and Settings.
- **Floating inline button on Instagram:** Shadow-DOM isolated download pill on reels, posts, and profile pages (toggleable in Settings).
- **Right-click context menu:** Right-click any Instagram link or page and choose **Download video with ynk**.
- **Minimal permissions:** `activeTab`, `storage`, `downloads`, `contextMenus`, and `notifications` (no cookie access, no `<all_urls>`).

## Load Unpacked in Chrome
1. Open `chrome://extensions` in Chrome.
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** and select this `extension/` folder.
4. Pin **ynk** to your Chrome toolbar.
5. Optional (for Local mode): run `ynk serve` on your machine (`http://127.0.0.1:8765`).
