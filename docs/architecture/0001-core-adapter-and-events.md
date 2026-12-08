# ADR 0001: Shared Core, Instaloader Adapter, and Event Bus

- **Status:** Accepted
- **Author:** github.com/1cbyc

## Context

`ynk` provides both a CLI (`Typer` + `Rich`) and a local web UI (`FastAPI` + SSE + static HTML/JS/CSS) that perform the exact same Instagram video download operations. Instagram's unofficial API changes periodically, and tests must never touch the network.

## Decision

1. **Thin interfaces over `core/`:** All target resolution, deduplication, filtering, incremental archive checks, `.part` atomic writes, retries, and rate limiting live in `core/`. Both `cli.py` and `web/` are thin shells over `DownloadEngine`, `Archive`, and `resolve_many`.
2. **Adapter isolation (`core/adapter.py`):** `adapter.py` is the only module in the repository that imports `instaloader`. It exposes a `Protocol` (`InstagramAdapter`) and translates `instaloader` exceptions into domain exceptions (`RateLimitError`, `LoginRequiredError`, `PrivateProfileError`, `NotFoundError`, `TwoFactorRequiredError`, `AuthenticationError`). Tests inject a `FakeAdapter` implementing the same protocol.
3. **Event bus (`core/events.py`):** `DownloadEngine` emits structured progress events (`job_started`, `item_discovered`, `item_progress`, `item_completed`, `item_skipped`, `item_failed`, `blocked`, `job_finished`). The CLI subscribes to render Rich progress bars; the web server subscribes to stream Server-Sent Events to connected browsers.
4. **Local-only security defaults:** The web server binds to `127.0.0.1` by default, guards state-changing `/api/*` endpoints with `Origin` validation and a per-process random CSRF token injected into `<meta name="ynk-token">`, and restricts `/api/open-folder` to paths inside the configured output directory.

## Consequences

- Zero duplicated download logic between CLI and web UI.
- Full test suite runs offline in seconds with deterministic mocks.
- Swapping or upgrading `instaloader` is isolated to `core/adapter.py`.
