import tempfile
import unittest
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from eval_assess import assess
from eval_contract import encode, freeze, loads
from eval_result import build_result
from test_av_eval_contract import (
    STAMP,
    experiment_comparison_inputs,
    inputs,
    role_comparison_inputs,
)
from test_av_eval_evidence import save, trial
from test_av_eval_experiment import NEON, OPUS


class AssessmentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.catalog, self.profile, self.plan = inputs()
        self.metrics = self.profile["metric_profiles"]["quality"]["metrics"]
        self.plan["cases"][0]["repetition_ids"] = ["1", "2"]

    def metric(
        self,
        name: str,
        category: str,
        direction: str,
        unit: str,
        threshold: int | None = None,
        *,
        scope: str = "informational",
        **options: str,
    ) -> None:
        self.metrics[name] = dict(
            category=category, direction=direction, unit=unit, **options
        )
        if threshold is not None:
            self.plan["rules"].append(
                {
                    "metric": name,
                    "direction": direction,
                    "unit": unit,
                    "scope": scope,
                    "max_regression": threshold,
                    "source": self.plan["rules"][0]["source"],
                }
            )

    def lock(self) -> dict:
        return freeze(self.catalog, self.profile, self.plan, STAMP)

    def attempt(
        self,
        frozen: dict,
        arm: str,
        rep: str,
        outcome: str = "success",
        *,
        attempt_id: str = "",
        case_index: int = 0,
        amount: int = 2,
        **changes: object,
    ) -> dict:
        case = frozen["cases"][case_index]
        record = trial(
            self.root,
            dict(frozen, cases=[case]),
            arm,
            rep,
            outcome,
            attempt_id or f"{arm}-{case['case_id']}-{rep}",
        )
        record["case_id"] = case["case_id"]
        record["charges"][0].update(amount=amount, tariff_version="v1")
        if not record["observed"]["uses_model"]:
            record.update(usage=None, charges=[])
        return dict(record, **changes)

    def pairings(
        self, frozen: dict, baseline: str = "sf", candidate: str = "ss"
    ) -> list[dict]:
        return [
            self.attempt(
                frozen, arm, str(rep), "success" if outcome == "s" else "failure"
            )
            for arm, outcomes in (("baseline", baseline), ("candidate", candidate))
            for rep, outcome in enumerate(outcomes, 1)
        ]

    def result(
        self,
        frozen: dict,
        records: list[dict],
        *,
        extra_sources: Sequence[dict] = (),
        **execution: str | None,
    ) -> dict:
        for record in records:
            if record["observations"] and (ref := record["evidence"].get("judgment")):
                grade = loads((self.root / ref["path"]).read_bytes())
                record["evidence"]["judgment"] = save(
                    self.root,
                    ref["path"],
                    dict(grade, metrics=record["observations"]),
                )

        series = (
            {key: frozen[key] for key in ("series_id", "git_base_sha", "candidate_sha")}
            | {
                "frozen_plan": save(self.root, "frozen", frozen),
                "started_at": STAMP,
                "ended_at": "2026-01-01T00:00:10Z",
                "sources": [
                    dict(
                        adapter="native",
                        consent="public",
                        **save(self.root, f"source-{i}", r),
                    )
                    for i, r in enumerate(records)
                ],
            }
            | execution
        )
        series["sources"].extend(extra_sources)
        control = frozen["purpose"] == "claude_control"
        return build_result(
            {"kind": "bundle", "schema_version": 1, "series": [series], "synthetic": True},
            {"r": self.root},
            None if control else self.profile,
            control_profile=self.profile if control else None,
        )["series"][0]

    def no_model(self) -> None:
        self.plan["variable"] = {"kind": "plugin", "name": "review"}
        self.plan["candidate"]["plugins"]["review"]["version"] = "2"
        for arm in (self.plan["candidate"], self.profile["baseline"]):
            arm.update(uses_model=False, roles=[])

    def test_work_kind_uses_its_own_cost_denominator(self) -> None:
        for work_unit, metric, baseline_cost in (
            ("review", "cost_per_unit", 2),
            ("decision", "cost_per_success", 4),
            ("plan", "cost_per_success", 4),
            ("plan_review", "cost_per_unit", 2),
            ("card", "cost_per_success", 4),
            ("scenario", "cost_per_success", 4),
            ("diagnosis", "cost_per_success", 4),
            ("control", "cost_per_unit", 2),
            ("other-work", "cost_per_unit", 2),
        ):
            with self.subTest(work_unit=work_unit):
                self.profile["metric_profiles"]["quality"]["work_unit"] = work_unit
                frozen = self.lock()
                answer = assess(self.result(frozen, self.pairings(frozen)))
                self.assertEqual(answer["work_unit"], work_unit)
                self.assertEqual(
                    answer["kind"],
                    "unknown" if work_unit == "other-work" else work_unit,
                )
                cost = answer["cost"]
                self.assertEqual(cost["metric"], metric)
                self.assertEqual(cost["values"]["baseline"]["value"], baseline_cost)
                self.assertEqual(cost["values"]["candidate"]["value"], 2)
                self.assertEqual(cost["totals"], {"baseline": 4, "candidate": 4})

    def test_archive_has_diagnostic_cost_but_no_comparison(self) -> None:
        source = save(
            self.root,
            "old.jsonl",
            {
                "selector": "model",
                "n": 1,
                "k": 1,
                "agent": "fe",
                "cost_usd": 4,
            },
        )
        bundle = {
            "kind": "bundle",
            "schema_version": 1,
            "series": [
                {
                    "series_id": "old",
                    "sources": [dict(source, adapter="qa", consent="public")],
                }
            ],
        }
        (row,) = build_result(bundle, {"r": self.root}, None)["series"]
        report = assess(row)
        self.assertEqual(
            (report["kind"], report["status"], report["blocker"]),
            ("scenario", "no_data", "not_comparable"),
        )
        self.assertEqual(report["gap"]["group"], "unplanned")
        self.assertEqual((report["sample"]["cases"], report["sample"]["pairs"]), (1, 1))
        self.assertEqual(report["cost"]["totals"], {"model": 4})
        self.assertEqual(
            report["subject"],
            {"type": "series", "name": "old", "before": None, "after": None},
        )
        self.assertIsNone(report["date"])
        calls = row["execution"]["attempts"]
        calls.append(dict(calls[0], adapter="review", arm="older"))
        self.assertEqual(assess(row)["kind"], "unknown")

    def test_unlinked_archive_arm_is_partial_in_a_planned_series(self) -> None:
        source = save(
            self.root,
            "old.jsonl",
            {
                "selector": "model",
                "n": 1,
                "k": 1,
                "agent": "fe",
                "cost_usd": 4,
            },
        )
        frozen = self.lock()
        entry = self.result(
            frozen,
            self.pairings(frozen),
            extra_sources=(dict(source, adapter="qa", consent="public"),),
        )
        answer = assess(entry)

        self.assertEqual(answer["blocker"], "not_comparable")
        self.assertEqual(
            answer["sample"]["assessed"], {"baseline": 2, "candidate": 2, "model": 0}
        )
        cost = answer["cost"]
        self.assertEqual(cost["values"]["model"]["value"], 4)
        self.assertEqual(cost["totals"]["model"], 4)
        self.assertEqual(
            cost["partial"], dict.fromkeys(cost["values"], False) | {"model": True}
        )

    def test_threshold_is_two_sided_and_inclusive(self) -> None:
        for threshold, before, after, status, delta in (
            (0.5, "sf", "ss", "same", 0.5),
            (0.5, "ss", "sf", "same", -0.5),
            (0.25, "sf", "ss", "better", 0.5),
            (0.25, "ss", "sf", "worse", -0.5),
        ):
            with self.subTest(threshold=threshold, before=before, after=after):
                self.plan["rules"][0]["max_regression"] = threshold
                frozen = self.lock()
                answer = assess(
                    self.result(frozen, self.pairings(frozen, before, after))
                )
                (row,) = answer["quality"]["metrics"]
                self.assertEqual(
                    (row["status"], row["delta"], answer["quality"]["status"]),
                    (status, delta, status),
                )
                self.assertEqual(answer["cost"]["status"], "unassessed")
                self.assertEqual(answer["cost"]["delta"], 0)

    def test_quality_category_lower_direction_and_informational_thresholds(
        self,
    ) -> None:
        self.metric("false_alarms", "quality", "lower", "count", 1, aggregation="sum")
        self.metric("notes", "quality", "neutral", "count", 0, aggregation="sum")
        self.metric("wall", "time", "higher", "s", 0, aggregation="sum")
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records:
            candidate = record["arm"] == "candidate"
            record["observations"] = {
                "false_alarms": 2 if candidate else 0,
                "notes": 1,
                "wall": 4,
            }
        entry = self.result(frozen, records)
        answer = assess(entry)
        self.assertEqual(answer["quality"]["status"], "mixed")
        self.assertEqual(
            {r["metric"]: r["status"] for r in answer["quality"]["metrics"]},
            {"success_rate": "better", "false_alarms": "worse", "notes": "unassessed"},
        )
        alarm = next(
            r for r in answer["quality"]["metrics"] if r["metric"] == "false_alarms"
        )
        self.assertEqual(
            (alarm["threshold"], alarm["scope"], alarm["delta"]),
            (1, "informational", 4),
        )

    def test_whole_number_percent_is_stable_after_json_round_trip(self) -> None:
        self.metric(
            "confirmed_findings", "quality", "higher", "count", 0, aggregation="sum"
        )
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ss")
        for record, findings in zip(records, (1, 2, 2, 2), strict=True):
            record["observations"]["confirmed_findings"] = findings
        entry = self.result(frozen, records)
        persisted = loads(encode(entry))
        assert isinstance(persisted, dict)

        answer = assess(entry)
        findings = next(
            row
            for row in answer["quality"]["metrics"]
            if row["metric"] == "confirmed_findings"
        )
        self.assertEqual(
            findings["delta_pct"], Decimal("33.33333333333333333333333333")
        )
        self.assertEqual(assess(persisted), answer)

    def test_single_pair_comparison_guard_is_only_for_model_arms(self) -> None:
        self.plan["cases"][0]["repetition_ids"] = ["1"]
        frozen = self.lock()
        answer = assess(self.result(frozen, self.pairings(frozen, "f", "s")))
        self.assertEqual(
            (answer["status"], answer["blocker"], answer["quality"]["status"]),
            ("ok", "sample_too_small", "not_comparable"),
        )
        self.assertEqual(
            answer["subject"],
            {"type": "role", "name": "reviewer", "before": "a", "after": "b"},
        )
        self.no_model()
        frozen = self.lock()
        answer = assess(self.result(frozen, self.pairings(frozen, "f", "s")))
        self.assertIsNone(answer["blocker"])
        self.assertEqual(answer["quality"]["status"], "better")
        self.assertEqual(
            (answer["cost"]["status"], answer["cost"]["reason"]),
            ("not_applicable", "no_model"),
        )
        self.assertEqual(
            answer["subject"],
            {"type": "plugin", "name": "review", "before": "1", "after": "2"},
        )

    def test_role_comparison_names_both_model_and_reasoning(self) -> None:
        self.catalog, self.profile, self.plan = role_comparison_inputs()
        frozen = self.lock()
        answer = assess(self.result(frozen, []))
        self.assertEqual(answer["subject"], {
            "type": "role",
            "name": "plan",
            "before": f"{OPUS} max",
            "after": f"{NEON} xhigh",
        })

    def test_harness_assessment_names_both_versions(self) -> None:
        self.catalog, self.profile, self.plan = experiment_comparison_inputs("harness")
        answer = assess(self.result(self.lock(), []))
        self.assertEqual(answer["subject"], {
            "type": "harness",
            "name": "omp",
            "before": "19.4.0",
            "after": "19.5.0",
        })

    def test_configuration_assessment_does_not_attribute_result_to_one_role(self) -> None:
        self.catalog, self.profile, self.plan = experiment_comparison_inputs("configuration")
        answer = assess(self.result(self.lock(), []))
        self.assertEqual(answer["subject"], {
            "type": "configuration", "name": "roles", "before": None, "after": None,
        })

    def test_frozen_scope_determines_preliminary_status(self) -> None:
        for level, split, preliminary in (
            ("L1", "holdout", True),
            ("L2", "work", True),
            ("L2", "holdout", False),
        ):
            with self.subTest(level=level, split=split):
                self.plan.update(level=level, split=split)
                self.catalog["families"][0]["split"] = split
                frozen = self.lock()
                answer = assess(self.result(frozen, self.pairings(frozen)))
                self.assertEqual(answer["preliminary"], preliminary)

    def test_claude_control_identity_and_date_fallback(self) -> None:
        self.profile["baseline"]["edition"] = self.plan["candidate"]["edition"] = (
            "claude"
        )
        self.plan["rules"][0]["source"]["edition"] = "claude"
        self.plan["purpose"] = "claude_control"
        frozen = self.lock()
        ended_at = "2026-01-01T00:00:11Z"
        entry = self.result(frozen, self.pairings(frozen), ended_at=ended_at)
        answer = assess(entry)

        self.assertEqual(answer["status"], "ok")
        self.assertTrue(answer["control"])
        self.assertEqual(answer["release"], "not_applicable")
        self.assertEqual(answer["series_id"], "run")
        self.assertEqual(answer["baseline_id"], "approved")
        self.assertEqual(answer["candidate_id"], "new")
        self.assertEqual(answer["candidate_sha"], "b" * 40)
        self.assertEqual(answer["date"], ended_at)

        without_end = self.result(frozen, self.pairings(frozen), ended_at=None)
        self.assertEqual(assess(without_end)["date"], STAMP)

    def test_tariff_comparison_requires_one_known_version(self) -> None:
        frozen = self.lock()
        for version, reason in (("v2", "tariff_mismatch"), (None, "tariff_unknown")):
            with self.subTest(version=version):
                records = self.pairings(frozen)
                charge = records[-1]["charges"][0]
                if version is None:
                    del charge["tariff_version"]
                else:
                    charge["tariff_version"] = version
                row = assess(self.result(frozen, records))["cost"]
                self.assertEqual(
                    (row["status"], row["reason"], row["delta"], row["delta_pct"]),
                    ("not_comparable", reason, None, None),
                )
                self.assertEqual(row["values"]["candidate"]["value"], 2)

    def test_work_cost_ignores_judging_charges(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records:
            record["charges"].append(
                dict(
                    record["charges"][0],
                    charge_id=record["attempt_id"] + "-judge",
                    scope="judging",
                    window="judging",
                    tariff_version="judge-v2",
                    amount=5,
                )
            )

        cost = assess(self.result(frozen, records))["cost"]
        self.assertEqual(cost["delta"], 0)
        self.assertEqual(cost["totals"], {"baseline": 4, "candidate": 4})

    def test_zero_baseline_leaves_absolute_delta_and_no_percent(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen, "ff")
        for record in records[:2]:
            record["charges"][0]["amount"] = 0
        answer = assess(self.result(frozen, records))
        for row, delta in ((answer["cost"], 2), (answer["quality"]["metrics"][0], 1)):
            self.assertEqual(
                (row["delta"], row["delta_pct"], row["pct_reason"]),
                (delta, None, "zero_baseline"),
            )

    def test_cost_per_success_keeps_total_for_arm_without_successes(self) -> None:
        self.profile["metric_profiles"]["quality"]["work_unit"] = "card"
        frozen = self.lock()
        cost = assess(self.result(frozen, self.pairings(frozen, "ss", "ff")))["cost"]
        self.assertEqual(
            (cost["status"], cost["reason"], cost["delta"]),
            ("no_successes", "no_successes", None),
        )
        self.assertEqual(cost["values"]["candidate"]["reason"], "no_successes")
        self.assertEqual(cost["totals"]["candidate"], 4)

    def test_missing_cost_and_time_do_not_change_quality(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records[2:]:
            record.update(charges=[], visible_at=None)
        answer = assess(self.result(frozen, records))
        self.assertEqual(answer["quality"]["status"], "better")
        for field in ("cost", "time"):
            row = answer[field]
            self.assertEqual(
                (row["status"], row["reason"], row["delta"]),
                ("missing", "missing_" + field, None),
            )

    def test_cost_profile_basis_precedence_and_no_rule_transfer(self) -> None:
        self.metric("cost", "cost", "lower", "USD", 5, basis="quota")
        self.metric("cost_per_success", "cost", "lower", "EUR/unit", basis="paid")
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records:
            record["charges"].append(
                dict(
                    record["charges"][0],
                    charge_id=record["attempt_id"] + "-paid",
                    basis="paid",
                    unit="EUR",
                    amount=3,
                )
            )
        row = assess(self.result(frozen, records))["cost"]
        self.assertEqual(
            (row["basis"], row["unit"], row["threshold"], row["delta"]),
            ("paid", "EUR", None, 0),
        )
        self.assertEqual(row["values"]["candidate"]["value"], 3)

    def test_tariff_precedes_paid_without_a_cost_metric_in_the_profile(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records:
            record["charges"].insert(
                0,
                dict(
                    record["charges"][0],
                    charge_id=record["attempt_id"] + "-paid",
                    basis="paid",
                    unit="EUR",
                    amount=3,
                ),
            )

        cost = assess(self.result(frozen, records))["cost"]
        self.assertEqual(
            (cost["basis"], cost["unit"], cost["delta"]), ("tariff", "USD", 0)
        )
        self.assertEqual(cost["values"]["baseline"]["value"], 2)
        self.assertEqual(cost["totals"], {"baseline": 4, "candidate": 4})

    def test_quota_windows_are_not_combined(self) -> None:
        self.metric("cost_per_unit", "cost", "lower", "USD", basis="quota")
        frozen = self.lock()
        records = self.pairings(frozen)
        for i, record in enumerate(records):
            record["charges"][0].update(
                basis="quota", window="second" if i == 3 else "first"
            )
        cost = assess(self.result(frozen, records))["cost"]
        self.assertEqual(
            (cost["status"], cost["reason"], cost["delta"]),
            ("missing", "ambiguous_window", None),
        )
        self.assertEqual(cost["totals"], {"baseline": 4})

    def test_shorter_wait_with_timeout_and_retry_is_not_faster(self) -> None:
        self.metric("wait_s", "time", "lower", "s", 0)
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ss")
        for record in records[:2]:
            record["visible_at"] = "2026-01-01T00:00:09Z"
        failed = records[2]
        failed.update(execution_status="timeout", visible_at=None)
        del failed["evidence"]["judgment"], failed["evidence"]["output"]
        records.append(
            self.attempt(
                frozen,
                "candidate",
                "1",
                attempt_id="retry",
                retry_of=failed["attempt_id"],
                started_at="2026-01-01T00:00:03Z",
                ended_at="2026-01-01T00:00:05Z",
                visible_at="2026-01-01T00:00:06Z",
            )
        )
        answer = assess(self.result(frozen, records))
        row = answer["time"]
        self.assertEqual(row["values"]["candidate"]["value"], 4)
        self.assertEqual(
            (row["delta"], row["status"], row["reason"]),
            (-4, "not_faster", "more_unfinished"),
        )
        self.assertEqual(
            answer["reliability"]["arms"]["candidate"],
            {"attempts": 3, "unfinished": 1, "timeouts": 1, "retries": 1},
        )
        self.assertTrue(answer["reliability"]["worse"])
        self.assertFalse(row["partial"]["candidate"])
        self.assertEqual(answer["quality"]["status"], "same")

    def test_shorter_wait_without_a_success_is_not_faster(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ff")
        for record in records[:2]:
            record["visible_at"] = "2026-01-01T00:00:05Z"
        row = assess(self.result(frozen, records))["time"]
        self.assertEqual(
            (row["delta"], row["status"], row["reason"]),
            (-1, "not_faster", "no_successes"),
        )

    def add_case(
        self, case_id: str, scope: str = "required", *, group: str = "cases"
    ) -> None:
        case = dict(self.catalog["cases"][0], case_id=case_id, family_id=case_id)
        self.catalog["cases"].append(case)
        split = self.plan["split"] if group == "cases" else "calibration"
        if group == "calibration":
            case["input_sha256"] = "1" * 64
        self.catalog["families"].append({"family_id": case_id, "split": split})
        self.plan.setdefault(group, []).append(
            {
                "case_id": case_id,
                "case_version": "1",
                "repetition_ids": ["1", "2"],
                "scope": scope,
            }
        )

    def test_improved_mean_can_hide_a_regressed_case(self) -> None:
        self.add_case("second")
        self.add_case("third")
        self.add_case("already-failing")
        self.add_case("informational", "informational")
        self.catalog["cases"][0]["expected"] = "private expected text"
        self.catalog["cases"][0]["does_not_prove"] = "private limitation text"
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "sf")
        records.extend(
            self.attempt(frozen, arm, rep, outcome, case_index=index)
            for index in (1, 2)
            for rep in ("1", "2")
            for arm, outcome in (("baseline", "failure"), ("candidate", "success"))
        )
        for index, last_baseline_outcome in ((3, "failure"), (4, "success")):
            records.extend(
                [
                    self.attempt(frozen, "baseline", "1", case_index=index),
                    self.attempt(
                        frozen, "baseline", "2", last_baseline_outcome, case_index=index
                    ),
                    self.attempt(frozen, "candidate", "1", case_index=index),
                    self.attempt(frozen, "candidate", "2", "failure", case_index=index),
                ]
            )
        entry = self.result(frozen, records)
        answer = assess(entry)
        self.assertEqual(answer["quality"]["status"], "better")
        self.assertEqual(answer["regressions"], ["test"])
        case = answer["cases"][0]
        evidence = [
            row["evidence"]["judgment"]
            for row in entry["execution"]["attempts"]
            if row["arm"] == "candidate" and row["case_id"] == "test"
        ]
        self.assertEqual(
            case["arms"]["candidate"],
            {
                "planned": 2,
                "successes": 1,
                "failures": 1,
                "disputed": 0,
                "timeouts": 0,
                "unfinished": 0,
                "missing": 0,
                "evidence": evidence,
            },
        )
        self.assertNotIn("private expected text", repr(answer))
        self.assertNotIn("private limitation text", repr(answer))

    def test_single_model_pair_shows_failure_but_does_not_name_regressions(
        self,
    ) -> None:
        self.plan["cases"][0]["repetition_ids"] = ["1"]
        frozen = self.lock()
        entry = self.result(frozen, self.pairings(frozen, "s", "f"))
        self.assertTrue(entry["comparable"])

        answer = assess(entry)
        self.assertEqual(answer["status"], "fix")
        self.assertEqual(answer["blocker"], "sample_too_small")
        self.assertEqual(answer["cases"][0]["arms"]["candidate"]["failures"], 1)
        self.assertEqual(answer["regressions"], [])

    def test_only_required_attempts_enter_work_comparisons(self) -> None:
        self.add_case("extra", "informational")
        self.add_case("calibrated", "informational", group="calibration")
        frozen = self.lock()
        records = self.pairings(frozen)
        records.append(
            self.attempt(frozen, "candidate", "1", "failure", case_index=1, amount=999)
        )
        answer = assess(self.result(frozen, records))
        self.assertEqual(
            answer["sample"],
            {
                "cases": 1,
                "pairs": 2,
                "assessed": {"baseline": 2, "candidate": 2},
                "missing": 0,
            },
        )
        self.assertEqual(answer["cost"]["totals"]["candidate"], 4)
        self.assertEqual(answer["experiment"]["totals"][0]["total"], 1007)
        self.assertEqual(answer["cases"][1]["arms"]["candidate"]["failures"], 1)
        self.assertEqual(answer["cases"][2]["arms"]["candidate"]["missing"], 2)

    def test_unplanned_repetition_explains_cost_and_time_not_comparison(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen)[:2]
        baseline_only = assess(self.result(frozen, records))
        self.assertNotIn("candidate", baseline_only["cost"]["values"])
        self.assertIsNone(baseline_only["reliability"]["worse"])
        records.append(self.attempt(frozen, "candidate", "3", amount=9))

        answer = assess(self.result(frozen, records))
        self.assertEqual(answer["gap"]["code"], "unexpected_repetition")
        self.assertEqual(answer["sample"]["assessed"]["candidate"], 0)
        self.assertEqual(answer["cost"]["values"]["candidate"]["value"], 9)
        self.assertEqual(answer["time"]["values"]["candidate"]["value"], 3)
        self.assertIsNone(answer["time"]["delta"])
        self.assertTrue(answer["cost"]["partial"]["candidate"])

    def test_case_distinguishes_timeout_dispute_and_missing_attempt(self) -> None:
        self.plan["cases"][0]["repetition_ids"].append("3")
        frozen = self.lock()
        records = self.pairings(frozen, "sss", "ss")
        for record in records[3:]:
            del record["evidence"]["judgment"]
        records[3].update(execution_status="timeout", visible_at=None)
        entry = self.result(frozen, records)

        counts = assess(entry)["cases"][0]["arms"]["candidate"]
        self.assertEqual(
            (
                counts["timeouts"],
                counts["unfinished"],
                counts["disputed"],
                counts["missing"],
            ),
            (1, 1, 1, 1),
        )
        self.assertEqual(
            counts["evidence"],
            [
                record["evidence"]["execution"]
                for record in entry["execution"]["attempts"]
                if record["arm"] == "candidate"
            ],
        )

    def test_incomplete_series_shows_partial_values_without_delta(self) -> None:
        frozen = self.lock()
        answer = assess(self.result(frozen, self.pairings(frozen)[:-1]))
        self.assertEqual(
            (answer["status"], answer["blocker"], answer["sample"]["missing"]),
            ("no_data", "not_comparable", 1),
        )
        self.assertEqual(
            answer["gap"],
            {
                "group": "unfinished",
                "code": "missing_repetition",
                "field": "execution.missing_required",
            },
        )
        self.assertEqual(answer["cases"][0]["arms"]["candidate"]["missing"], 1)
        for row in (answer["cost"], answer["time"], *answer["quality"]["metrics"]):
            self.assertEqual((row["delta"], row["delta_pct"]), (None, None))
            self.assertTrue(row["partial"]["candidate"])
            self.assertFalse(row["partial"]["baseline"])

    def test_all_repetitions_present_but_unfinished_arm_is_partial(self) -> None:
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ss")
        timed_out = records[-1]
        timed_out.update(execution_status="timeout", visible_at=None)
        del timed_out["evidence"]["judgment"], timed_out["evidence"]["output"]
        answer = assess(self.result(frozen, records))

        candidate = answer["cases"][0]["arms"]["candidate"]
        self.assertEqual((candidate["missing"], candidate["timeouts"]), (0, 1))
        self.assertEqual(
            answer["cost"]["partial"], {"baseline": False, "candidate": True}
        )
        self.assertEqual(answer["cost"]["values"]["candidate"]["value"], 2)

    def test_gap_group_precedence_and_first_issue_in_each_group(self) -> None:
        frozen = self.lock()
        entry = self.result(frozen, self.pairings(frozen)[:-1])
        ordered = [
            ("baseline", "unapproved"),
            ("conditions", "stale_sha"),
            ("evidence", "invalid_retry"),
            ("format", "missing_field"),
            ("interrupted", "cost_limit"),
            ("unfinished", "missing_time"),
        ]
        pending = [{"code": code, "field": group} for group, code in reversed(ordered)]
        pending.append({"code": "missing_baseline", "field": "a later baseline issue"})
        for group, code in ordered:
            with self.subTest(group=group):
                entry["reasons"] = pending
                self.assertEqual(
                    assess(entry)["gap"], {"group": group, "code": code, "field": group}
                )
                pending = [
                    reason
                    for reason in pending
                    if reason["field"] not in (group, "a later baseline issue")
                ]

    def test_audit_gaps_distinguish_execution_conditions_from_missing_evidence(self) -> None:
        frozen = self.lock()
        entry = self.result(frozen, self.pairings(frozen)[:-1])
        for code, group in (("experiment_deviation", "conditions"), ("missing_audit", "evidence")):
            with self.subTest(code=code):
                issue = {"code": code, "field": "evidence.audit"}
                answer = assess(dict(entry, reasons=[*entry["reasons"], issue]))
                self.assertEqual(answer["gap"], {"group": group, **issue})

    def test_failed_rule_prefers_quality_and_largest_relative_regression(self) -> None:
        self.metric(
            "alpha", "quality", "lower", "count", 0, scope="required", aggregation="sum"
        )
        self.metric(
            "zeta", "quality", "lower", "count", 0, scope="required", aggregation="sum"
        )
        self.metric(
            "later",
            "quality",
            "lower",
            "count",
            100,
            scope="required",
            aggregation="sum",
        )
        self.metric(
            "cost_per_unit", "cost", "lower", "USD", 0, scope="required", basis="tariff"
        )
        for threshold, failure in ((0, "alpha"), (1, "zeta")):
            with self.subTest(threshold=threshold):
                for rule in self.plan["rules"][1:3]:
                    rule["max_regression"] = threshold
                frozen = self.lock()
                records = self.pairings(frozen, "ss", "ss")
                for record in records:
                    candidate = record["arm"] == "candidate"
                    record["observations"] = {
                        "alpha": 1 if candidate else 0,
                        "zeta": 2 if candidate else 0,
                        "later": 100 if candidate else 0,
                    }
                    if candidate:
                        record["charges"][0]["amount"] = 100
                answer = assess(self.result(frozen, records))
                self.assertEqual(answer["status"], "fix")
                self.assertEqual(
                    (
                        answer["failed_rule"]["metric"],
                        answer["failed_rule"]["threshold"],
                    ),
                    (failure, threshold),
                )

    def test_failed_rule_can_be_a_cost_or_time_metric(self) -> None:
        for metric, category, unit, threshold, delta in (
            ("wait_s", "time", "s", 1, 2),
            ("cost_per_unit", "cost", "USD", 2, 3),
            ("cost", "cost", "USD", 5, 6),
            ("attempt_s", "time", "s", 1, 2),
        ):
            with self.subTest(metric=metric):
                options = {"basis": "tariff"} if category == "cost" else {}
                self.metric(
                    metric,
                    category,
                    "lower",
                    unit,
                    threshold,
                    scope="required",
                    **options,
                )
                frozen = self.lock()
                records = self.pairings(frozen, "ss", "ss")
                for record in records[2:]:
                    record["charges"][0]["amount"] = 5
                    record.update(
                        ended_at="2026-01-01T00:00:05Z",
                        visible_at="2026-01-01T00:00:06Z",
                    )

                answer = assess(self.result(frozen, records))
                self.assertEqual(answer["status"], "fix")
                self.assertEqual(answer["quality"]["status"], "same")
                row = answer["failed_rule"]
                self.assertEqual(
                    (row["metric"], row["status"], row["delta"], row["threshold"]),
                    (metric, "worse", delta, threshold),
                )
            self.plan["rules"].pop()
            del self.metrics[metric]

    def test_failed_custom_cost_rule_keeps_observations_without_matching_charges(
        self,
    ) -> None:
        self.metric(
            "review_cost",
            "cost",
            "lower",
            "USD",
            1,
            scope="required",
            basis="paid",
            aggregation="sum",
        )
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ss")
        for record in records:
            record["observations"]["review_cost"] = (
                9 if record["arm"] == "candidate" else 1
            )

        answer = assess(self.result(frozen, records))
        self.assertEqual(answer["status"], "fix")
        row = answer["failed_rule"]
        self.assertEqual(
            (row["metric"], row["status"], row["delta"], row["threshold"]),
            ("review_cost", "worse", 16, 1),
        )
        self.assertEqual(row["totals"], {})
        self.assertEqual(
            {
                arm: (value["state"], value["value"])
                for arm, value in row["values"].items()
            },
            {"baseline": ("measured", 2), "candidate": ("measured", 18)},
        )

    def test_experiment_cost_per_finding_preserves_zero_finding_reason(self) -> None:
        self.metric(
            "confirmed_findings", "quality", "higher", "count", aggregation="sum"
        )
        frozen = self.lock()
        records = self.pairings(frozen)
        for record in records:
            record["observations"]["confirmed_findings"] = (
                2 if record["arm"] == "candidate" else 0
            )
        answer = assess(self.result(frozen, records))
        rows = answer["experiment"]["per_finding"]
        self.assertEqual(rows["candidate"]["value"], 1)
        self.assertEqual(rows["baseline"]["reason"], "no_findings")
        self.assertEqual(answer["experiment"]["duration_s"]["value"], 10)

    def test_experiment_cost_per_finding_requires_review_and_sum(self) -> None:
        for work_unit, aggregation, expected in (
            ("plan_review", "sum", {}),
            (
                "review",
                "distribution",
                {"baseline": "missing_metric", "candidate": "missing_metric"},
            ),
        ):
            with self.subTest(work_unit=work_unit, aggregation=aggregation):
                self.profile["metric_profiles"]["quality"]["work_unit"] = work_unit
                self.metric(
                    "confirmed_findings",
                    "quality",
                    "higher",
                    "count",
                    aggregation=aggregation,
                )
                frozen = self.lock()
                records = self.pairings(frozen, "ss", "ss")
                for record in records:
                    record["observations"]["confirmed_findings"] = 1

                rows = assess(self.result(frozen, records))["experiment"]["per_finding"]
                self.assertEqual(
                    {arm: row.get("reason") for arm, row in rows.items()}, expected
                )

    def test_experiment_cost_per_finding_with_an_uncharged_attempt(self) -> None:
        self.metric(
            "confirmed_findings", "quality", "higher", "count", aggregation="sum"
        )
        frozen = self.lock()
        records = self.pairings(frozen, "ss", "ss")
        for record in records:
            record["observations"]["confirmed_findings"] = 1
        records[-1]["charges"] = []

        answer = assess(self.result(frozen, records))
        self.assertEqual(answer["status"], "ok")
        self.assertEqual(
            answer["experiment"]["per_finding"]["candidate"],
            {
                "state": "partial",
                "value": None,
                "n": 1,
                "expected": 2,
                "reason": "missing_cost",
            },
        )

    def test_control_failure_overrides_comparative_pass_or_missing_data(self) -> None:
        self.no_model()
        self.profile["metric_profiles"]["quality"]["work_unit"] = "control"
        self.plan["level"] = "L0"
        frozen = self.lock()
        for outcomes, stop, verdict, status, failures in (
            ("ff", None, "PASS", "fix", ["test"]),
            ("ff", "interrupted", "INCOMPLETE", "fix", ["test"]),
            ("ss", None, "PASS", "ok", []),
        ):
            with self.subTest(outcomes=outcomes, stop=stop):
                options = {"stop_reason": stop} if stop else {}
                entry = self.result(
                    frozen, self.pairings(frozen, outcomes, outcomes), **options
                )
                self.assertEqual(entry["verdict"], verdict)
                answer = assess(entry)
                self.assertEqual(
                    (answer["status"], answer["control_failures"]), (status, failures)
                )
                if stop:
                    self.assertEqual(answer["gap"]["code"], "stopped")

    def test_baseline_gaps_take_priority_over_missing_measurements(self) -> None:
        entry = self.result(self.lock(), [])
        for code in (
            "missing_baseline", "superseded_baseline", "grader_changed", "metric_profile_changed",
            "experiment_changed", "missing_experiment", "baseline_mismatch", "cases_changed",
            "insufficient_data", "threshold_mismatch",
        ):
            with self.subTest(code=code):
                answer = assess(dict(entry, reasons=[
                    {"code": "missing_repetition", "field": "execution.missing_required"},
                    {"code": code, "field": "plan"},
                ]))
                self.assertEqual((answer["gap"]["group"], answer["gap"]["code"]), ("baseline", code))

    def test_level_zero_model_series_still_uses_comparative_verdict(self) -> None:
        self.plan["level"] = "L0"
        frozen = self.lock()
        answer = assess(self.result(frozen, self.pairings(frozen, "ff", "ff")))
        self.assertEqual((answer["status"], answer["control_failures"]), ("ok", []))
