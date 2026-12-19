"""Typer CLI for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import contextlib
import signal
import threading
import uuid
import webbrowser
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from ynk.config import (
    Settings,
    get_db_path,
    get_session_file,
    get_threads_session_file,
    get_twitter_session_file,
    get_youtube_session_file,
    load_settings,
    save_settings,
    setup_logging,
)
from ynk.core.adapter import (
    AdapterError,
    InstaloaderAdapter,
    LoginRequiredError,
    PrivateProfileError,
    RateLimitError,
    TwoFactorRequiredError,
)
from ynk.core.archive import Archive
from ynk.core.browser_session import (
    SUPPORTED_BROWSERS,
    BrowserSessionError,
    extract_instagram_cookies,
    extract_threads_cookies,
    extract_twitter_cookies,
    extract_youtube_cookies,
)
from ynk.core.downloader import DownloadEngine, RunSummary
from ynk.core.events import EventBus, EventType, ProgressEvent
from ynk.core.models import DownloadOptions, JobRecord, JobStatus, Platform, Target, VideoQuality
from ynk.core.ratelimit import RateLimiter
from ynk.core.resolver import ResolveError, resolve_many
from ynk.core.threads_adapter import ThreadsAdapter
from ynk.core.youtube_adapter import YouTubeAdapter
from ynk.core.twitter_adapter import TwitterAdapter

app = typer.Typer(
    name="ynk",
    help="Local Instagram, Meta Threads, YouTube & Twitter/X video downloader (CLI + local web UI).",
    no_args_is_help=True,
)
config_app = typer.Typer(help="View or update ynk settings.")
app.add_typer(config_app, name="config")

console = Console()


def _load_adapter(settings: Settings) -> InstaloaderAdapter:
    adapter = InstaloaderAdapter()
    if settings.active_session_user:
        session_file = get_session_file(settings.active_session_user)
        if session_file.exists():
            with contextlib.suppress(AdapterError):
                adapter.load_session(settings.active_session_user, session_file)
    return adapter


def _load_threads_adapter(settings: Settings) -> ThreadsAdapter:
    adapter = ThreadsAdapter()
    if settings.active_threads_session_user:
        session_file = get_threads_session_file(settings.active_threads_session_user)
        if session_file.exists():
            with contextlib.suppress(AdapterError):
                adapter.load_session(settings.active_threads_session_user, session_file)
    return adapter


def _load_youtube_adapter(settings: Settings) -> YouTubeAdapter:
    adapter = YouTubeAdapter()
    if settings.active_youtube_session_user:
        session_file = get_youtube_session_file(settings.active_youtube_session_user)
        if session_file.exists():
            with contextlib.suppress(AdapterError):
                adapter.load_session(settings.active_youtube_session_user, session_file)
    return adapter


def _load_twitter_adapter(settings: Settings) -> TwitterAdapter:
    adapter = TwitterAdapter()
    if settings.active_twitter_session_user:
        session_file = get_twitter_session_file(settings.active_twitter_session_user)
        if session_file.exists():
            with contextlib.suppress(AdapterError):
                adapter.load_session(settings.active_twitter_session_user, session_file)
    return adapter


def _parse_date(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        console.print(f"[red]Invalid date {raw!r}. Use YYYY-MM-DD.[/red]")
        raise typer.Exit(code=2) from exc


def _format_bytes(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{num_bytes} B"


def _run_download(targets: list[Target], options: DownloadOptions, raw_input: str) -> int:
    setup_logging()
    settings = load_settings()
    adapter = _load_adapter(settings)
    threads_adapter = _load_threads_adapter(settings)
    youtube_adapter = _load_youtube_adapter(settings)
    twitter_adapter = _load_twitter_adapter(settings)
    archive = Archive(get_db_path())
    bus = EventBus()
    limiter = RateLimiter(settings.request_delay_min, settings.request_delay_max)
    engine = DownloadEngine(
        adapter,
        archive,
        settings,
        threads_adapter=threads_adapter,
        youtube_adapter=youtube_adapter,
        twitter_adapter=twitter_adapter,
        event_bus=bus,
        rate_limiter=limiter,
    )

    if options.dry_run:
        try:
            previews = engine.preview(targets, options)
        finally:
            archive.close()
        exit_code = 0
        for prev in previews:
            if prev.error:
                console.print(f"[red]{prev.target.value}:[/red] {prev.error}")
                exit_code = (
                    3 if "login" in prev.error.lower() or "rate" in prev.error.lower() else 1
                )
                continue
            table = Table(title=f"Dry Run: {prev.target.value} ({prev.total_videos} videos)")
            table.add_column("Source")
            table.add_column("Shortcode")
            table.add_column("Slide")
            table.add_column("Date")
            table.add_column("Duration")
            for item in prev.items:
                dur = f"{item.duration:.1f}s" if item.duration is not None else "-"
                table.add_row(
                    item.source.value,
                    item.shortcode,
                    str(item.slide) if item.slide else "-",
                    item.taken_at.strftime("%Y-%m-%d"),
                    dur,
                )
            console.print(table)
        return exit_code

    job_id = uuid.uuid4().hex[:12]
    archive.create_job(
        JobRecord(
            id=job_id,
            input=raw_input,
            options_json=options.model_dump_json(),
            status=JobStatus.RUNNING,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )

    cancel_event = threading.Event()
    prev_handler = signal.getsignal(signal.SIGINT)

    def _on_sigint(_signum: int, _frame: object) -> None:
        if not cancel_event.is_set():
            console.print("\n[yellow]Stopping cleanly after current file...[/yellow]")
            cancel_event.set()

    signal.signal(signal.SIGINT, _on_sigint)

    summary = RunSummary()
    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
        ) as progress:
            active_tasks: dict[str, TaskID] = {}

            def _on_event(event: ProgressEvent) -> None:
                if event.type == EventType.ITEM_PROGRESS:
                    sc = str(event.data.get("shortcode", "video"))
                    dl = int(event.data.get("downloaded_bytes", 0))
                    total = event.data.get("total_bytes")
                    if sc not in active_tasks:
                        active_tasks[sc] = progress.add_task(sc, total=total or None)
                    progress.update(active_tasks[sc], completed=dl, total=total or None)
                elif event.type in (EventType.ITEM_DOWNLOADED, EventType.ITEM_FAILED):
                    sc = str(event.data.get("shortcode", ""))
                    if sc in active_tasks:
                        progress.remove_task(active_tasks.pop(sc))
                elif event.type == EventType.BLOCKED:
                    console.print(
                        f"[bold yellow]Blocked:[/bold yellow] {event.data.get('message')}"
                    )

            unsub = bus.subscribe(_on_event)
            try:
                summary = engine.run(
                    targets,
                    options,
                    job_id=job_id,
                    cancel_event=cancel_event,
                )
            finally:
                unsub()
    finally:
        signal.signal(signal.SIGINT, prev_handler)

    status = _summary_to_status(summary)
    archive.update_job(
        job_id,
        status=status,
        finished_at=datetime.now(timezone.utc).isoformat(),
        found=summary.found,
        downloaded=summary.downloaded,
        skipped=summary.skipped,
        failed=summary.failed,
        error=summary.error,
    )
    archive.close()

    table = Table(title="Download Summary")
    table.add_column("Found", justify="right")
    table.add_column("Downloaded", justify="right", style="green")
    table.add_column("Skipped", justify="right", style="cyan")
    table.add_column("Failed", justify="right", style="red")
    table.add_column("Total Size", justify="right")
    table.add_row(
        str(summary.found),
        str(summary.downloaded),
        str(summary.skipped),
        str(summary.failed),
        _format_bytes(summary.total_bytes),
    )
    console.print(table)

    if summary.blocked:
        return 3
    if summary.failed > 0 or summary.error:
        return 1
    return 0


def _summary_to_status(summary: RunSummary) -> JobStatus:
    if summary.blocked:
        return JobStatus.BLOCKED
    if summary.cancelled:
        return JobStatus.CANCELLED
    if summary.failed > 0 and summary.downloaded > 0:
        return JobStatus.PARTIAL
    if summary.failed > 0 or summary.error:
        return JobStatus.FAILED
    return JobStatus.COMPLETED


@app.command()
def get(
    inputs: Annotated[
        list[str],
        typer.Argument(
            help="Instagram, Meta Threads, or YouTube usernames, channels, playlists, or video URLs"
        ),
    ],
    posts: Annotated[
        bool, typer.Option("--posts/--no-posts", help="Include feed video posts")
    ] = True,
    reels: Annotated[bool, typer.Option("--reels/--no-reels", help="Include reels")] = True,
    stories: Annotated[
        bool, typer.Option("--stories", help="Include stories (requires login)")
    ] = False,
    highlights: Annotated[
        bool, typer.Option("--highlights", help="Include highlights (requires login)")
    ] = False,
    tagged: Annotated[bool, typer.Option("--tagged", help="Include tagged posts")] = False,
    since: Annotated[
        str | None, typer.Option("--since", help="Only videos on or after YYYY-MM-DD")
    ] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="Only videos on or before YYYY-MM-DD")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", min=1, help="Max videos to download")
    ] = None,
    min_duration: Annotated[
        float | None, typer.Option("--min-duration", min=0.0, help="Min duration in seconds")
    ] = None,
    max_duration: Annotated[
        float | None, typer.Option("--max-duration", min=0.0, help="Max duration in seconds")
    ] = None,
    oldest_first: Annotated[
        bool, typer.Option("--oldest-first/--newest-first", help="Order of downloads")
    ] = False,
    quality: Annotated[
        VideoQuality,
        typer.Option(
            "--quality",
            "-q",
            help="Output quality or format: best, 720p, 480p, 360p, or mp3",
        ),
    ] = VideoQuality.BEST,
    out: Annotated[Path | None, typer.Option("--out", help="Output directory")] = None,
    template: Annotated[str | None, typer.Option("--template", help="Filename template")] = None,
    metadata: Annotated[
        bool, typer.Option("--metadata", help="Write .json sidecar per video")
    ] = False,
    thumbnails: Annotated[
        bool, typer.Option("--thumbnails", help="Download video thumbnails")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="List videos without downloading")
    ] = False,
) -> None:
    """Download videos from one or more Instagram, Meta Threads, or YouTube targets."""
    raw = " ".join(inputs)
    try:
        targets = resolve_many(raw)
    except ResolveError as exc:
        console.print(f"[red]Bad input:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    options = DownloadOptions(
        posts=posts,
        reels=reels,
        stories=stories,
        highlights=highlights,
        tagged=tagged,
        since=_parse_date(since),
        until=_parse_date(until),
        limit=limit,
        min_duration=min_duration,
        max_duration=max_duration,
        oldest_first=oldest_first,
        quality=quality,
        output_dir=out,
        template=template,
        metadata=metadata,
        thumbnails=thumbnails,
        dry_run=dry_run,
    )
    code = _run_download(targets, options, raw)
    raise typer.Exit(code=code)


@app.command()
def login(
    username: Annotated[
        str | None,
        typer.Argument(
            help="Your username (omit when using --from-browser or --cookies)"
        ),
    ] = None,
    platform: Annotated[
        str,
        typer.Option(
            "--platform",
            "-p",
            help="Platform to authenticate: instagram (default), threads, or youtube",
        ),
    ] = "instagram",
    from_browser: Annotated[
        str | None,
        typer.Option(
            "--from-browser",
            "-b",
            help=f"Import your local browser session ({', '.join(SUPPORTED_BROWSERS)})",
        ),
    ] = None,
    cookies: Annotated[
        Path | None,
        typer.Option(
            "--cookies",
            help="Import cookies from a local cookies.txt or Firefox cookies.sqlite file",
        ),
    ] = None,
) -> None:
    """Log in to Instagram, Meta Threads, YouTube, or Twitter/X via browser cookies or password (0600)."""
    settings = load_settings()
    target_platform = platform.strip().lower()
    if target_platform not in {"instagram", "threads", "youtube", "twitter"}:
        console.print(
            "[red]Invalid platform.[/red] Choose 'instagram', 'threads', 'youtube', or 'twitter'."
        )
        raise typer.Exit(code=2)

    clean_hint = username.strip().lstrip("@").lower() if username else None

    if target_platform == "youtube":
        if from_browser is None and cookies is None:
            console.print(
                "[red]YouTube login uses browser cookies.[/red] "
                "Run `ynk login --platform youtube --from-browser auto` or `--cookies <file>`."
            )
            raise typer.Exit(code=2)
        yt_adapter = YouTubeAdapter()
        try:
            source, extracted = extract_youtube_cookies(
                from_browser or "auto",
                cookie_file=cookies,
            )
            resolved_user = yt_adapter.import_cookies(extracted, username=clean_hint)
        except (
            BrowserSessionError,
            LoginRequiredError,
            RateLimitError,
            PrivateProfileError,
            AdapterError,
        ) as exc:
            console.print(f"[red]YouTube session import failed:[/red] {exc}")
            raise typer.Exit(code=3) from exc

        settings.active_youtube_session_user = resolved_user
        save_settings(settings)
        session_file = get_youtube_session_file(resolved_user)
        console.print(
            f"[green]Logged in to YouTube as @{resolved_user}[/green] via {source}. "
            f"Session saved to {session_file}"
        )
        return

    if target_platform == "threads":
        if from_browser is None and cookies is None:
            console.print(
                "[red]Threads login uses browser cookies.[/red] "
                "Run `ynk login --platform threads --from-browser auto` or `--cookies <file>`."
            )
            raise typer.Exit(code=2)
        threads_adapter = ThreadsAdapter()
        try:
            source, extracted = extract_threads_cookies(
                from_browser or "auto",
                cookie_file=cookies,
            )
            resolved_user = threads_adapter.import_cookies(extracted, username=clean_hint)
        except (
            BrowserSessionError,
            LoginRequiredError,
            RateLimitError,
            PrivateProfileError,
            AdapterError,
        ) as exc:
            console.print(f"[red]Threads session import failed:[/red] {exc}")
            raise typer.Exit(code=3) from exc

        settings.active_threads_session_user = resolved_user
        save_settings(settings)
        session_file = get_threads_session_file(resolved_user)
        console.print(
            f"[green]Logged in to Threads as @{resolved_user}[/green] via {source}. "
            f"Session saved to {session_file}"
        )
        return

    if target_platform == "twitter":
        if from_browser is None and cookies is None:
            console.print(
                "[red]Twitter/X login uses browser cookies.[/red] "
                "Run `ynk login --platform twitter --from-browser auto` or `--cookies <file>`."
            )
            raise typer.Exit(code=2)
        tw_adapter = TwitterAdapter()
        try:
            source, extracted = extract_twitter_cookies(
                from_browser or "auto",
                cookie_file=cookies,
            )
            resolved_user = tw_adapter.import_cookies(extracted, username=clean_hint)
        except (
            BrowserSessionError,
            LoginRequiredError,
            RateLimitError,
            PrivateProfileError,
            AdapterError,
        ) as exc:
            console.print(f"[red]Twitter session import failed:[/red] {exc}")
            raise typer.Exit(code=3) from exc

        settings.active_twitter_session_user = resolved_user
        save_settings(settings)
        session_file = get_twitter_session_file(resolved_user)
        console.print(
            f"[green]Logged in to Twitter/X as @{resolved_user}[/green] via {source}. "
            f"Session saved to {session_file}"
        )
        return

    adapter = InstaloaderAdapter()

    if from_browser is not None or cookies is not None:
        try:
            source, extracted = extract_instagram_cookies(
                from_browser or "auto",
                cookie_file=cookies,
            )
            resolved_user = adapter.import_cookies(extracted, username=clean_hint)
        except (
            BrowserSessionError,
            LoginRequiredError,
            RateLimitError,
            PrivateProfileError,
            AdapterError,
        ) as exc:
            console.print(f"[red]Browser session import failed:[/red] {exc}")
            raise typer.Exit(code=3) from exc

        settings.active_session_user = resolved_user
        save_settings(settings)
        session_file = get_session_file(resolved_user)
        console.print(
            f"[green]Logged in as @{resolved_user}[/green] via {source}. "
            f"Session saved to {session_file}"
        )
        return

    if not clean_hint:
        console.print(
            "[red]Missing login method.[/red] Run `ynk login --from-browser auto` "
            "(recommended) or `ynk login <username>`."
        )
        raise typer.Exit(code=2)

    password = typer.prompt(f"Password for @{clean_hint}", hide_input=True)
    session_file = get_session_file(clean_hint)

    try:
        adapter.login(clean_hint, password, session_file)
    except TwoFactorRequiredError:
        code = typer.prompt("2FA verification code")
        try:
            adapter.complete_2fa(clean_hint, code.strip(), session_file)
        except AdapterError as exc:
            console.print(f"[red]2FA login failed:[/red] {exc}")
            raise typer.Exit(code=3) from exc
    except (LoginRequiredError, RateLimitError, PrivateProfileError, AdapterError) as exc:
        console.print(f"[red]Login failed:[/red] {exc}")
        console.print(
            "[dim]Tip: Try `ynk login --from-browser auto` to import your browser session "
            "without password challenges.[/dim]"
        )
        raise typer.Exit(code=3) from exc

    settings.active_session_user = clean_hint
    save_settings(settings)
    console.print(f"[green]Logged in as @{clean_hint}.[/green] Session saved to {session_file}")


@app.command()
def logout(
    platform: Annotated[
        str,
        typer.Option(
            "--platform",
            "-p",
            help="Platform session to remove: instagram, threads, youtube, or all",
        ),
    ] = "instagram",
) -> None:
    """Log out and delete the stored session file."""
    settings = load_settings()
    target_platform = platform.strip().lower()
    if target_platform not in {"instagram", "threads", "youtube", "twitter", "all"}:
        console.print(
            "[red]Invalid platform.[/red] "
            "Choose 'instagram', 'threads', 'youtube', 'twitter', or 'all'."
        )
        raise typer.Exit(code=2)

    removed = False
    if target_platform in {"instagram", "all"} and settings.active_session_user:
        session_file = get_session_file(settings.active_session_user)
        adapter = InstaloaderAdapter()
        adapter.logout(session_file)
        settings.active_session_user = None
        removed = True
    if target_platform in {"threads", "all"} and settings.active_threads_session_user:
        t_session_file = get_threads_session_file(settings.active_threads_session_user)
        t_adapter = ThreadsAdapter()
        t_adapter.logout(t_session_file)
        settings.active_threads_session_user = None
        removed = True
    if target_platform in {"youtube", "all"} and settings.active_youtube_session_user:
        y_session_file = get_youtube_session_file(settings.active_youtube_session_user)
        y_adapter = YouTubeAdapter()
        y_adapter.logout(y_session_file)
        settings.active_youtube_session_user = None
        removed = True
    if target_platform in {"twitter", "all"} and settings.active_twitter_session_user:
        tw_session_file = get_twitter_session_file(settings.active_twitter_session_user)
        tw_adapter = TwitterAdapter()
        tw_adapter.logout(tw_session_file)
        settings.active_twitter_session_user = None
        removed = True

    if not removed:
        console.print("Not logged in.")
        return
    save_settings(settings)
    console.print("[green]Logged out and removed saved session.[/green]")


@app.command()
def whoami() -> None:
    """Show the currently logged-in Instagram, Threads, and YouTube accounts."""
    settings = load_settings()
    if (
        not settings.active_session_user
        and not settings.active_threads_session_user
        and not settings.active_youtube_session_user
        and not settings.active_twitter_session_user
    ):
        console.print("Not logged in (anonymous mode).")
        return
    if settings.active_session_user:
        session_file = get_session_file(settings.active_session_user)
        if not session_file.exists():
            console.print(
                f"Instagram session for @{settings.active_session_user} is missing. "
                "Run `ynk login`."
            )
            raise typer.Exit(code=3)
        console.print(f"Instagram: logged in as [bold]@{settings.active_session_user}[/bold]")
    if settings.active_threads_session_user:
        t_session_file = get_threads_session_file(settings.active_threads_session_user)
        if not t_session_file.exists():
            console.print(
                f"Threads session for @{settings.active_threads_session_user} is missing. "
                "Run `ynk login --platform threads --from-browser auto`."
            )
            raise typer.Exit(code=3)
        console.print(
            f"Threads: logged in as [bold]@{settings.active_threads_session_user}[/bold]"
        )
    if settings.active_youtube_session_user:
        y_session_file = get_youtube_session_file(settings.active_youtube_session_user)
        if not y_session_file.exists():
            console.print(
                f"YouTube session for @{settings.active_youtube_session_user} is missing. "
                "Run `ynk login --platform youtube --from-browser auto`."
            )
            raise typer.Exit(code=3)
        console.print(
            f"YouTube: logged in as [bold]@{settings.active_youtube_session_user}[/bold]"
        )
    if settings.active_twitter_session_user:
        tw_session_file = get_twitter_session_file(settings.active_twitter_session_user)
        if not tw_session_file.exists():
            console.print(
                f"Twitter session for @{settings.active_twitter_session_user} is missing. "
                "Run `ynk login --platform twitter --from-browser auto`."
            )
            raise typer.Exit(code=3)
        console.print(
            f"Twitter/X: logged in as [bold]@{settings.active_twitter_session_user}[/bold]"
        )


@app.command()
def sync() -> None:
    """Re-run every previously downloaded profile/channel and fetch only new videos."""
    archive = Archive(get_db_path())
    profile_targets = archive.list_downloaded_profile_targets()
    archive.close()
    if not profile_targets:
        console.print("No previously downloaded profiles found.")
        return

    def _to_platform(raw_plat: str) -> Platform:
        if raw_plat == "threads":
            return "threads"
        if raw_plat == "youtube":
            return "youtube"
        if raw_plat == "twitter":
            return "twitter"
        return "instagram"

    targets = [
        Target(kind="profile", value=username, platform=_to_platform(platform))
        for platform, username in profile_targets
    ]
    raw_names = [
        f"{platform}:@{username}" if platform in {"threads", "youtube", "twitter"} else username
        for platform, username in profile_targets
    ]
    code = _run_download(targets, DownloadOptions(), " ".join(raw_names))
    raise typer.Exit(code=code)


@app.command()
def history(
    limit: Annotated[int, typer.Option("--limit", min=1, help="Number of jobs to show")] = 20,
) -> None:
    """Show a table of past download jobs."""
    archive = Archive(get_db_path())
    jobs = archive.list_jobs(limit=limit)
    archive.close()
    table = Table(title="Job History")
    table.add_column("ID")
    table.add_column("Input")
    table.add_column("Status")
    table.add_column("Found", justify="right")
    table.add_column("Downloaded", justify="right")
    table.add_column("Skipped", justify="right")
    table.add_column("Failed", justify="right")
    table.add_column("Created")
    for job in jobs:
        table.add_row(
            job.id,
            job.input,
            job.status.value,
            str(job.found),
            str(job.downloaded),
            str(job.skipped),
            str(job.failed),
            job.created_at[:19],
        )
    console.print(table)


@app.command()
def serve(
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 8765,
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    open_browser: Annotated[
        bool, typer.Option("--open", help="Open the web UI in your browser")
    ] = False,
) -> None:
    """Start the local ynk web UI server."""
    if host == "0.0.0.0":
        console.print(
            "[bold yellow]WARNING:[/bold yellow] "
            "Listening on 0.0.0.0 exposes ynk to your local network."
        )
    url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}"
    console.print(f"Starting ynk web UI at [bold]{url}[/bold]")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    from ynk.web.server import create_app

    uvicorn.run(create_app(), host=host, port=port, log_level="warning")


@config_app.command("show")
def config_show() -> None:
    """Show current ynk configuration."""
    settings = load_settings()
    console.print_json(settings.model_dump_json(indent=2))


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="Setting key")],
    value: Annotated[str, typer.Argument(help="Setting value")],
) -> None:
    """Update a ynk configuration setting."""
    settings = load_settings()
    data = settings.model_dump()
    if key not in data:
        console.print(f"[red]Unknown setting:[/red] {key}. Valid keys: {', '.join(data.keys())}")
        raise typer.Exit(code=2)
    data[key] = value
    try:
        updated = Settings.model_validate(data)
    except Exception as exc:
        console.print(f"[red]Invalid value for {key}:[/red] {exc}")
        raise typer.Exit(code=2) from exc
    save_settings(updated)
    console.print(f"[green]Updated {key} = {getattr(updated, key)}[/green]")
