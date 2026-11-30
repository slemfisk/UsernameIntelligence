"""Command line: ``username-intel`` / ``python -m username_intel``.

scan USERNAME... --confirm-lawful-basis [--category C] [--output FILE]
sites list | sites validate | sites assign-ids --output FILE
export REPORT.json [--format csv] [--output FILE]
db status | db migrate | db cleanup [--vacuum] | db check
db backup DEST | db restore BACKUP [--force]
dataset audit | quality benchmark | quality live --allowlist FILE | quality show REPORT
jobs list | jobs show JOB_ID | jobs export JOB_ID [--format csv]
version
"""

import argparse
import asyncio
import io
import json
import os
import platform
import sys
from collections.abc import Awaitable, Callable, Sequence
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path

from pydantic import ValidationError

from username_intel.dataset import DatasetError
from username_intel.engine.common import Verdict
from username_intel.engine.transport import Fetcher
from username_intel.models import Category, effective_site_ids
from username_intel.scan.export import (
    ScanReport,
    build_report,
    load_report,
    to_csv,
    to_json,
    write_csv,
    write_json,
)
from username_intel.scan.job import MAX_USERNAMES, ScanConfig, ScanConfigError, ScanJob
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobProgress, JobState
from username_intel.scan.runner import ScanRunner
from username_intel.storage.backup import backup_database, check_database, restore_database
from username_intel.storage.database import (
    DATABASE_ENV,
    DEFAULT_DATABASE_PATH,
    Database,
    peek_schema_version,
)
from username_intel.storage.errors import StorageError
from username_intel.storage.models import OPERATOR, CleanupResult, Owner
from username_intel.storage.repository import Repository
from username_intel.storage.retention import StorageLimits

DEFAULT_DATASET = Path("data/sites.json")
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130

PURPOSE_NOTICE = """\
Refusing to scan without --confirm-lawful-basis.

Only search for your own usernames, or where you have a documented lawful basis (e.g. an
authorized investigation). Collecting information about an identifiable person is processing
of personal data (GDPR). Results are leads to verify, never facts: the same username on two
sites may belong to different people."""


def _version() -> str:
    try:
        return package_version("username-intel")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree
        return "0+unknown"


def _category(value: str) -> Category:
    if value.lower() == "nsfw":
        return Category.NSFW
    try:
        return Category(value)
    except ValueError as e:
        choices = ", ".join(c.value for c in Category if c is not Category.NSFW) + ", nsfw"
        raise argparse.ArgumentTypeError(
            f"unknown category {value!r} (choose from {choices})"
        ) from e


# --- seams (tests replace these to point at the local mock server) ---------------------------


def _load_registry(args: argparse.Namespace) -> SiteRegistry:
    return SiteRegistry.from_path(args.dataset, expected_sha256=args.sha256)


def _make_fetcher(registry: SiteRegistry) -> Fetcher:
    return Fetcher(registry.policy)  # application-wide scheduler, default transport config


# --- commands ---


def cmd_version(args: argparse.Namespace) -> int:
    print(f"username-intel {_version()} (Python {platform.python_version()})")
    try:
        registry = _load_registry(args)
    except (DatasetError, OSError) as e:
        print(f"dataset: unavailable ({type(e).__name__})")
    else:
        print(f"dataset: {args.dataset} version {registry.version} sha256 {registry.sha256}")
    return EXIT_OK


def cmd_sites_list(args: argparse.Namespace) -> int:
    registry = _load_registry(args)
    selected = registry.select(args.category, include_nsfw=args.nsfw)
    for entry in selected:
        print(f"{entry.id}\t{entry.category.value}\t{entry.name}")
    if args.excluded:
        for ex in registry.excluded:
            print(f"{ex.id}\t{ex.category.value}\t{ex.name}\tEXCLUDED: {ex.reason}")
    print(
        f"{len(selected)} site(s) selected, {len(registry.sites)} enabled, "
        f"{len(registry.excluded)} excluded; dataset version {registry.version}",
        file=sys.stderr,
    )
    return EXIT_OK


def cmd_sites_validate(args: argparse.Namespace) -> int:
    registry = _load_registry(args)
    for warning in registry.loaded.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for ex in registry.excluded:
        print(f"excluded: {ex.name}: {ex.reason}", file=sys.stderr)
    print(
        f"ok: {len(registry.loaded.dataset.sites)} sites ({len(registry.sites)} enabled, "
        f"{len(registry.excluded)} excluded), {len(registry.loaded.warnings)} warning(s), "
        f"version {registry.version}, sha256 {registry.sha256}"
    )
    return EXIT_OK


def _write_report(report: ScanReport, path: Path, fmt: str) -> None:
    (write_csv if fmt == "csv" else write_json)(report, path)
    print(f"wrote {fmt.upper()} report to {path}", file=sys.stderr)


def _format_for(path: Path | None, explicit: str | None) -> str:
    if explicit:
        return explicit
    return "csv" if path is not None and path.suffix.lower() == ".csv" else "json"


def _print_summary(job: ScanJob, show_all: bool) -> None:
    for record in job.results.records:
        r = record.result
        if show_all or r.verdict is Verdict.FOUND:
            print(
                f"{r.verdict.value:<9} {r.confidence.score:.2f} {r.confidence.level:<6} "
                f"{record.site_id:<24} {r.username:<16} {r.url or ''}"
            )
    p = job.progress()
    counts = ", ".join(f"{v.value} {n}" for v, n in p.counts.items())
    print(
        f"{job.state.value}: {p.completed}/{p.total} checks ({counts}, skipped {p.skipped}); "
        f"job {job.id}; dataset {job.dataset_version}",
        file=sys.stderr,
    )
    print("Results are leads to verify, not facts.", file=sys.stderr)


async def _scan(registry: SiteRegistry, config: ScanConfig, args: argparse.Namespace) -> int:
    show_progress = not args.quiet and sys.stderr.isatty()

    def progress(p: JobProgress) -> None:
        if show_progress:
            print(f"\r{p.completed}/{p.total} checks", end="", file=sys.stderr, flush=True)

    async with _make_fetcher(registry) as fetcher:
        runner = ScanRunner(registry, fetcher)
        job = runner.start(config, on_progress=progress)
        try:
            await job.wait()
        finally:  # also on Ctrl+C: keep what was collected
            if show_progress:
                print(file=sys.stderr)
            if args.output is not None:
                _write_report(build_report(job), args.output, _format_for(args.output, args.format))
    _print_summary(job, args.all)
    return EXIT_OK


def cmd_scan(args: argparse.Namespace) -> int:
    if not args.confirm_lawful_basis:
        print(PURPOSE_NOTICE, file=sys.stderr)
        return EXIT_USAGE
    try:  # validate everything before any network activity
        config = ScanConfig(
            usernames=tuple(args.usernames),
            categories=frozenset(args.category) if args.category else None,
            include_nsfw=args.nsfw,
            with_control=args.control,
            concurrency=args.concurrency,
        )
    except ValidationError as e:
        for err in e.errors():
            where = ".".join(str(p) for p in err["loc"])
            print(f"invalid input: {where}: {err['msg']}", file=sys.stderr)
        return EXIT_USAGE
    registry = _load_registry(args)
    try:
        return asyncio.run(_scan(registry, config, args))
    except ScanConfigError as e:
        print(f"invalid input: {e}", file=sys.stderr)
        return EXIT_USAGE


def cmd_export(args: argparse.Namespace) -> int:
    try:
        report = load_report(args.input)
    except (OSError, ValueError) as e:
        print(f"cannot read report {args.input}: {e}", file=sys.stderr)
        return EXIT_ERROR
    fmt = _format_for(args.output, args.format)
    if args.output is None:
        sys.stdout.write(to_csv(report) if fmt == "csv" else to_json(report))
    else:
        _write_report(report, args.output, fmt)
    return EXIT_OK


# --- durable storage: db and jobs (operator tools: local file access = operator access) ---


def _database_path(args: argparse.Namespace) -> Path:
    explicit: Path | None = args.database
    return explicit or Path(os.environ.get(DATABASE_ENV) or DEFAULT_DATABASE_PATH)


async def _with_repo[T](
    path: Path, action: Callable[[Repository], Awaitable[T]], *, migrate: bool = True
) -> T:
    db = await Database.open(path, migrate=migrate)
    try:
        return await action(Repository(db))
    finally:
        await db.close()


def _storage(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """Report storage problems as one line (no tracebacks, no row contents)."""

    def wrapper(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except StorageError as e:
            print(f"storage error: {e}", file=sys.stderr)
            return EXIT_ERROR

    return wrapper


def _require_database(path: Path) -> bool:
    if asyncio.run(peek_schema_version(path)) is None:
        print(f"no database at {path}", file=sys.stderr)
        return False
    return True


@_storage
def cmd_db_status(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    stats = asyncio.run(_with_repo(path, lambda r: r.get_database_statistics(), migrate=False))
    if args.json:
        print(stats.model_dump_json(indent=2))
        return EXIT_OK
    limits = StorageLimits.from_env()
    mib = 1024**2
    used = stats.size_bytes + stats.wal_bytes
    states = ", ".join(f"{k} {v}" for k, v in stats.jobs_by_state.items()) or "none"
    print(f"database: {stats.path} (schema v{stats.schema_version}, SQLite {stats.sqlite_version})")
    print(
        f"size: {used / mib:.1f} MiB of {limits.max_database_bytes / mib:.0f} MiB limit "
        f"({stats.free_bytes / mib:.1f} MiB free pages, WAL {stats.wal_bytes / mib:.1f} MiB)"
    )
    print(f"jobs: {stats.jobs} ({states})")
    print(
        f"results: {stats.results} (limit {limits.max_total_results}), "
        f"skipped: {stats.skipped_checks}, events: {stats.events}"
    )
    print(f"dataset versions: {stats.dataset_versions}, site identities: {stats.site_identities}")
    return EXIT_OK


@_storage
def cmd_db_migrate(args: argparse.Namespace) -> int:
    path = _database_path(args)
    before = asyncio.run(peek_schema_version(path))
    asyncio.run(_with_repo(path, lambda r: asyncio.sleep(0)))  # open() migrates
    after = asyncio.run(peek_schema_version(path))
    if before == after:
        print(f"{path}: schema v{after} is current")
    else:
        print(f"{path}: migrated schema v{before or 0} -> v{after}")
    return EXIT_OK


@_storage
def cmd_db_cleanup(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    limits = StorageLimits.from_env()

    async def run(repo: Repository) -> CleanupResult:
        result = await repo.delete_expired_jobs(limits)  # only terminal jobs are ever deleted
        if args.vacuum:
            await repo.vacuum()
        return result

    result = asyncio.run(_with_repo(path, run, migrate=False))
    print(
        f"deleted {result.jobs_deleted} job(s), {result.results_deleted} result(s), "
        f"{result.skipped_deleted} skipped check(s), {result.events_deleted} event(s)"
        + ("; vacuumed" if args.vacuum else "")
    )
    return EXIT_OK


@_storage
def cmd_db_check(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    problems = check_database(path)
    for problem in problems[:20]:
        print(f"problem: {problem}", file=sys.stderr)
    if problems:
        print(f"{path}: {len(problems)} problem(s); restore from a backup", file=sys.stderr)
        return EXIT_ERROR
    print(f"{path}: integrity ok")
    return EXIT_OK


@_storage
def cmd_db_backup(args: argparse.Namespace) -> int:
    """Online, WAL-consistent backup; safe while the API is running."""
    info = backup_database(_database_path(args), args.dest)
    print(
        f"backup written to {info.path} ({info.size_bytes} bytes, schema v{info.schema_version}, "
        f"{info.jobs} jobs, {info.results} results, {info.events} events); integrity ok"
    )
    return EXIT_OK


@_storage
def cmd_db_restore(args: argparse.Namespace) -> int:
    """Verify a backup, then copy it to the database path (stop the API first)."""
    info = restore_database(args.backup, _database_path(args), force=args.force)
    print(
        f"restored {args.backup} to {info.path} (schema v{info.schema_version}, {info.jobs} jobs, "
        f"{info.results} results, {info.events} events); integrity ok"
    )
    return EXIT_OK


@_storage
def cmd_jobs_list(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    owner: Owner = args.owner if args.owner else OPERATOR
    state = JobState(args.state) if args.state else None
    records, total = asyncio.run(
        _with_repo(
            path,
            lambda r: r.list_jobs_for_owner(owner, limit=args.limit, state=state),
            migrate=False,
        )
    )
    for j in records:
        found = j.counts.get(Verdict.FOUND, 0)
        print(
            f"{j.job_id}\t{j.owner_id}\t{j.state.value}\t{j.created_at.isoformat()}"
            f"\t{j.completed}/{j.total}\tfound {found}"
        )
    print(f"{len(records)} of {total} job(s)", file=sys.stderr)
    return EXIT_OK


@_storage
def cmd_jobs_show(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    job = asyncio.run(_with_repo(path, lambda r: r.get_job(args.job_id), migrate=False))
    if job is None:
        print(f"no job {args.job_id!r}", file=sys.stderr)
        return EXIT_ERROR
    print(job.model_dump_json(indent=2))
    return EXIT_OK


@_storage
def cmd_jobs_export(args: argparse.Namespace) -> int:
    path = _database_path(args)
    if not _require_database(path):
        return EXIT_ERROR
    report = asyncio.run(
        _with_repo(path, lambda r: r.load_report(OPERATOR, args.job_id), migrate=False)
    )
    if report is None:
        print(f"no job {args.job_id!r}", file=sys.stderr)
        return EXIT_ERROR
    fmt = _format_for(args.output, args.format)  # the same writers as `scan --output`/`export`
    if args.output is None:
        sys.stdout.write(to_csv(report) if fmt == "csv" else to_json(report))
    else:
        _write_report(report, args.output, fmt)
    return EXIT_OK


def cmd_sites_assign_ids(args: argparse.Namespace) -> int:
    """Freeze every site's current ID into the dataset as an explicit ``id``."""
    registry = SiteRegistry.from_path(args.dataset)  # validates; DatasetError -> exit 1
    ids = effective_site_ids(registry.loaded.dataset.sites)
    raw = json.loads(args.dataset.read_bytes().decode("utf-8-sig"))
    assigned = 0
    for i, (entry, sid) in enumerate(zip(raw["sites"], ids, strict=True)):
        if "id" not in entry:
            raw["sites"][i] = {"id": sid, **entry}
            assigned += 1
    output: Path = args.output
    output.write_text(
        json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    check = SiteRegistry.from_path(output)  # the written file must validate with the same IDs
    if effective_site_ids(check.loaded.dataset.sites) != ids:  # pragma: no cover - invariant
        print("internal error: IDs changed while freezing", file=sys.stderr)
        return EXIT_ERROR
    print(f"wrote {output}: {assigned} explicit id(s) added; all {len(ids)} IDs unchanged")
    return EXIT_OK


# --- parser ---


def build_parser() -> argparse.ArgumentParser:
    dataset_opts = argparse.ArgumentParser(add_help=False)
    dataset_opts.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    dataset_opts.add_argument("--sha256", help="refuse to run unless the dataset has this checksum")

    parser = argparse.ArgumentParser(prog="username-intel")
    sub = parser.add_subparsers(dest="command", required=True)

    version = sub.add_parser(
        "version", parents=[dataset_opts], help="show tool and dataset version"
    )
    version.set_defaults(handler=cmd_version)

    scan = sub.add_parser("scan", parents=[dataset_opts], help="check usernames across sites")
    scan.add_argument(
        "usernames", nargs="+", metavar="USERNAME", help=f"1-{MAX_USERNAMES} usernames"
    )
    scan.add_argument(
        "--category", action="append", type=_category, help="repeatable; default: all but nsfw"
    )
    scan.add_argument("--nsfw", action="store_true", help="include the NSFW category")
    scan.add_argument(
        "--control", action="store_true", help="probe a random username too (2x requests)"
    )
    scan.add_argument("--concurrency", type=int, default=16)
    scan.add_argument("--output", type=Path, help="write a report (.json or .csv)")
    scan.add_argument("--format", choices=("json", "csv"))
    scan.add_argument("--all", action="store_true", help="print every result, not just found")
    scan.add_argument("--quiet", action="store_true", help="no progress output")
    scan.add_argument("--confirm-lawful-basis", action="store_true", help="required; see notice")
    scan.set_defaults(handler=cmd_scan)

    sites = sub.add_parser("sites", help="inspect the site dataset")
    sites_sub = sites.add_subparsers(dest="sites_command", required=True)
    listing = sites_sub.add_parser("list", parents=[dataset_opts], help="list enabled sites")
    listing.add_argument("--category", action="append", type=_category)
    listing.add_argument("--nsfw", action="store_true")
    listing.add_argument("--excluded", action="store_true", help="also show excluded sites")
    listing.set_defaults(handler=cmd_sites_list)
    validate = sites_sub.add_parser("validate", parents=[dataset_opts], help="validate the dataset")
    validate.set_defaults(handler=cmd_sites_validate)

    assign = sites_sub.add_parser(
        "assign-ids", parents=[dataset_opts], help="write explicit, stable site IDs"
    )
    assign.add_argument("--output", type=Path, required=True, help="dataset file to write")
    assign.set_defaults(handler=cmd_sites_assign_ids)

    db_opts = argparse.ArgumentParser(add_help=False)
    db_opts.add_argument(
        "--database",
        type=Path,
        help=f"SQLite file (default: ${DATABASE_ENV} or {DEFAULT_DATABASE_PATH})",
    )
    db = sub.add_parser("db", help="inspect and maintain the job database")
    db_sub = db.add_subparsers(dest="db_command", required=True)
    status = db_sub.add_parser("status", parents=[db_opts], help="statistics and limits")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=cmd_db_status)
    migrate = db_sub.add_parser("migrate", parents=[db_opts], help="apply schema migrations")
    migrate.set_defaults(handler=cmd_db_migrate)
    cleanup = db_sub.add_parser("cleanup", parents=[db_opts], help="apply the retention policy")
    cleanup.add_argument("--vacuum", action="store_true", help="also return free pages to the OS")
    cleanup.set_defaults(handler=cmd_db_cleanup)
    check = db_sub.add_parser("check", parents=[db_opts], help="full integrity check")
    check.set_defaults(handler=cmd_db_check)
    backup = db_sub.add_parser(
        "backup", parents=[db_opts], help="online WAL-consistent backup (API may keep running)"
    )
    backup.add_argument("dest", type=Path, help="new backup file (must not exist)")
    backup.set_defaults(handler=cmd_db_backup)
    restore = db_sub.add_parser(
        "restore", parents=[db_opts], help="verify a backup and restore it (API stopped)"
    )
    restore.add_argument("backup", type=Path, help="backup file written by db backup")
    restore.add_argument(
        "--force", action="store_true", help="replace an existing database (stop the API first)"
    )
    restore.set_defaults(handler=cmd_db_restore)

    jobs = sub.add_parser("jobs", help="stored job history")
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)
    jlist = jobs_sub.add_parser("list", parents=[db_opts], help="newest first")
    jlist.add_argument("--owner", help="only this principal's jobs")
    jlist.add_argument("--state", choices=[s.value for s in JobState])
    jlist.add_argument("--limit", type=int, default=50)
    jlist.set_defaults(handler=cmd_jobs_list)
    show = jobs_sub.add_parser("show", parents=[db_opts], help="one job's stored record")
    show.add_argument("job_id")
    show.set_defaults(handler=cmd_jobs_show)
    jexport = jobs_sub.add_parser("export", parents=[db_opts], help="a stored job's report")
    jexport.add_argument("job_id")
    jexport.add_argument("--format", choices=("json", "csv"))
    jexport.add_argument("--output", type=Path, help="default: stdout")
    jexport.set_defaults(handler=cmd_jobs_export)

    export = sub.add_parser("export", help="convert a saved JSON report")
    export.add_argument("input", type=Path)
    export.add_argument("--format", choices=("json", "csv"))
    export.add_argument("--output", type=Path, help="default: stdout")
    export.set_defaults(handler=cmd_export)

    from username_intel.evaluation.commands import add_commands  # keeps startup light

    add_commands(sub, dataset_opts)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows code pages can't encode every site name
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    args = build_parser().parse_args(argv)
    try:
        code: int = args.handler(args)
    except DatasetError as e:
        print(e, file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("\ninterrupted; partial report written if --output was given", file=sys.stderr)
        return EXIT_INTERRUPTED
    return code
