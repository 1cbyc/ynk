# ynk

Local Instagram, Meta Threads, YouTube & Twitter/X video downloader with a CLI, local web UI, and browser extensions.

Built by [github.com/1cbyc](https://github.com/1cbyc). Docs at [ynk.nsisong.com](https://ynk.nsisong.com).

Available on [PyPI (`ynk`)](https://pypi.org/project/ynk/), [PyPI (`ynk-cli`)](https://pypi.org/project/ynk-cli/), and [npm (`ynk-cli`)](https://www.npmjs.com/package/ynk-cli).

## What ynk does

Give `ynk` an Instagram or Meta Threads username, profile URL, or single post/reel URL and it downloads **only the videos**:

| Source | Included by default | Needs login |
|---|---|---|
| Regular Instagram feed video posts | yes | no\* |
| Videos inside carousel (multi-slide) posts | yes | no\* |
| Instagram Reels tab | yes | no\* |
| IGTV / older long videos | yes (when exposed) | no\* |
| Single Instagram post / reel URL | yes | no\* |
| Meta Threads video posts & carousels (`threads.com` / `threads.net`) | yes | no\* |
| Meta Threads public profiles | yes | no\* |
| YouTube videos, Shorts & livestreams (`youtube.com` / `youtu.be`) | yes | no\* |
| YouTube channels (`/@handle`, `/channel/UC...`) & playlists | yes | no\* |
| Twitter/X tweet videos (`x.com` / `twitter.com`) & public timelines | yes | no\* |
| Stories | `--stories` | **yes** |
| Highlights | `--highlights` | **yes** |
| Tagged posts | `--tagged` | no\* |

\* Instagram frequently rate-limits anonymous requests after a few pages. Logging in with `ynk login <username>` is recommended when you hit rate limits or login-required prompts.

Photos are never downloaded. Video thumbnails are skipped unless `--thumbnails` is set.

## Install

Requires **Python 3.10+**.

### PyPI (`ynk` or `ynk-cli`)

```bash
pip install ynk
# or isolated CLI installs:
pipx install ynk
uv tool install ynk
# alias package:
pip install ynk-cli
```

### npm (`ynk-cli`)

```bash
npx ynk-cli get natgeo --dry-run
# or install globally:
npm install -g ynk-cli
```

### From source

```bash
git clone https://github.com/1cbyc/ynk.git
cd ynk
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

For development (pytest, ruff, mypy):

```bash
pip install -e ".[dev]"
```

## One-minute quick start

### CLI

```bash
# Preview what would be downloaded without writing files
ynk get natgeo --dry-run

# Download feed videos and reels from a profile
ynk get natgeo

# Download a single reel or post
ynk get https://www.instagram.com/reel/SHORTCODE/

# Download a Meta Threads video post or profile (threads.com or threads.net)
ynk get https://www.threads.com/@username/post/CODE
ynk get https://www.threads.net/@username --limit 10

# Download YouTube videos, Shorts, playlists, or channels (MP4 or MP3)
ynk get https://www.youtube.com/watch?v=VIDEO_ID -q 720p
ynk get https://youtu.be/VIDEO_ID -q mp3
ynk get https://www.youtube.com/@mkbhd --limit 5

# Download Twitter/X tweet videos or public timelines
ynk get https://x.com/username/status/1234567890123456789
ynk get twitter:username --limit 5

# Import your local browser Instagram, Threads, YouTube, or Twitter/X session (0600 permissions)
ynk login --from-browser auto
ynk login --platform threads --from-browser auto
ynk login --platform youtube --from-browser auto
ynk login --platform twitter --from-browser auto

# Or log in interactively with password + 2FA
ynk login your_username

# Re-sync all previously downloaded profiles (incremental: skips already downloaded videos)
ynk sync
```

### Local Web UI

```bash
ynk serve --open
```

Opens `http://127.0.0.1:8765` in your browser. By default the server binds to `127.0.0.1` only. Passing `--host 0.0.0.0` prints a warning because it exposes the server to your local network.

## CLI reference

### `ynk get <inputs...>`

Accepts usernames (`natgeo`, `@natgeo`), profile URLs, `/natgeo/reels/`, and post/reel/TV URLs.

| Flag | Description |
|---|---|
| `--posts / --no-posts` | Include feed video posts (default: on) |
| `--reels / --no-reels` | Include Reels tab (default: on) |
| `--stories` | Include Stories (requires login) |
| `--highlights` | Include Highlights (requires login) |
| `--tagged` | Include Tagged posts |
| `--since YYYY-MM-DD` | Only videos on or after this date |
| `--until YYYY-MM-DD` | Only videos on or before this date |
| `--limit N` | Maximum number of videos to download |
| `--min-duration SEC` | Minimum video duration in seconds (when metadata has it) |
| `--max-duration SEC` | Maximum video duration in seconds (when metadata has it) |
| `--newest-first / --oldest-first` | Download order (default: newest first) |
| `--quality / -q` | Output quality or format: `best` (original HD), `720p`, `480p`, `360p`, or `mp3` |
| `--out DIR` | Output directory (default: `~/ynk-downloads`) |
| `--template STR` | Filename template (`{username}`, `{shortcode}`, `{date}`, `{source}`, `{slide}`, `{caption_short}`) |
| `--metadata` | Write a `.json` sidecar next to each video |
| `--thumbnails` | Download video thumbnails |
| `--dry-run` | List matching videos without downloading |

Exit codes: `0` = ok, `1` = partial failure, `2` = bad input, `3` = blocked or login required.

### Other commands

- `ynk login --from-browser <auto|firefox|zen|librewolf|floorp|waterfox|chrome|edge|brave|arc|opera|opera_gx|safari>`: Recommended. Imports your already-logged-in local browser Instagram session (never touches any remote server; saves only the session file with `0600` permissions). Also supports `--cookies PATH` for local `cookies.txt` or Firefox/Gecko `cookies.sqlite` files.
- `ynk login <username>`: Interactive password login with 2FA support. Never stores your password; saves only the session file with `0600` permissions.
- `ynk logout`: Remove the saved session file.
- `ynk whoami`: Show the currently logged-in username.
- `ynk sync`: Re-run all previously downloaded profiles to fetch only new videos.
- `ynk history [--limit 20]`: Show past jobs.
- `ynk serve [--port 8765] [--host 127.0.0.1] [--open]`: Start the local web UI.
- `ynk config show` / `ynk config set KEY VALUE`: Inspect or update saved settings.

## Troubleshooting

- **Rate limits (`429` / "please wait"):** Instagram throttles anonymous and rapid requests. `ynk` automatically pauses the job and reports a `blocked` state. Wait a few minutes or log in via `ynk login <username>` (or the Settings panel in the web UI), and consider increasing `request_delay_min` / `request_delay_max`.
- **"Login required":** Some profiles, Reels tabs, Stories, and Highlights require an authenticated session. Run `ynk login <username>`.
- **Private profiles:** `ynk` only downloads public profiles or private profiles that your logged-in account already follows.
- **Instagram changed its API / Instaloader errors:** Update Instaloader to the latest release:
  ```bash
  pip install -U instaloader
  ```
- **Logs:** Rotating logs are stored in your platform's config directory (e.g., `~/.config/ynk/logs/ynk.log` or `~/Library/Application Support/ynk/logs/ynk.log`) and never contain passwords or session cookies.

## Responsible use notice

Downloaded content belongs to its creators. Use `ynk` for personal archiving only and do not re-upload or redistribute others' content. Automated downloading may violate Instagram's Terms of Use.
