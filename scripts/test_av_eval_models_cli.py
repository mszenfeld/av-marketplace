import hashlib
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import av_eval
from av_eval_report_examples import (
    ROOT_NAME, START, Series, example_bundle, example_profile, example_series, runs,
)
from eval_contract import encode, loads
from eval_result import build_result
from test_av_eval_models import definition
from test_av_eval_pilot import decision, trial


class ModelsCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / "out"
        self.definition_path = self.root / "definition.json"
        self.definition = definition()
        for stage in self.definition["stages"]:
            stage["lineup"].append({"model": "beta", "note": None})

    def models(self, *args: str, code: int = 0, error: str = "") -> str:
        self.definition_path.write_bytes(encode(self.definition))
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            outcome = av_eval.main([
                "models", "--definition", str(self.definition_path), "--out", str(self.out), *args,
            ])
        self.assertEqual(outcome, code, stderr.getvalue())
        self.assertIn(error, stderr.getvalue())
        return stdout.getvalue()

    def planned_result(self) -> Path:
        spec = Series(
            runs("++++----", 4, 600), runs("++++++++", 6, 480), work="plan",
            cases=("case-1", "case-2", "case-3", "case-4"),
        )
        profile = example_profile(spec)
        entry = example_series(self.root, "planning-series", spec, profile, START)
        result = self.root / "result.json"
        result.write_bytes(encode(build_result(example_bundle([entry]), {ROOT_NAME: self.root}, profile)))
        for model, selector in zip(self.definition["models"], ("demo-a", "demo-b"), strict=True):
            model["selectors"].append(selector)
        part = self.definition["stages"][0]["parts"][0]
        part["measures"] = {"success_rate": "Poprawne plany", "unfinished_rate": "Nieukończone próby"}
        part["series"] = [{"result": "demo", "series_id": entry["series_id"]}]
        return result

    def test_publishes_all_outputs_and_checksums(self) -> None:
        result = self.planned_result()
        parts = self.definition["stages"][0]["parts"]
        parts[0]["name"] = "Plany zmiany kodu"
        parts.append({"name": "Plany dokumentacji", "gap": None, "measures": {}, "series": []})
        stdout = self.models("--result", f"demo={result}")

        self.assertTrue(stdout.startswith(self.definition["title"] + "\n"))
        self.assertIn("Planowanie — Plany zmiany kodu", stdout)
        self.assertIn("Planowanie — Plany dokumentacji", stdout)
        comparison = loads((self.out / "comparison.json").read_bytes())
        summary = comparison["stages"][0]["parts"][0]["summary"]
        self.assertEqual(summary["best"]["subject"]["model"], "beta")
        self.assertIn(summary["best"]["text"], stdout)
        self.assertIn(summary["worst"]["text"], stdout)
        self.assertEqual(
            comparison["results"], [{"name": "demo", "sha256": hashlib.sha256(result.read_bytes()).hexdigest()}],
        )

        checksums = self.out / "report.sha256"
        artifacts = {
            path.relative_to(self.out).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.out.rglob("*") if path.is_file() and path != checksums
        }
        self.assertEqual(artifacts.keys(), {"comparison.json", "report.html", "charts/planning-1.svg"})
        self.assertCountEqual(
            checksums.read_text().splitlines(),
            [f"{checksum}  {name}" for name, checksum in artifacts.items()],
        )

    def test_non_object_evidence_returns_a_cli_error_without_writing(self) -> None:
        result = self.planned_result()
        doc = loads(result.read_bytes())
        ref = next(iter(doc["evidence"]))
        for evidence, suffix in ((None, ""), ([], ""), ({ref: None}, f"[{ref}]")):
            with self.subTest(evidence=evidence):
                result.write_bytes(encode(dict(doc, evidence=evidence)))
                self.models("--result", f"demo={result}", code=2, error=f"invalid_field: results[demo].evidence{suffix}")
                self.assertFalse(self.out.exists())

    def test_repeat_and_conflict_do_not_change_any_output(self) -> None:
        result = self.planned_result()
        args = ("--result", f"demo={result}")
        self.models(*args)
        paths = [path for path in self.out.rglob("*") if path.is_file()]
        for path in paths:
            os.utime(path, ns=(1_000_000_000, 1_000_000_000))
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

        self.models(*args)
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths})
        self.definition["title"] = "Zmienione porównanie"
        self.models(*args, code=2, error="occupied_output")
        self.assertEqual(before, {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.out.rglob("*") if path.is_file()
        })

    def test_non_directory_and_symlinked_charts_prevent_all_writes(self) -> None:
        result = self.planned_result()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        for kind in ("symlink", "file"):
            with self.subTest(kind=kind):
                self.out = self.root / kind
                self.out.mkdir()
                charts = self.out / "charts"
                if kind == "symlink":
                    charts.symlink_to(elsewhere, target_is_directory=True)
                else:
                    charts.write_bytes(b"not a directory")

                self.models("--result", f"demo={result}", code=2, error="occupied_output")
                self.assertEqual(set(self.out.iterdir()), {charts})
                self.assertEqual(list(elsewhere.iterdir()), [])
                if kind == "symlink":
                    self.assertEqual(charts.readlink(), elsewhere)
                else:
                    self.assertEqual(charts.read_bytes(), b"not a directory")

    def test_publication_keeps_the_open_charts_directory(self) -> None:
        result = self.planned_result()
        charts = self.out / "charts"
        charts.mkdir(parents=True)
        original = self.out / "original-charts"
        link = os.link

        def publish_link(
            src: str | Path, dst: str | Path, *,
            src_dir_fd: int | None = None, dst_dir_fd: int | None = None,
            follow_symlinks: bool = True,
        ) -> None:
            if Path(dst).name == "comparison.json":
                charts.rename(original)
                charts.mkdir()
            link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=follow_symlinks)

        with patch.object(os, "link", new=publish_link):
            self.models("--result", f"demo={result}")

        self.assertEqual(list(charts.iterdir()), [])
        self.assertEqual(list(original.iterdir()), [original / "planning.svg"])
        self.assertTrue((original / "planning.svg").read_bytes().startswith(b"<svg"))

    def test_conflicting_chart_prevents_all_writes(self) -> None:
        result = self.planned_result()
        for kind in ("file", "symlink"):
            with self.subTest(kind=kind):
                self.out = self.root / kind
                charts = self.out / "charts"
                charts.mkdir(parents=True)
                svg = charts / "planning.svg"
                target = self.root / "other.svg"
                if kind == "file":
                    svg.write_bytes(b"another chart")
                else:
                    svg.symlink_to(target)

                self.models("--result", f"demo={result}", code=2, error="occupied_output")
                self.assertEqual(set(self.out.iterdir()), {charts})
                self.assertEqual(set(charts.iterdir()), {svg})
                if kind == "file":
                    self.assertEqual(svg.read_bytes(), b"another chart")
                else:
                    self.assertEqual(svg.readlink(), target)
                    self.assertFalse(target.exists())

    def test_output_root_may_be_a_symlink_to_a_directory(self) -> None:
        target = self.root / "destination"
        target.mkdir()
        self.out.symlink_to(target, target_is_directory=True)
        self.models("--result", f"demo={self.planned_result()}")
        self.assertTrue((target / "charts" / "planning.svg").is_file())

    def test_output_root_cannot_be_a_file(self) -> None:
        self.out.write_bytes(b"keep me")
        self.models(code=2, error="occupied_output")
        self.assertEqual(self.out.read_bytes(), b"keep me")

    def test_comparison_must_not_replace_its_definition(self) -> None:
        self.out.mkdir()
        self.definition_path = self.out / "comparison.json"
        self.models(code=2, error="protected_input")
        self.assertEqual(set(self.out.iterdir()), {self.definition_path})
        self.assertEqual(self.definition_path.read_bytes(), encode(self.definition))

    def test_output_must_not_replace_a_series_result(self) -> None:
        self.out.mkdir()
        result = self.planned_result()
        data = result.read_bytes()
        in_out = result.rename(self.out / "comparison.json")
        self.models("--result", f"demo={in_out}", code=2, error="protected_input")
        self.assertEqual(set(self.out.iterdir()), {in_out})
        self.assertEqual(in_out.read_bytes(), data)

    def test_output_must_not_replace_pilot_inputs(self) -> None:
        pilot = {"name": "Pilot", "root": "pilot", "decisions": "decisions.json", "trials": ["trials.jsonl"]}
        self.definition["pilots"] = [pilot]
        decisions = encode([decision()])
        trials = b"\n".join(
            encode(trial(arm, model=f"demo/{model}:high", synthetic=True))
            for arm, model in (("new", "beta"), ("current", "alpha"))
        ) + b"\n"
        (self.root / "decisions.json").write_bytes(decisions)
        (self.root / "trials.jsonl").write_bytes(trials)
        for field in ("decisions", "trials"):
            with self.subTest(field=field):
                self.out = self.root / field
                self.out.mkdir()
                collision = self.out / "report.html"
                data = decisions if field == "decisions" else trials
                collision.write_bytes(data)
                pilot["decisions"] = f"{field}/report.html" if field == "decisions" else "decisions.json"
                pilot["trials"] = [f"{field}/report.html" if field == "trials" else "trials.jsonl"]

                self.models("--root", f"pilot={self.root}", code=2, error="protected_input")
                self.assertEqual(set(self.out.iterdir()), {collision})
                self.assertEqual(collision.read_bytes(), data)

    def test_definition_is_validated_before_opening_results_or_pilots(self) -> None:
        pilot = {"name": "Pilot", "root": "missing", "decisions": "absent.json", "trials": ["absent.jsonl"]}
        missing_result = f"demo={self.root / 'absent.json'}"
        self.definition["pilots"] = {}
        self.models("--result", missing_result, code=2, error="invalid_field: model_report.pilots")
        self.assertFalse(self.out.exists())

        for field in ("root", "trials"):
            with self.subTest(field=field):
                self.definition["pilots"] = [{key: value for key, value in pilot.items() if key != field}]
                self.models("--result", missing_result, code=2, error=f"missing_field: model_report.pilots[0].{field}")
                self.assertFalse(self.out.exists())

    def test_empty_inputs_produce_a_report_with_untested_models(self) -> None:
        self.models()
        comparison = loads((self.out / "comparison.json").read_bytes())
        self.assertEqual(len(comparison["overview"]), 8)
        for row in comparison["overview"]:
            ratings = {block["model"]: block["rating"] for blocks in row["cells"].values() for block in blocks}
            self.assertEqual(ratings, {"alpha": "untested", "beta": "untested"})
        self.assertIn("nie testowano", (self.out / "report.html").read_text())
        self.assertFalse((self.out / "charts").exists())

    def test_duplicate_result_names_and_missing_files_are_errors(self) -> None:
        result = f"demo={self.root / 'missing.json'}"
        self.models("--result", result, "--result", result, code=2, error="invalid_field: result")
        self.models("--result", result, code=2, error="File operation failed")
        self.assertFalse(self.out.exists())

    def test_imported_result_without_a_plan_is_rejected(self) -> None:
        (self.root / "archive.csv").write_text(
            "task,arm,rep,attempt,valid,cost_total_usd,wall_min\n"
            "fixture,old-model,1,1,True,4.5,1.5\n"
        )
        bundle = self.root / "bundle.json"
        bundle.write_bytes(encode({
            "kind": "bundle", "schema_version": 1, "synthetic": True,
            "series": [{"series_id": "imported", "sources": [{
                "adapter": "slow_bench", "consent": "local_only", "root": "archive", "path": "archive.csv",
            }]}],
        }))
        archived_report = self.root / "archive-report"
        with redirect_stdout(StringIO()):
            self.assertEqual(av_eval.main([
                "report", "--bundle", str(bundle), "--root", f"archive={self.root}", "--out", str(archived_report),
            ]), 0)
        result = archived_report / "result.json"
        imported, = loads(result.read_bytes())["series"]
        self.assertIsNone(imported["plan"])
        self.assertTrue(imported["execution"]["attempts"])
        self.definition["stages"][0]["parts"][0]["series"] = [{"result": "archive", "series_id": "imported"}]

        self.models("--result", f"archive={result}", code=2, error="missing_field: results[archive].series[0].plan")
        self.assertFalse(self.out.exists())
