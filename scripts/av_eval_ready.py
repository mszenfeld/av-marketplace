#!/usr/bin/env python3
"""Select trials and verify readiness evidence without running the trials."""

import argparse
import os
import re
import sys
from html import escape
from pathlib import Path

from av_eval import parse_roots, read_object, write_document
from eval_baseline import validate as validate_baselines
from eval_contract import document, require
from eval_ready import (
    SCRIPTS,
    Evidence,
    bundle_evidence,
    changes,
    l0_evidence,
    package,
    readiness,
    rules_sha256,
    scope_document,
    unit,
    validate_index,
)
from eval_select import select
from l0_replay import git_bytes


def _terminal(text: str) -> str:
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _markdown(text: str) -> str:
    return escape(_terminal(text), quote=False).replace("|", "&#124;").replace("`", "&#96;")


def _table_row(*values: str) -> str:
    return "| " + " | ".join(map(_markdown, values)) + " |"


def _render_selection(selection: dict) -> str:
    lines = [
        "## Required trials", "",
        "| Trial | Role | Blocks | Cost unit | Reason | Paths |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    reasons = {row["path"]: row["why"] for row in selection["paths"]}
    for row in selection["requirements"]:
        blocking = "Before merge" if row["stage"] == "pr" else "Before release"
        why = " ".join(dict.fromkeys(reasons[path] for path in row["paths"]))
        if not row["blocking"]:
            blocking = "Informational"
            why = f"{why} {row['why_open']}"
        lines.append(_table_row(row["trial"], row["role"], blocking, f"{row['work_unit']} ({row['cost_metric']})",
                                why, ", ".join(row["paths"])))

    for title, entries in (
        ("Not needed", (f"{row['trial']}: {row['why']}" for row in selection["not_needed"])),
        ("No evaluator", (f"{row['path']}: {row['why']}" for row in selection["uncovered"])),
        ("No rule", selection["unknown"]),
        ("Notes", selection["notes"]),
    ):
        bullets = [f"- {_markdown(entry)}" for entry in entries]
        if bullets:
            lines.extend(("", f"### {title}", "", *bullets))

    return "\n".join(lines) + "\n"


def _action_columns(action: dict | None) -> tuple[str, str, str]:
    if action is None:
        return "—", "—", "—"

    usd, seconds = action["maximum_usd"], action["duration_s"]
    cost = f"{usd} USD" if usd is not None else action["cost_reason"]
    duration = f"{seconds['expected']} s ({seconds['low']}–{seconds['high']} s)" if seconds is not None else action["duration_reason"]
    return cost, duration, action["approval"]


def _requirement_row(row: dict) -> str:
    reason = row["reason"]
    blocks = "yes" if row["blocks"] else "no"
    if not row["blocks"]:
        why_open = row["why_open"] or "Required before release."
        reason = f"{reason}; {why_open}" if reason else why_open
    if row["waived"]:
        waivers = "; ".join(f"{metric}: {why}" for metric, why in row["waiver_reasons"].items())
        reason += f" (waived: {waivers})"
    basis = row["basis"]
    if basis and (reasons := basis.get("reasons")):
        recorded = f"evidence: {', '.join(reasons)}"
        reason = f"{reason}; {recorded}" if reason else recorded
    reason = reason or "—"
    variants = row.get("variants")
    if variants:
        reason += "; " + ", ".join(f"{mode}: {state}" for mode, state in variants.items())
    source = f"{basis['id']} ({basis['candidate_sha']}, baseline {basis['baseline_id']})" if basis else "—"
    action = row["next"] if not variants or "any" in variants else None
    return _table_row(row["id"], row["state"], blocks, reason, source, *_action_columns(action))


def _render_readiness(result: dict) -> str:
    lines = [f"## Readiness: {result['outcome']}"]
    for reason in result.get("reasons", ()):
        lines.append(f"- {_markdown(reason['source'])}: {reason['outcome']}")

    for row in result["units"]:
        if row["kind"] == "package":
            info = result["package"]
            label = f"Package {info['name']} {info['version']}"
        elif "number" in row:
            label = f"Pull request #{row['number']}: {row['title']}"
        else:
            label = "Pull request"

        lines.extend(("", f"### {_markdown(label)} — {row['outcome']}", ""))
        if row["reason"]:
            lines.append(_markdown(row["reason"]))
        lines.extend(f"- No rule: {_markdown(path)}" for path in row["unknown"])
        if targets := row["omp_quality"]["targets"]:
            details = ", ".join(f"{target}: {state}" for target, state in targets.items())
            lines.append(f"- OMP quality: {_markdown(details)}")
        if row["requirements"]:
            lines.extend((
                "", "| Requirement | State | Blocks | Reason | Basis | Maximum cost | Time | Approval |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ))
            commands, rejected = [], []
            for requirement in row["requirements"]:
                lines.append(_requirement_row(requirement))
                target = requirement["id"]
                actions = requirement.get("variant_next", {None: requirement["next"]})
                for variant, action in actions.items():
                    label = target
                    if variant not in (None, "any"):
                        label = f"{target} ({variant})"
                        reason = requirement["variant_reasons"][variant] or "—"
                        lines.append(_table_row(label, requirement["variants"][variant], "—", reason, "—",
                                                *_action_columns(action)))
                    if action is None or not (command := action["command"]):
                        continue
                    longest = max((len(run[0]) for run in re.finditer(r"`+", command)), default=0)
                    fence = "`" * max(3, longest + 1)
                    commands.extend(("", f"{_markdown(label)}:", "", fence, _terminal(command), fence))
                rejected.extend(
                    _table_row(target, item["id"], item["state"], item["reason"])
                    for item in requirement["rejected"]
                    if item["reason"] == "other_baseline" or item["state"] not in ("checked", "reused", "stale")
                )
            if rejected:
                lines.extend(("", "Rejected evidence:", "", "| Requirement | Evidence | State | Reason |",
                              "| --- | --- | --- | --- |", *rejected))
            if commands:
                lines.extend(("", "Commands:", *commands))

    if result["ignored"]:
        lines.extend(("", "### Ignored evidence", ""))
        for item in result["ignored"]:
            lines.append(f"- {_markdown(item['id'])} ({_markdown(item['target'] or '—')}): {_markdown(item['reason'])}")

    return "\n".join(lines) + "\n"


def _select(args: argparse.Namespace) -> int:
    subject = unit(args.repo, args.base, args.head)
    selection = {
        "kind": "selection", "schema_version": 1, "rules_sha256": rules_sha256(),
        "base": subject.base.sha, "merge_base": subject.merge_base.sha, "head": subject.head.sha,
        **select(changes(subject.merge_base, subject.head)),
    }
    if args.out is not None:
        write_document(args.out, selection)
    sys.stdout.write(_render_selection(selection))
    return int(bool(selection["unknown"]))


def _read_document(path: Path, kind: str) -> dict:
    obj = read_object(path, kind)
    document(obj, kind)
    return obj


def _evidence(args: argparse.Namespace) -> Evidence:
    roots = parse_roots(args.root)
    entries, runners, ignored = [], [], []
    if args.index is not None:
        index = read_object(args.index, "evidence_index")
        validate_index(index)
        entries, runners = index["entries"], index["runners"]

    baselines = read_object(args.baselines, "baseline_registry") if args.baselines is not None else None
    if args.bundle is not None:
        series, ignored = bundle_evidence(read_object(args.bundle, "bundle"), roots, baselines)
        entries.extend(series)
    elif baselines is not None:
        validate_baselines(baselines)

    l0 = l0_evidence(args.l0, SCRIPTS, repo=args.repo) if args.l0 is not None else None
    estimates = [_read_document(path, "estimate") for path in args.estimate]
    return Evidence(roots=roots, entries=entries, runners=runners, l0=l0, estimates=estimates, baselines=baselines, ignored=ignored)


def _waivers(values: list[str]) -> dict[str, str]:
    waivers = {}
    for value in values:
        metric, _, reason = value.partition("=")
        metric, reason = metric.strip(), reason.strip()
        require(metric and reason and metric not in waivers, "--waiver (expected a unique METRIC=REASON)")
        waivers[metric] = reason
    return waivers


def _check(args: argparse.Namespace) -> int:
    if args.package is None:
        require(args.head, "--head is required with --base")
        require(args.scope_out is None, "--scope-out requires --package")
        subject = unit(args.repo, args.base, args.head, _waivers(args.waiver))
        result = readiness(subject, _evidence(args), args.stage)
    else:
        require(args.head is None and not args.waiver, "--head and --waiver require --base")
        result = package(args.repo, read_object(args.package, "package"), _evidence(args), args.stage)

    report = _render_readiness(result)
    if args.scope_out is not None:
        scope = scope_document(result, started_at=None, reported_at=None)
        write_document(args.out, result, (args.scope_out, scope))
    else:
        write_document(args.out, result)
    sys.stdout.write(report)
    return int(result["outcome"] not in ("PASS", "NOT_REQUIRED"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    selection = commands.add_parser("select", help="explain the trials selected by a Git range")
    selection.set_defaults(action=_select)
    selection.add_argument("--base", required=True, metavar="REV")
    selection.add_argument("--head", required=True, metavar="REV")
    selection.add_argument("--out", type=Path, metavar="FILE")

    check = commands.add_parser("check", help="assess a Git range or release package")
    check.set_defaults(action=_check)
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("--base", metavar="REV")
    source.add_argument("--package", type=Path, metavar="FILE")
    check.add_argument("--head", metavar="REV")
    check.add_argument("--waiver", action="append", default=[], metavar="METRIC=REASON")
    check.add_argument("--stage", choices=("pr", "release"), required=True)
    check.add_argument("--root", action="append", default=[], metavar="NAME=DIR")
    check.add_argument("--l0", type=Path, metavar="DIR")
    for name in ("index", "bundle", "baselines", "scope-out"):
        check.add_argument("--" + name, type=Path, metavar="FILE")
    check.add_argument("--estimate", type=Path, action="append", default=[], metavar="FILE")
    check.add_argument("--out", type=Path, required=True, metavar="FILE")
    for command in (selection, check):
        command.add_argument("--repo", type=Path, default=SCRIPTS.parent, metavar="DIR")

    args = parser.parse_args(argv)
    try:
        top = git_bytes(args.repo, "rev-parse", "--show-toplevel")
        args.repo = Path(os.fsdecode(top.removesuffix(b"\n")))
        return args.action(args)
    except (ArithmeticError, UnicodeError, RecursionError):
        print("Invalid input value", file=sys.stderr)
    except (ValueError, OSError) as error:
        print(_terminal(str(error)), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
