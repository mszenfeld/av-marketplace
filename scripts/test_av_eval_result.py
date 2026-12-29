import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from eval_contract import freeze
from eval_result import build_result
from test_av_eval_contract import CLI, STAMP, inputs
from test_av_eval_evidence import save, trial


def _control_inputs() -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    profile["baseline"]["edition"] = plan["candidate"]["edition"] = "claude"
    plan["purpose"] = "claude_control"
    plan["rules"][0]["source"]["edition"] = "claude"
    return catalog, profile, plan


class DecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog, self.profile, self.plan = inputs()
        self.setup_series()

    def setup_series(self, outcomes: tuple = ("failure", "success")) -> None:
        self.lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        self.records = [
            trial(self.root, self.lock, arm, outcome=result)
            for arm, result in zip(("baseline", "candidate"), outcomes)
        ]
        self.series = {
            "series_id": "run",
            "git_base_sha": self.plan["git_base_sha"],
            "candidate_sha": self.plan["candidate_sha"],
            "frozen_plan": save(self.root, "lock", self.lock),
            "started_at": STAMP,
            "ended_at": "2026-01-01T00:00:10Z",
            "sources": [],
        }

    def bundle(self) -> dict:
        self.series["sources"] = [
            dict(adapter="native", consent="public", **save(self.root, str(i), r))
            for i, r in enumerate(self.records)
        ]
        return {"kind": "bundle", "schema_version": 1, "series": [self.series]}

    def result(self) -> dict:
        return build_result(self.bundle(), {"r": self.root}, self.profile)["series"][0]

    def test_change_and_zero_baseline(self) -> None:
        row = self.result()
        self.assertEqual(
            (row["verdict"], row["change"], row["release"]),
            ("PASS", "improved", "eligible"),
        )
        self.assertEqual(row["metrics"][0]["delta_pct"]["reason"], "zero_baseline")
        self.assertEqual(row["execution"]["duration_s"]["value"], 10)
        self.assertEqual(row["execution"]["attempts"][0]["attempt_verdict"], "FAIL")

    def test_negative_provenance(self) -> None:
        for reason, change in [
            ("missing_baseline", lambda: self.records.pop(0)),
            ("baseline_mismatch", lambda: self.profile.update(profile_version="2")),
            ("stale_sha", lambda: self.series.update(git_base_sha="e" * 40)),
            ("unsupported_version", lambda: self.records[1].update(schema_version=9)),
            ("missing_field", lambda: self.records[0].pop("case_version")),
            (
                "unexpected_repetition",
                lambda: self.records[1].update(repetition_id="2"),
            ),
            ("missing_repetition", lambda: self.records.pop()),
            ("stopped", lambda: self.series.update(stop_reason="budget")),
            ("evidence_missing", lambda: (self.root / "candidate-1.out").unlink()),
            (
                "model_substituted",
                lambda: self.records[1]["observed"]["roles"][0]["actual_models"][
                    0
                ].update(model="other"),
            ),
            (
                "plan_mismatch",
                lambda: self.records[1].update(started_at="2025-01-01T00:00:00Z"),
            ),
            ("plan_mismatch", lambda: self.records[1]["observed"].update(tools=[])),
        ]:
            with self.subTest(reason=reason):
                self.catalog, self.profile, self.plan = inputs()
                self.setup_series()
                change()
                result = self.result()
                self.assertIn(reason, [r["code"] for r in result["reasons"]])
                self.assertEqual(
                    (result["verdict"], result["change"], result["release"]),
                    ("INCOMPLETE", "unknown", "undetermined"),
                )

    def test_two_arm_attempt_requires_quality_baseline_id(self) -> None:
        attempt = self.records[0]
        del attempt["quality_baseline_id"]

        result = self.result()
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertIn(
            {
                "code": "missing_field",
                "field": "attempt.quality_baseline_id",
                "attempt_id": attempt["attempt_id"],
            },
            result["reasons"],
        )

    def test_no_external_profile_and_conflicting_split(self) -> None:
        bundle = self.bundle()
        result = build_result(bundle, {"r": self.root}, None)
        self.assertEqual(result["series"][0]["verdict"], "INCOMPLETE")
        self.catalog["families"][0]["split"] = self.plan["split"] = "work"
        self.plan["series_id"] = "other"
        lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        bundle["series"].append(
            dict(
                self.series,
                series_id="other",
                frozen_plan=save(self.root, "other", lock),
                sources=[],
            )
        )
        for row in build_result(bundle, {"r": self.root}, self.profile)["series"]:
            self.assertIn("split_conflict", [r["code"] for r in row["reasons"]])

    def test_split_conflict_marks_every_catalog_not_just_the_first_pair(self) -> None:
        bundle = self.bundle()
        for name, split in [("second", "work"), ("third", "holdout")]:
            self.catalog["families"][0]["split"] = self.plan["split"] = split
            self.plan["series_id"] = name
            lock = freeze(self.catalog, self.profile, self.plan, STAMP)
            bundle["series"].append(
                dict(
                    self.series,
                    series_id=name,
                    frozen_plan=save(self.root, name, lock),
                    sources=[],
                )
            )
        entries = build_result(bundle, {"r": self.root}, self.profile)["series"]
        for entry in entries:
            self.assertEqual(
                {i["field"] for i in entry["reasons"] if i["code"] == "split_conflict"},
                {"input_splits", "family_splits"},
            )

    def test_repeated_baseline_is_one_expense_and_must_keep_its_judgment(self) -> None:
        bundle = self.bundle()
        self.plan["series_id"] = "other"
        lock = freeze(self.catalog, self.profile, self.plan, STAMP)
        shared = dict(
            self.records[0], series_id="other", plan_sha256=lock["plan_sha256"]
        )
        candidate = trial(self.root, lock, name="second-candidate")
        sources = [
            dict(adapter="native", consent="public", **save(self.root, name, record))
            for name, record in [("other-base", shared), ("other-candidate", candidate)]
        ]
        bundle["series"].append(
            dict(
                self.series,
                series_id="other",
                frozen_plan=save(self.root, "other", lock),
                sources=sources,
            )
        )
        result = build_result(bundle, {"r": self.root}, self.profile)
        self.assertEqual([s["verdict"] for s in result["series"]], ["PASS", "PASS"])
        self.assertEqual([s["totals"][0]["total"] for s in result["series"]], [2, 2])
        self.assertEqual(result["totals"][0]["total"], 3)
        shared["evidence"]["judgment"] = save(
            self.root,
            "changed-grade",
            {
                "attempt_id": shared["attempt_id"],
                "output_sha256": shared["evidence"]["output"]["sha256"],
                "grader_version": "1",
                "criterion_id": "detect",
                "outcome": "success",
                "metrics": {},
            },
        )
        sources[0].update(save(self.root, "other-base", shared))
        for entry in build_result(bundle, {"r": self.root}, self.profile)["series"]:
            self.assertEqual(entry["verdict"], "INCOMPLETE")
            self.assertIn("identity_conflict", [r["code"] for r in entry["reasons"]])

    def test_missing_pair_does_not_invalidate_a_proven_attempt(self) -> None:
        self.plan["cases"][0]["repetition_ids"].append("2")
        self.setup_series()
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertEqual(
            [a["attempt_verdict"] for a in entry["execution"]["attempts"]],
            ["FAIL", "PASS"],
        )
        rate = entry["metrics"][0]["candidate"]
        self.assertEqual(
            (rate["state"], rate["n"], rate["expected"]), ("partial", 1, 2)
        )

    def test_concurrent_work_does_not_start_after_an_unsettled_charge(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "tariff", "unit": "USD", "amount": 1}
        self.setup_series()
        self.records[1]["charges"][0]["amount"] = 0
        self.records[1]["started_at"] = "2026-01-01T00:00:02Z"
        self.assertEqual(self.result()["verdict"], "PASS")
        self.records[1]["started_at"] = "2026-01-01T00:00:03Z"
        self.assertIn("after_stop", [r["code"] for r in self.result()["reasons"]])

    def test_stop_does_not_sum_independent_quota_windows(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "quota", "unit": "tokens", "amount": 3}
        self.setup_series()
        for attempt in self.records:
            (charge,) = attempt["charges"]
            attempt["charges"] = [
                dict(
                    charge,
                    basis="quota",
                    unit="tokens",
                    window=k,
                    charge_id=charge["charge_id"] + k,
                )
                for k in ("day", "week")
            ]
        reasons = {i["code"] for i in self.result()["reasons"]}
        self.assertIn("ambiguous_window", reasons)
        self.assertNotIn("cost_limit", reasons)

    def test_limit_flags_are_not_numbers_and_cannot_match_one(self) -> None:
        self.catalog["cases"][0]["limits"] = {"seconds": 1}
        self.setup_series()
        self.records[0]["observed"]["limits"] = {"seconds": True}
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIn("observed.limits", [i.get("field") for i in entry["reasons"]])

    def test_unknown_observed_settings_do_not_reach_the_report(self) -> None:
        self.records[0]["observed"]["plugins"]["review"]["session"] = "PRIVATE"
        result = self.result()
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertNotIn("PRIVATE", str(result))

    def test_threshold_equality_and_cheaper_regression(self) -> None:
        for tolerance, verdict in [(0, "FAIL"), (1, "PASS")]:
            self.plan["rules"][0]["max_regression"] = tolerance
            self.setup_series(("success", "failure"))
            self.records[0]["charges"][0]["amount"] = 8
            row = self.result()
            self.assertEqual(row["verdict"], verdict)
            self.assertEqual(row["change"], "regressed")

    def _control_series(self) -> tuple[dict, dict]:
        catalog, profile, plan = _control_inputs()
        plan["series_id"] = "control"
        lock = freeze(catalog, profile, plan, STAMP)
        sources = []
        for arm in ("baseline", "candidate"):
            name = f"control-{arm}"
            record = trial(self.root, lock, arm, name=name)
            ref = save(self.root, name, record)
            sources.append(dict(adapter="native", consent="public", **ref))

        series = dict(
            self.series,
            series_id=plan["series_id"],
            frozen_plan=save(self.root, "control-lock", lock),
            sources=sources,
        )
        return series, profile

    def test_quality_and_control_use_separate_profiles(self) -> None:
        bundle = self.bundle()
        control, control_profile = self._control_series()
        bundle["series"].append(control)

        result = build_result(
            bundle, {"r": self.root}, self.profile, control_profile=control_profile
        )

        series = {row["plan"]["purpose"]: row for row in result["series"]}
        self.assertEqual(series["omp_quality"]["verdict"], "PASS")
        self.assertEqual(series["claude_control"]["verdict"], "PASS")
        self.assertEqual(series["claude_control"]["release"], "not_applicable")

    def _control_report_command(
        self, out: Path, control_profile_path: Path
    ) -> list[str | Path]:
        bundle = self.bundle()
        control, control_profile = self._control_series()
        bundle["series"].append(control)
        bundle_path = self.root / "bundle.json"
        profile_path = self.root / "profile.json"
        save(bundle_path.parent, bundle_path.name, bundle)
        save(profile_path.parent, profile_path.name, self.profile)
        save(control_profile_path.parent, control_profile_path.name, control_profile)

        return [
            sys.executable,
            CLI,
            "report",
            "--bundle",
            bundle_path,
            "--profile",
            profile_path,
            "--control-profile",
            control_profile_path,
            "--root",
            f"r={self.root}",
            "--out",
            out,
        ]

    def test_cli_report_uses_separate_control_profile(self) -> None:
        out = self.root / "report"
        command = self._control_report_command(out, self.root / "control-profile.json")
        proc = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads((out / "result.json").read_bytes())
        verdicts = {row["series_id"]: row["verdict"] for row in result["series"]}
        self.assertEqual(verdicts, {"run": "PASS", "control": "PASS"})

    def test_cli_report_protects_control_profile_from_output(self) -> None:
        out = self.root / "report"
        out.mkdir()
        control_profile_path = out / "result.json"
        command = self._control_report_command(out, control_profile_path)
        before = control_profile_path.read_bytes()
        proc = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stderr.strip().partition(":")[0], "protected_input")
        self.assertEqual(control_profile_path.read_bytes(), before)

    def test_control_does_not_use_the_quality_profile(self) -> None:
        control, control_profile = self._control_series()
        bundle = {"kind": "bundle", "schema_version": 1, "series": [control]}

        for name, profile in (
            ("absent", None),
            ("omp", self.profile),
            ("claude", control_profile),
        ):
            with self.subTest(profile=name):
                (entry,) = build_result(bundle, {"r": self.root}, profile)["series"]
                self.assertEqual(entry["verdict"], "INCOMPLETE")
                self.assertIn("missing_baseline", [r["code"] for r in entry["reasons"]])

    def test_control_and_informational_scope(self) -> None:
        self.catalog, self.profile, self.plan = _control_inputs()
        self.catalog["cases"].append(dict(self.catalog["cases"][0], case_id="optional"))
        self.plan["cases"].append(
            dict(self.plan["cases"][0], case_id="optional", scope="informational")
        )
        self.setup_series()
        (result,) = build_result(
            self.bundle(), {"r": self.root}, None, control_profile=self.profile
        )["series"]
        self.assertEqual(
            (result["release"], result["verdict"]), ("not_applicable", "PASS")
        )
        self.assertEqual(len(result["execution"]["missing_informational"]), 2)

    def test_archive_alongside_planned_attempts_stays_diagnostic(self) -> None:
        bundle = self.bundle()
        save(
            self.root,
            "archive",
            {"agent": "be", "selector": "x", "n": 1, "k": 1, "cost_usd": 2},
        )
        self.series["sources"].append(
            {"adapter": "qa", "root": "r", "path": "archive", "consent": "public"}
        )
        (entry,) = build_result(bundle, {"r": self.root}, self.profile)["series"]
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertEqual(entry["totals"][0]["total"], 4)

    def test_malformed_evidence_does_not_hide_other_attempts(self) -> None:
        del self.records[1]["evidence"]["output"]["sha256"]
        entry = self.result()
        self.assertEqual(entry["verdict"], "INCOMPLETE")
        self.assertIn("evidence.sha256", [r.get("field") for r in entry["reasons"]])
        self.assertEqual(entry["variants"]["baseline"]["counts"]["assessed"], 1)

    def test_unknown_profile_version_is_not_a_valid_profile(self) -> None:
        bundle = self.bundle()
        (entry,) = build_result(
            bundle, {"r": self.root}, dict(self.profile, schema_version=99)
        )["series"]
        self.assertIn("unsupported_version", [r["code"] for r in entry["reasons"]])
        self.assertEqual(entry["release"], "undetermined")

    def test_bad_metric_shape_is_local_to_one_series(self) -> None:
        self.profile["metric_profiles"][self.plan["metric_profile_id"]]["metrics"][
            "ratio"
        ] = {
            "unit": "fraction",
            "category": "quality",
            "direction": "higher",
            "aggregation": "ratio",
        }
        self.setup_series()
        candidate = self.records[-1]
        candidate["observations"]["ratio"] = 1
        candidate["evidence"]["judgment"] = save(
            self.root,
            "grade",
            {
                "attempt_id": candidate["attempt_id"],
                "output_sha256": candidate["evidence"]["output"]["sha256"],
                "grader_version": "1",
                "criterion_id": "detect",
                "outcome": "success",
                "metrics": {"ratio": 1},
            },
        )
        entry = self.result()
        self.assertIn("invalid_metric", [issue["code"] for issue in entry["reasons"]])
        self.assertEqual(entry["verdict"], "INCOMPLETE")

    def test_cost_stop_and_duplicate_import(self) -> None:
        self.plan["stop"]["cost"] = {"basis": "tariff", "unit": "USD", "amount": 1}
        self.setup_series()
        self.records.append(deepcopy(self.records[-1]))
        row = self.result()
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertEqual(row["totals"][0]["total"], 2)
        self.assertEqual(len(row["execution"]["attempts"]), 2)
