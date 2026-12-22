#!/usr/bin/env python3
"""Replay synthetic or explicitly supplied L0 recordings against one tree."""

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
QA_CONFIG = '''version = 1
[env.targets]
backend = "http://localhost:8000"
[qa]
fix = "approve"
'''


class InvalidRecording(ValueError):
    """The recording cannot be passed to the code under test."""


def _required(data: dict, key: str, kind: type[T]) -> T:
    value = data.get(key)
    if not isinstance(value, kind):
        raise InvalidRecording(f"Recording field {key!r} must be {kind.__name__}.")
    if isinstance(value, str) and _SURROGATE.search(value):
        raise InvalidRecording(f"Recording field {key!r} must be valid UTF-8.")
    return value


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _run(*args: str | Path, cwd: Path) -> str:
    return subprocess.run(args, cwd=cwd, capture_output=True, encoding="utf-8", check=True).stdout


def _repo(root: Path) -> Path:
    repo = root / "repo"
    _write(repo / "src/app.py", "name = 'items'\n")
    _run("git", "init", "-q", cwd=repo)
    _run("git", "add", "src/app.py", cwd=repo)
    _run("git", "-c", "user.name=L0", "-c", "user.email=l0@example.invalid", "commit", "-qm", "Initial", cwd=repo)
    return repo


def _observation(accept: bool, state: dict, visible: dict) -> dict:
    return {"decision": "accept" if accept else "reject", "state": state, "visible": visible}


def _review(root: Path, entrypoint: Path, data: dict) -> dict:
    report = _required(data, "report", str)
    challenger = _required(data, "challenger", str)
    references = _required(data, "references", list)
    clean = _required(data, "clean", bool)
    for reference in references:
        if not isinstance(reference, dict):
            raise InvalidRecording("Each reference must be an object.")
        _required(reference, "id", str)
        _required(reference, "location", str)

    count_line = re.search(r"^Findings: (?:(\d+) \(|none\b)", report, re.MULTILINE)
    if count_line is None:
        raise ValueError("Report does not state a findings count.")
    count = int(count_line[1] or 0)

    path = _write(root / "review.md", report)
    reported_ids = _run("bash", entrypoint / "extract-issue-ids.sh", path, cwd=root).splitlines()
    extracted = set(reported_ids)
    locations = set()
    for block in re.split(r"(?=^#{2,3}[ \t]+)", report, flags=re.MULTILINE):
        heading = re.match(r"^### \[[A-Z]+\] ([A-Z]+-\d+):", block)
        if heading and heading[1] in extracted:
            location = re.search(r"^\*\*Location:\*\*[ \t]*(.+)$", block, re.MULTILINE)
            if location:
                locations.add(location[1].strip().removeprefix("`").removesuffix("`"))

    missing = [reference["id"] for reference in references if reference["location"] not in locations]
    dispositions = {
        match[1]: match[2].strip()
        for match in re.finditer(
            r"^- \[([^\]\n]+)\] (confirmed|downgraded:[^\n]+|false-positive)[ \t]*$",
            challenger, re.MULTILINE,
        )
    }
    accept = not missing and not (clean and reported_ids) and count == len(reported_ids)
    return _observation(accept, {"dispositions": dispositions, "missing": missing},
                        {"count": count, "reported_ids": reported_ids})


def _summary_value(summary: str, pattern: str) -> str:
    match = re.search(pattern, summary, re.MULTILINE)
    if match is None:
        raise ValueError(f"QA summary does not match {pattern!r}.")
    return match[1]


def _qa(root: Path, entrypoint: Path, data: dict) -> dict:
    plan_text = _required(data, "plan", str)
    answer_text = _required(data, "answer", str)
    repo = _repo(root)
    _write(repo / ".git/info/exclude", ".av/local.toml\n")
    _write(repo / ".av/config.toml", QA_CONFIG)
    plan = _write(repo / "docs/testing/plans/2026-01-01-l0-test-plan.md", plan_text)
    answer = _write(root / "answer.md", answer_text)
    issues = _write(root / "issues.json", "[]\n")

    # This process is dedicated to one recording. Load the tested CLI once and
    # keep the command sequence intact without restarting Python for each step.
    os.environ.update(TMPDIR=str(root), XDG_STATE_HOME=str(root / "state"), XDG_CONFIG_HOME=str(root / "config"))
    tempfile.tempdir = str(root)  # TemporaryDirectory already cached the previous TMPDIR.
    sys.path.insert(0, str(entrypoint))
    script = entrypoint / "qa.py"
    spec = importlib.util.spec_from_file_location("qa", script)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load the QA CLI from {script}.")
    qa = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = qa

    def cli(*args: str | Path) -> str:
        argv = [os.fspath(arg) for arg in (*args, "--repo", repo)]
        stdout = StringIO()
        with redirect_stdout(stdout):
            try:
                status = qa.main(argv)
            except SystemExit as error:
                if isinstance(error.code, str):
                    print(error.code, file=sys.stderr)
                status = error.code if isinstance(error.code, int) else int(error.code is not None)

        output = stdout.getvalue()
        if status:
            raise subprocess.CalledProcessError(status, [str(script), *argv], stderr=output)

        return output

    with chdir(repo):
        try:
            spec.loader.exec_module(qa)
        except SystemExit as error:
            raise RuntimeError(f"QA CLI exited during import: {error}") from error

        config = json.loads(cli("config"))
        cli("trust", "accept", config["trust_hash"])
        run = json.loads(cli("run", "start", plan))
        run_args = ("--run", run["run"])
        cli("users", "provision", *run_args)
        dispatch = json.loads(cli("dispatch", *run_args, "tester", "--section", "BE", "--phase", "baseline"))
        ingest = json.loads(cli("ingest", *run_args, "--dispatch", dispatch["dispatch"], answer))
        cli("report", *run_args, "--issues", issues)
        summary = cli("summary", *run_args)
        state = json.loads((repo / run["sidecar"]).read_bytes())
        report = (repo / run["report"]).read_text(encoding="utf-8")
        cli("run", "end", *run_args)

    verdicts = ingest["verdicts"]
    scenarios = {
        sid: label for label, sid in re.findall(
            r"^### (Pass|Fail|Skip|Need info): (BE-\d+):", report, re.MULTILINE,
        )
    }
    return _observation(bool(verdicts) and all(v == "pass" for v in verdicts.values()),
                        {"verdicts": verdicts, "reasons": state["scenario_reason"]},
                        {"result": _summary_value(summary, r"^\*\*Result:\*\* (.+)$"),
                         "confidence": _summary_value(summary, r"^- Confidence: (high|low)\b"),
                         "scenarios": scenarios})


def _delivery(root: Path, entrypoint: Path, data: dict) -> dict:
    report = _required(data, "report", str)
    repo = _repo(root)
    title = _write(root / "title.txt", "L0 debug replay\n")
    script = (sys.executable, "-B", entrypoint / "debug_report.py")
    start = json.loads(_run(*script, "start", repo, "--scope", "analysis", "--title-file", title, cwd=root))
    path = (repo / start["report"]).resolve()
    if not path.is_relative_to(repo):
        raise ValueError("Debug start returned a report path outside the temporary repository.")

    path.write_text(report, encoding="utf-8")
    result = json.loads(_run(*script, "check", repo, path, cwd=root))
    problems = result["problems"]
    flagged = sorted({item for problem in problems for item in re.findall(r"\b[EH]\d+\b", problem)})
    return _observation(not problems, {"outcome": result["outcome"]}, {"flagged": flagged})


def _evaluation_paths(root: Path, files: dict) -> dict[Path, str]:
    paths: dict[Path, str] = {}
    for name in files:
        if _SURROGATE.search(name):
            raise InvalidRecording("Evaluation file names must be valid UTF-8.")
        text = _required(files, name, str)

        path = Path(name)
        if path.is_absolute() or ".." in path.parts or any(char in name for char in ":\\\0"):
            raise InvalidRecording("Evaluation file path must stay inside the temporary directory.")
        target = (root / path).resolve()
        if target == root or not target.is_relative_to(root) or target in paths:
            raise InvalidRecording("Evaluation file paths must name distinct files inside the temporary directory.")
        paths[target] = text

    if any(parent in paths for path in paths for parent in path.parents):
        raise InvalidRecording("An evaluation file path cannot also be a directory.")
    return paths


def _evaluation(root: Path, entrypoint: Path, data: dict, decide: str) -> dict:
    files = _required(data, "files", dict)
    bundle_name = _required(data, "bundle", str)
    profile_name = data.get("profile")
    if (bundle_name not in files or "profile" not in data
            or (profile_name is not None and (not isinstance(profile_name, str) or profile_name not in files))):
        raise InvalidRecording("Bundle and any non-null profile must name files in the recording.")
    for path, text in _evaluation_paths(root, files).items():
        try:
            _write(path, text)
        except OSError as error:
            raise InvalidRecording(f"Cannot write an evaluation recording file: {error.strerror}.") from error

    # The runner starts this driver in isolated mode; only these imports use the tree under test.
    sys.path.insert(0, str(entrypoint))
    contract = importlib.import_module("eval_contract")
    evaluator = importlib.import_module("eval_result")
    bundle = contract.loads((root / bundle_name).read_bytes(), "bundle")
    profile = None if profile_name is None else contract.loads((root / profile_name).read_bytes(), "profile")
    result = evaluator.build_result(bundle, {"r": root}, profile)
    series = result["series"][0]
    attempts = series["execution"]["attempts"]
    rows = [row for row in attempts if row["arm"] == "candidate"] or attempts
    reasons = {reason["code"] for reason in series["reasons"]}
    state = {
        "verdict": series["verdict"], "release": series["release"], "attempts": len(attempts),
        "editions": sorted({row["observed"]["edition"] for row in rows if row["observed"].get("edition")}),
        "model_status": [row["model_status"] for row in rows],
        "execution": [result["evidence"][row["evidence"]["execution"]]["path"] for row in rows],
    }
    visible = {"reasons": sorted(reasons), "cost": [
        f"{item['basis']} {item['unit']} {item['total']}" for item in series["totals"]
    ]}
    accept = (series["verdict"] == "PASS" if decide == "verdict"
              else not reasons.intersection({"identity_conflict", "evidence_reused"}))
    return _observation(accept, state, visible)


def main(argv: list[str] | None = None) -> int:
    drivers = {"code-review": _review, "qa": _qa, "delivery": _delivery}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", choices=(*drivers, "evaluation"))
    parser.add_argument("entrypoint", type=Path)
    parser.add_argument("recording", type=Path)
    parser.add_argument("decide", choices=("verdict", "billing"), nargs="?")
    args = parser.parse_args(argv)
    if (args.driver == "evaluation") != (args.decide is not None):
        parser.error("The evaluation driver requires a decision rule; the other drivers do not take one.")
    for tool in ("git", "bash"):
        if shutil.which(tool) is None:
            print(f"Required tool not found: {tool}", file=sys.stderr)
            return 3

    try:
        recording = json.loads(args.recording.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"Cannot load recording: {error}", file=sys.stderr)
        return 4
    try:
        if not isinstance(recording, dict):
            raise InvalidRecording("Recording must be an object.")
        data = _required(recording, "input", dict)
        entrypoint = args.entrypoint.resolve()
        # Git subprocesses must not inherit the caller's repository, index, or config.
        for key in tuple(os.environ):
            if key.startswith("GIT_"):
                del os.environ[key]
        os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            if args.driver == "evaluation":
                observation = _evaluation(root, entrypoint, data, args.decide)
            else:
                observation = drivers[args.driver](root, entrypoint, data)
    except InvalidRecording as error:
        print(error, file=sys.stderr)
        return 4
    except subprocess.CalledProcessError as error:
        print(error.stderr or str(error), file=sys.stderr)
        return 1

    print(json.dumps(observation, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
