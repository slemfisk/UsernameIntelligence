"""CLI commands: ``dataset audit``, ``quality benchmark``, ``quality live``, ``quality show``."""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from username_intel.dataset import DatasetError, checksum
from username_intel.engine.transport import Fetcher
from username_intel.evaluation.benchmark import BENCHMARK_VERSION, label_digest, run
from username_intel.evaluation.corpus import build_corpus
from username_intel.evaluation.dataset_quality import audit_data, audit_file, summarize
from username_intel.evaluation.holdout import KNOWN_DISAGREEMENTS, build_holdout
from username_intel.evaluation.live import (
    AllowlistError,
    LiveRun,
    live_scheduler,
    load_allowlist,
    run_live,
)
from username_intel.evaluation.models import QualityReport
from username_intel.evaluation.readiness import assess_dataset, render
from username_intel.evaluation.report import build_report, load_report, save_report, summary
from username_intel.scan.registry import SiteRegistry

EXIT_OK, EXIT_ERROR, EXIT_USAGE = 0, 1, 2

LIVE_NOTICE = """\
Refusing to run a live evaluation without --confirm-authorized.

A live evaluation sends real requests to the sites in your allowlist. Only list accounts you
control or the sites' own test accounts, respect each site's terms and rate limits, and stop
if a site asks you to. The run stops by itself at the first CAPTCHA, challenge, login wall or
rate limit; it never tries to get past one."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def cmd_dataset_audit(args: argparse.Namespace) -> int:
    findings, version, _ = audit_file(args.dataset)
    if args.json:
        print(json.dumps([f.model_dump() for f in findings], indent=2))
    else:
        counts = summarize(findings)
        print(
            f"{args.dataset} (version {version}): "
            + ", ".join(f"{k} {v}" for k, v in counts.items())
        )
        for f in findings:
            where = f" [{f.site}]" if f.site else ""
            print(f"  {f.severity:8} {f.code}{where}: {f.message}")
    return EXIT_ERROR if any(f.severity in ("error", "security") for f in findings) else EXIT_OK


def cmd_dataset_readiness(args: argparse.Namespace) -> int:
    live = None
    if args.live_report:
        try:
            live = load_report(args.live_report)
        except (OSError, ValueError) as e:
            print(f"cannot read {args.live_report}: {e}", file=sys.stderr)
            return EXIT_ERROR
        if live.kind != "live":
            print("--live-report must be a live evaluation report", file=sys.stderr)
            return EXIT_ERROR
    report = assess_dataset(args.dataset, live)
    print(report.model_dump_json(indent=2) if args.json else render(report))
    if report.live_report_ignored:
        print(f"live report not used: {report.live_report_ignored}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_ERROR if report.refused else EXIT_OK


def _emit(report_text: str, report: QualityReport, args: argparse.Namespace) -> None:
    if args.output:
        save_report(report, args.output)
        print(f"report written to {args.output}", file=sys.stderr)
    print(report.model_dump_json(indent=2) if args.json else report_text)


def cmd_quality_benchmark(args: argparse.Namespace) -> int:
    corpus = build_holdout() if args.corpus == "holdout" else build_corpus()
    cases = run(corpus)
    site_docs = [s.model_dump(mode="json", exclude_none=True) for s in corpus.sites]
    digest = checksum(site_docs)
    report = build_report(
        cases,
        corpus.sites,
        kind="synthetic",
        benchmark_version=BENCHMARK_VERSION,
        corpus_version=corpus.version,
        dataset_version=digest[:12],
        dataset_sha256=digest,
        evaluated_at=_now(),
        findings=audit_data({"sites": site_docs}),
        label_digest=label_digest(corpus),
    )
    got = {c.fixture_id: c.outcome.value for c in cases if not c.matches_expected}
    known = KNOWN_DISAGREEMENTS if args.corpus == "holdout" else {}
    lines = [summary(report)]
    if known:
        lines += ["", "Known holdout disagreements (findings, see docs/release-readiness.md):"]
        lines += [f"  {k}: detector says {v}" for k, v in sorted(known.items())]
    _emit("\n".join(lines), report, args)
    if got != known:  # a new disagreement, or a known one that changed: needs review
        changed = sorted(set(got.items()) ^ set(known.items()))
        print(f"unexpected benchmark result: {changed}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def cmd_quality_live(args: argparse.Namespace) -> int:
    if not args.confirm_authorized:
        print(LIVE_NOTICE, file=sys.stderr)
        return EXIT_USAGE
    try:
        registry = SiteRegistry.from_path(args.dataset, expected_sha256=args.sha256)
        allowlist = load_allowlist(args.allowlist, registry)
    except (DatasetError, AllowlistError) as e:
        print(e, file=sys.stderr)
        return EXIT_ERROR

    async def go() -> LiveRun:
        async with Fetcher(registry.policy, live_scheduler()) as fetcher:
            return await run_live(registry, allowlist, fetcher)

    live = asyncio.run(go())
    sites = [registry.get(e.site_id).site for e in allowlist.sites]
    report = build_report(
        live.cases,
        sites,
        kind="live",
        benchmark_version=BENCHMARK_VERSION,
        corpus_version="live allowlist",
        dataset_version=registry.version,
        dataset_sha256=registry.sha256,
        evaluated_at=_now(),
        evaluation_id=live.evaluation_id,
        scope=allowlist.scope_record(),
        stopped=live.stopped is not None,
        stop_reason=live.stopped,
    )
    _emit(summary(report), report, args)
    return EXIT_ERROR if live.stopped else EXIT_OK


def cmd_quality_show(args: argparse.Namespace) -> int:
    try:
        report = load_report(args.report)
    except (OSError, ValueError) as e:
        print(f"cannot read {args.report}: {e}", file=sys.stderr)
        return EXIT_ERROR
    print(summary(report))
    return EXIT_OK


def add_commands(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
    dataset_opts: argparse.ArgumentParser,
) -> None:
    dataset = sub.add_parser("dataset", help="dataset quality")
    dataset_sub = dataset.add_subparsers(dest="dataset_command", required=True)
    audit = dataset_sub.add_parser(
        "audit", parents=[dataset_opts], help="errors, security exclusions, quality warnings"
    )
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(handler=cmd_dataset_audit)
    ready = dataset_sub.add_parser(
        "readiness", parents=[dataset_opts], help="per-site release readiness (never assumed)"
    )
    ready.add_argument("--live-report", type=Path, help="a live quality report as evidence")
    ready.add_argument("--json", action="store_true")
    ready.set_defaults(handler=cmd_dataset_readiness)

    quality = sub.add_parser("quality", help="detection quality evaluation")
    quality_sub = quality.add_subparsers(dest="quality_command", required=True)
    bench = quality_sub.add_parser(
        "benchmark", help="replay the synthetic labeled corpus (no network)"
    )
    bench.add_argument(
        "--corpus",
        choices=("original", "holdout"),
        default="original",
        help="original (used to develop the rules) or holdout (written after; never tuned on)",
    )
    bench.add_argument("--json", action="store_true", help="print the full JSON report")
    bench.add_argument("--output", type=Path, help="also save the JSON report here")
    bench.set_defaults(handler=cmd_quality_benchmark)
    live = quality_sub.add_parser(
        "live", parents=[dataset_opts], help="authorized, allowlisted live evaluation"
    )
    live.add_argument("--allowlist", type=Path, required=True)
    live.add_argument("--confirm-authorized", action="store_true")
    live.add_argument("--json", action="store_true")
    live.add_argument("--output", type=Path)
    live.set_defaults(handler=cmd_quality_live)
    show = quality_sub.add_parser("show", help="summarize a saved quality report")
    show.add_argument("report", type=Path)
    show.set_defaults(handler=cmd_quality_show)
