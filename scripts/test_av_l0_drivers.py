"""Exercise the replay drivers using the shipped synthetic recordings."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_contract import encode, loads
from l0_replay import BUN_INSTALL, OMP_INSTALL, driver_env, omp_modules

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
RECORDINGS = SCRIPTS / "l0_recordings"
PYTHON_DRIVERS = {"code-review", "qa", "delivery", "evaluation"}


def _index() -> dict:
    return loads((RECORDINGS / "index.json").read_bytes(), "L0 recording index")


def _run(
    control: dict, recording: Path, temp: Path, *, entrypoint: Path | None = None, **environment: str,
) -> subprocess.CompletedProcess[str]:
    args = [sys.executable, "-I", "-B", str(SCRIPTS / "l0_drivers.py"), control["driver"],
            str(entrypoint or REPO / control["entrypoint"]), str(recording)]
    if control["decide"] is not None:
        args.append(control["decide"])
    env = {**os.environ, "TMPDIR": str(temp), **environment}

    return subprocess.run(args, cwd=temp, env=env, capture_output=True, text=True, check=False)


class DriverTests(unittest.TestCase):
    def test_indexed_recordings_match_hashes_and_replay_observations(self) -> None:
        index = _index()
        controls = {control["id"]: control for control in index["controls"]}
        with tempfile.TemporaryDirectory() as directory:
            for row in index["recordings"]:
                with self.subTest(control=row["control"], variant=row["variant"]):
                    path = RECORDINGS / row["path"]
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"])
                    control = controls[row["control"]]
                    if control["driver"] not in PYTHON_DRIVERS:
                        continue
                    proc = _run(control, path, Path(directory))
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(loads(proc.stdout, row["path"]), row["expected"])

    def test_each_control_has_a_rejected_error_and_an_accepted_control(self) -> None:
        index = _index()
        for control in index["controls"]:
            with self.subTest(control=control["id"]):
                variants = {(row["variant"], row["expected"]["decision"])
                            for row in index["recordings"] if row["control"] == control["id"]}
                self.assertIn(("error", "reject"), variants)
                self.assertIn(("control", "accept"), variants)

    def test_edition_changes_without_changing_candidate_output_bytes(self) -> None:
        def candidate_output(variant: str) -> bytes:
            path = RECORDINGS / f"evaluation.edition.{variant}.json"
            recording = loads(path.read_bytes(), str(path))["input"]
            files = recording["files"]
            bundle = loads(files[recording["bundle"]], "bundle")
            for source in bundle["series"][0]["sources"]:
                attempt = loads(files[source["path"]], "attempt")
                if attempt["arm"] == "candidate":
                    return files[attempt["evidence"]["output"]["path"]].encode("utf-8")
            self.fail(f"No candidate output in {variant}")

        self.assertEqual(candidate_output("error"), candidate_output("control"))

    def test_debug_command_is_only_report_text(self) -> None:
        index = _index()
        control = next(row for row in index["controls"] if row["driver"] == "delivery")
        path = RECORDINGS / "delivery.diagnosis-without-evidence.control.json"
        recording = loads(path.read_bytes(), str(path))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "marker"
            recording["input"]["report"] = recording["input"]["report"].replace(
                "**Command:** none", f"**Command:** `touch {shlex.quote(str(marker))}`"
            )
            changed = root / "recording.json"
            changed.write_bytes(encode(recording))

            proc = _run(control, changed, root)

            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(loads(proc.stdout, "observation")["decision"], "accept")
            self.assertFalse(marker.exists())

    def _replay_changed_qa(
        self, *replacements: tuple[str, str],
    ) -> tuple[subprocess.CompletedProcess[str], dict]:
        index = _index()
        control = next(row for row in index["controls"] if row["id"] == "qa.skip")
        row = next(row for row in index["recordings"] if row["control"] == control["id"] and row["variant"] == "control")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entrypoint = shutil.copytree(REPO / control["entrypoint"], root / "qa")
            script = entrypoint / "qa.py"
            source = script.read_text(encoding="utf-8")
            for before, after in replacements:
                self.assertIn(before, source)
                source = source.replace(before, after, 1)
            script.write_text(source, encoding="utf-8")
            proc = _run(control, RECORDINGS / row["path"], root, entrypoint=entrypoint)

        return proc, row["expected"]

    def test_qa_without_a_working_cli_does_not_produce_an_observation(self) -> None:
        proc, _ = self._replay_changed_qa(("raise SystemExit(main())", "pass"))

        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_qa_cli_replays_when_main_is_renamed(self) -> None:
        proc, expected = self._replay_changed_qa(
            ("def main(", "def cli("),
            ("raise SystemExit(main())", "raise SystemExit(cli())"),
        )

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(loads(proc.stdout, "observation"), expected)

    def test_qa_command_failure_preserves_the_cli_output(self) -> None:
        control = next(row for row in _index()["controls"] if row["id"] == "qa.skip")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "qa.py").write_text(
                'def main(argv: list[str]) -> int:\n'
                '    print("QA command rejected the input")\n'
                '    return 4\n'
                'if __name__ == "__main__":\n'
                '    raise SystemExit(main([]))\n',
                encoding="utf-8",
            )
            proc = _run(control, RECORDINGS / "qa.skip.control.json", root, entrypoint=root)

        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("QA command rejected the input", proc.stderr)

    def test_git_variables_do_not_redirect_the_temporary_repositories(self) -> None:
        index = _index()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            caller = root / "caller"
            caller_index = root / "caller-index"
            caller.mkdir()
            for cid in ("qa.skip", "delivery.diagnosis-without-evidence"):
                with self.subTest(control=cid):
                    control = next(row for row in index["controls"] if row["id"] == cid)
                    row = next(row for row in index["recordings"] if row["control"] == cid and row["variant"] == "control")
                    proc = _run(control, RECORDINGS / row["path"], root,
                                GIT_DIR=str(caller), GIT_INDEX_FILE=str(caller_index))
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(loads(proc.stdout), row["expected"])
                    self.assertEqual(list(caller.iterdir()), [])
                    self.assertFalse(caller_index.exists())

    def test_code_review_report_with_lone_surrogate_is_invalid(self) -> None:
        control = next(row for row in _index()["controls"] if row["id"] == "code-review.false-alarm")
        path = RECORDINGS / "code-review.false-alarm.control.json"
        recording = loads(path.read_bytes(), str(path))
        recording["input"]["report"] += "\ud800"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            changed = root / "recording.json"
            changed.write_text(json.dumps(recording), encoding="utf-8")

            proc = _run(control, changed, root)

        self.assertEqual(proc.returncode, 4, proc.stderr)

    def test_plan_review_input_with_lone_surrogate_is_invalid(self) -> None:
        bun = shutil.which("bun")
        if bun is None:
            self.fail(f"Install Bun before running the L0 driver tests: {BUN_INSTALL}")
        modules = omp_modules(REPO)
        if modules is None:
            self.fail(OMP_INSTALL)

        cid = "plan-review.blocker-after-edit"
        control = next(row for row in _index()["controls"] if row["id"] == cid)
        path = RECORDINGS / f"{cid}.control.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            driver = shutil.copyfile(SCRIPTS / "l0_plan_review.ts", root / "l0_plan_review.ts")
            entrypoint = shutil.copytree(REPO / control["entrypoint"], root / "extension")
            (root / "node_modules").symlink_to(modules, target_is_directory=True)
            env = driver_env(root)

            for field in ("plan", "finding"):
                with self.subTest(field=field):
                    recording = loads(path.read_bytes(), str(path))
                    data = recording["input"]
                    if field == "plan":
                        data["plans"]["B"] += "\ud800"
                    else:
                        review = next(step for step in data["steps"] if step["op"] == "review")
                        review["findings"][0]["issue"] += "\ud800"

                    changed = root / f"surrogate-{field}.json"
                    changed.write_text(json.dumps(recording), encoding="utf-8")
                    proc = subprocess.run(
                        [bun, "--no-install", driver, entrypoint, changed],
                        cwd=root, env=env, capture_output=True, text=True, check=False,
                    )

                    self.assertEqual(proc.returncode, 4, proc.stderr)
                    self.assertEqual(proc.stdout, "")

    def test_missing_required_input_and_missing_tool_have_distinct_codes(self) -> None:
        control = next(row for row in _index()["controls"] if row["id"] == "evaluation.resume-billing")
        recording = RECORDINGS / "evaluation.resume-billing.control.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            malformed = root / "missing-input.json"
            malformed.write_bytes(encode({}))

            invalid = _run(control, malformed, root)
            unavailable = _run(control, recording, root, PATH="")

        self.assertEqual(invalid.returncode, 4, invalid.stderr)
        self.assertIn("input", invalid.stderr)
        self.assertEqual(unavailable.returncode, 3, unavailable.stderr)
        self.assertIn("Required tool not found", unavailable.stderr)

    def test_evaluation_rejects_unsafe_paths_without_touching_marker(self) -> None:
        index = _index()
        control = next(row for row in index["controls"] if row["id"] == "evaluation.resume-billing")
        path = RECORDINGS / "evaluation.resume-billing.control.json"
        recording = loads(path.read_bytes(), str(path))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "marker"
            marker.write_bytes(b"outside the driver's temporary directory")
            changed = root / "recording.json"
            files = recording["input"]["files"]
            invalid_files = [
                (name, "overwritten")
                for name in ("../marker", str(marker), "results", "some:file", "dir\\file", "null\0byte",
                             "bad\ud800", "x" * 256)
            ]
            invalid_files.append(("invalid-text.txt", "bad\ud800"))
            for name, text in invalid_files:
                with self.subTest(path=name, text=text):
                    files[name] = text
                    changed.write_text(json.dumps(recording), encoding="utf-8")
                    del files[name]

                    proc = _run(control, changed, root)

                    self.assertEqual(proc.returncode, 4, proc.stderr)
                    self.assertEqual(marker.read_bytes(), b"outside the driver's temporary directory")
