# ynk-cli

Node launcher for [`ynk`](https://pypi.org/project/ynk/), the local Instagram video downloader (CLI + local web UI).

Built by [github.com/1cbyc](https://github.com/1cbyc). Docs at [ynk.nsisong.com](https://ynk.nsisong.com).

## Requirements

- Node.js 18+
- Python 3.10+ (or `uv`)

## Install & Run

```bash
# Run directly with npx
npx ynk-cli get natgeo --dry-run
npx ynk-cli serve --open

# Or install globally
npm install -g ynk-cli
ynk get natgeo
ynk serve --open
```

On first run, `ynk-cli` automatically reuses an existing Python `ynk` installation, runs via `uvx` if available, or sets up an isolated Python virtual environment in your user cache directory with the matching `ynk` release.
