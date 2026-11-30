"""Run scans: username x site checks over the shared Fetcher/Scheduler.

- All input is validated (``ScanConfig``) and the plan computed before any task exists.
- Each job runs ``config.concurrency`` workers in one ``asyncio.TaskGroup``; workers pull
  (username, site) pairs from a shared iterator, so a 10 x 700 scan never holds 7000 tasks.
- Every request goes through ``fetcher.scheduler`` with the job ID as the scheduler job key:
  limits are shared by all jobs and slots are granted round-robin between them.
- Pairs are ordered username-major, so consecutive checks hit different hosts.
"""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass

from username_intel.engine.builder import NotApplicableError, UsernameError
from username_intel.engine.check import CheckResult, check_site
from username_intel.engine.common import Verdict
from username_intel.engine.confidence import score
from username_intel.engine.scheduler import Scheduler
from username_intel.engine.transport import Fetcher
from username_intel.scan.job import ScanConfig, ScanConfigError, ScanJob, utcnow
from username_intel.scan.registry import RegisteredSite, SiteRegistry
from username_intel.scan.results import JobProgress, JobState, ScanRecord, SkippedCheck

ProgressCallback = Callable[[JobProgress], None]


@dataclass(frozen=True)
class PreparedScan:
    """A validated, planned job that has not started (see ``ScanRunner.prepare``)."""

    job: ScanJob
    plan: list[tuple[str, RegisteredSite]]


class ScanRunner:
    def __init__(self, registry: SiteRegistry, fetcher: Fetcher) -> None:
        self.registry = registry
        self.fetcher = fetcher

    @property
    def scheduler(self) -> Scheduler:
        """The application-wide scheduler shared by every job (owned by the fetcher)."""
        return self.fetcher.scheduler

    def plan(self, config: ScanConfig) -> list[tuple[str, RegisteredSite]]:
        sites = self.registry.select(config.categories, include_nsfw=config.include_nsfw)
        if not sites:
            raise ScanConfigError("no enabled site matches the selected categories")
        return [(username, site) for username in config.usernames for site in sites]

    def prepare(self, config: ScanConfig) -> "PreparedScan":
        """Validate and plan a job without starting it (no task is created), so callers can
        persist it first. Raises ScanConfigError."""
        plan = self.plan(config)
        job = ScanJob(
            config,
            total=len(plan),
            dataset_sha256=self.registry.sha256,
            dataset_version=self.registry.version,
        )
        return PreparedScan(job, plan)

    def launch(
        self, prepared: "PreparedScan", *, on_progress: ProgressCallback | None = None
    ) -> ScanJob:
        job = prepared.job
        job.attach(
            asyncio.create_task(
                self._execute(job, prepared.plan, on_progress), name=f"scan-{job.id}"
            )
        )
        return job

    def start(self, config: ScanConfig, *, on_progress: ProgressCallback | None = None) -> ScanJob:
        """Validate, plan and launch a job. Raises ScanConfigError before creating any task."""
        return self.launch(self.prepare(config), on_progress=on_progress)

    async def run(
        self, config: ScanConfig, *, on_progress: ProgressCallback | None = None
    ) -> ScanJob:
        job = self.start(config, on_progress=on_progress)
        await job.wait()
        return job

    async def _execute(
        self,
        job: ScanJob,
        plan: list[tuple[str, RegisteredSite]],
        on_progress: ProgressCallback | None,
    ) -> None:
        job.state = JobState.RUNNING
        job.started_at = utcnow()
        pairs = iter(plan)
        try:
            async with asyncio.TaskGroup() as group:
                for i in range(min(job.config.concurrency, len(plan))):
                    group.create_task(
                        self._worker(job, pairs, on_progress), name=f"scan-{job.id}-worker-{i}"
                    )
            job.state = JobState.COMPLETED
        except asyncio.CancelledError:
            job.state = JobState.CANCELLED
            task = asyncio.current_task()
            if job.cancel_requested and task is not None:
                task.uncancel()  # our own cancel(): finish normally with state CANCELLED
            else:
                raise
        except Exception as e:  # checks are contained by workers; e.g. a failing progress callback
            cause: BaseException = e
            while isinstance(cause, BaseExceptionGroup) and cause.exceptions:
                # TaskGroup wraps worker errors (several workers may fail in the same tick)
                cause = cause.exceptions[0]
            job.state = JobState.FAILED
            job.error = f"{type(cause).__name__}: {cause}"
        finally:
            job.finished_at = utcnow()
            with suppress(Exception):  # a broken callback already failed the job
                _notify(job, on_progress)

    async def _worker(
        self,
        job: ScanJob,
        pairs: Iterator[tuple[str, RegisteredSite]],
        on_progress: ProgressCallback | None,
    ) -> None:
        for username, entry in pairs:
            started = utcnow()
            try:
                result = await check_site(
                    entry.site,
                    username,
                    self.fetcher,
                    job=job.id,
                    with_control=job.config.with_control,
                )
            except (NotApplicableError, UsernameError) as e:
                job.results.skip(
                    SkippedCheck(entry.id, entry.name, entry.category, username, str(e))
                )
            except Exception as e:  # one broken check must not sink the scan (partial failure)
                job.results.add(
                    ScanRecord(
                        entry.id,
                        entry.category,
                        _internal_error(entry, username, e),
                        started,
                        utcnow(),
                    )
                )
            else:
                job.results.add(ScanRecord(entry.id, entry.category, result, started, utcnow()))
            _notify(job, on_progress)


def _internal_error(entry: RegisteredSite, username: str, exc: Exception) -> CheckResult:
    return CheckResult(
        site=entry.name,
        username=username,
        verdict=Verdict.ERROR,
        reason=f"internal error: {type(exc).__name__}",
        confidence=score(Verdict.ERROR, []),
        signals=(),
        http_status=None,
        url=None,
        attempts=0,
        error=None,
        rule="internal_error",
    )


def _notify(job: ScanJob, on_progress: ProgressCallback | None) -> None:
    if on_progress is not None:
        on_progress(job.progress())
