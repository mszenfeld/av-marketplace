#!/usr/bin/env python3
"""Freeze an evaluation plan or report on local evidence without calling a model."""

import argparse
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from eval_contract import Invalid, encode, freeze, loads, require
from eval_evidence import local_path
from eval_result import build_result
from eval_views import render


def _freeze(args: argparse.Namespace) -> None:
    docs = [
        loads(getattr(args, name).read_bytes(), name)
        for name in ("catalog", "profile", "plan")
    ]
    data = encode(freeze(*docs, datetime.now(UTC).isoformat()))
    # Link only a fully written file, and never replace an existing plan.
    with tempfile.NamedTemporaryFile(dir=args.out.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, args.out)


def _write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def report(
    bundle_path: Path, profile_path: Path | None, roots: dict[str, Path], out: Path
) -> str:
    bundle = loads(bundle_path.read_bytes(), "bundle")
    profile = None
    if profile_path is not None:
        try:
            profile = loads(profile_path.read_bytes(), "profile")
        except (Invalid, OSError):
            profile = None
    result = build_result(bundle, roots, profile)
    paths = (out / "result.json", out / "report.html")
    protected = {bundle_path.resolve()}
    if profile_path:
        protected.add(profile_path.resolve())

    def protect(ref: object) -> None:
        if not isinstance(ref, dict):
            return
        try:
            protected.add(local_path(ref, roots))
        except Invalid:
            # Unknown or unsafe roots cannot be used to address a local output.
            return

    for series in bundle["series"]:
        protect(series.get("frozen_plan"))
        for source in series["sources"]:
            protect(source)
            if isinstance(source, dict):
                protect(source.get("attempt_ref"))
                if "ledger" in source:
                    protect({"root": source.get("root"), "path": source["ledger"]})
    for ref in result["evidence"].values():
        protect(ref)
    for path in paths:
        require(
            not path.is_symlink() and path.resolve() not in protected,
            "out",
            "protected_input",
        )
    if any(p.exists() for p in paths):
        require(all(p.is_file() for p in paths), "out", "occupied_output")
        previous = loads(paths[0].read_bytes(), "out")
        require(
            isinstance(previous, dict) and previous.get("kind") == "result",
            "out",
            "occupied_output",
        )
        with paths[1].open("rb") as previous_page:
            require(
                b"<title>AV Harness evaluation</title>" in previous_page.read(256),
                "out",
                "occupied_output",
            )
    out.mkdir(parents=True, exist_ok=True)
    table, html = render(result, roots, out)
    _write(paths[0], encode(result))
    _write(paths[1], html.encode("utf-8"))
    return table


def _report(args: argparse.Namespace) -> None:
    roots = {}
    for value in args.root:
        alias, _, path = value.partition("=")
        require(alias and path and alias not in roots, "root")
        roots[alias] = Path(path)
    sys.stdout.write(report(args.bundle, args.profile, roots, args.out))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    lock = commands.add_parser("freeze")
    lock.set_defaults(action=_freeze)
    for name in ("catalog", "profile", "plan", "out"):
        lock.add_argument("--" + name, type=Path, required=True)
    view = commands.add_parser("report")
    view.set_defaults(action=_report)
    view.add_argument("--bundle", type=Path, required=True)
    view.add_argument("--profile", type=Path)
    view.add_argument("--root", action="append", required=True, metavar="NAME=DIR")
    view.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        args.action(args)
    except Invalid as error:
        print(error, file=sys.stderr)
        return 2
    except OSError as error:
        print(f"File operation failed: {error.strerror}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
