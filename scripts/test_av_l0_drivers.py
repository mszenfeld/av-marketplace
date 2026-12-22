"""Exercise the Python replay drivers using the shipped synthetic recordings."""

import hashlib
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_contract import encode, loads

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
RECORDINGS = SCRIPTS / "l0_recordings"
PYTHON_DRIVERS = {"code-review", "qa", "delivery", "evaluation"}


def _index() -> dict:
    return loads((RECORDINGS / "index.json").read_bytes(), "L0 recording index")


def _run(control: dict, recording: Path, temp: Path) -> subprocess.CompletedProcess[str]:
    args = [sys.executable, "-I", "-B", str(SCRIPTS / "l0_drivers.py"), control["driver"],
            str(REPO / control["entrypoint"]), str(recording)]
    if control["decide"] is not None:
        args.append(control["decide"])
    env = {**os.environ, "TMPDIR": str(temp)}

    return subprocess.run(args, cwd=temp, env=env, capture_output=True, text=True, timeout=30)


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
            for name in ("../marker", str(marker), "results", "some:file", "dir\\file", "null\0byte"):
                with self.subTest(path=name):
                    files[name] = "overwritten"
                    changed.write_bytes(encode(recording))
                    del files[name]

                    proc = _run(control, changed, root)

                    self.assertEqual(proc.returncode, 4, proc.stderr)
                    self.assertEqual(marker.read_bytes(), b"outside the driver's temporary directory")
