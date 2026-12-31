import unittest
from copy import deepcopy
from decimal import Decimal

from eval_calibration import alarm_rate, gates, propose, upper_rate
from eval_contract import Invalid, digest, encode, loads
from test_av_eval_contract import inputs
from test_av_eval_experiment import profile as experiment_profile

TARGET = "qa-scenario:be-tester"
START = "2026-01-02T00:00:00Z"
END = "2026-01-03T00:00:00Z"
COMPUTED = "2026-01-04T00:00:00Z"
HOLDOUT = "2026-01-05T00:00:00Z"
FINISH = "2026-01-06T00:00:00Z"


def policy() -> dict:
    return {
        "kind": "calibration_policy", "schema_version": 1,
        "target": TARGET, "variant": "manual", "broken_plugin": "qa",
        "decided_at": "2026-01-01T00:00:00Z", "approval_ref": "approved before collection",
        "alpha": 0.05, "reliability_alpha": 0.002, "effect": 0.3, "power": 0.8,
        "min_disjoint_pairs": 3, "max_repetitions": 6, "max_calibrations": 2,
    }


def candidate(
    repetitions: int = 18, *, start_rep: int = 1, split: str = "calibration",
) -> dict:
    _, profile, plan = inputs()
    metric_profile = profile["metric_profiles"]["quality"]
    metric_profile["metrics"]["unfinished_rate"] = {
        "category": "quality", "direction": "lower", "unit": "fraction",
    }
    execution = {"agent": "qa:be-tester", "mode": "manual"}
    arm = plan["candidate"]
    arm["plugins"]["qa"] = {"version": "1", "sha256": "0" * 64}
    experiment = experiment_profile()
    ids = [str(i) for i in range(start_rep, start_rep + repetitions)]
    cases = [
        {
            "case_id": f"{split}-{i}", "case_version": "1", "family_id": f"{split}-{i}",
            "input_sha256": digest([split, i, "input"]), "case_sha256": digest([split, i]),
            "repetition_ids": ids.copy(),
        }
        for i in range(4)
    ]
    start, end = (START, END) if split == "calibration" else (HOLDOUT, FINISH)
    return {
        "kind": "baseline_candidate", "schema_version": 1, "approved": False,
        "synthetic": True, "candidate": arm, "split": split,
        "frozen_at": start, "started_at": start, "ended_at": end,
        "experiment": {"profile": experiment, "experiment_sha256": digest(experiment),
                       "uses": ["default", "tester"]},
        "metric_profile_id": TARGET, "metric_profile": metric_profile,
        "stop": plan["stop"], "execution": execution, "cases": cases, "gaps": [],
        "units": [
            {
                "case_id": case["case_id"], "case_version": "1", "repetition_id": rep,
                "outcome": "success", "unfinished": False, "disqualified": False,
                "attempt_count": 1, "exhausted": False, "execution": execution.copy(),
                "wait_s": int(rep), "work_cost": [{"basis": "tariff", "unit": "USD", "amount": 2}],
            }
            for case in cases for rep in ids
        ],
    }


def proposal_inputs() -> tuple[dict, dict, list[dict], dict, dict]:
    decision, calibration = policy(), [candidate()]
    frozen = gates(decision, calibration, COMPUTED)
    holdout = candidate(6, split="holdout")
    holdout["baseline_gates_sha256"] = digest(frozen)
    broken = candidate(3, split="holdout")
    broken["candidate"]["plugins"]["qa"]["sha256"] = "1" * 64
    for unit in broken["units"]:
        unit["outcome"] = "failure"
    return decision, frozen, calibration, holdout, broken


def _round_trip(doc: dict) -> dict:
    loaded = loads(encode(doc))
    assert isinstance(loaded, dict)
    return loaded


class CalibrationTests(unittest.TestCase):
    def test_exact_gate_matches_reference_and_detects_quality_loss(self) -> None:
        result = gates(policy(), [candidate()], COMPUTED)
        stats = result["statistics"]
        self.assertEqual((result["status"], result["repetitions"], stats["n"]), ("ready", 3, 12))
        quality = stats["success_rate"]
        self.assertEqual((quality["extra"], stats["unfinished_rate"]["extra"]), (1, 3))
        self.assertEqual(
            [rule["max_regression"] for rule in result["rules"]], [Decimal("0.125"), Decimal("0.291667")],
        )
        self.assertAlmostEqual(quality["false_alarm"], Decimal("0.0461"), delta=Decimal("0.0005"))
        self.assertAlmostEqual(quality["power"], Decimal("0.915"), delta=Decimal("0.0005"))
        self.assertAlmostEqual(quality["alarm_by_true_rate"]["0.05"], Decimal("0.071"), delta=Decimal("0.001"))
        self.assertGreater(Decimal("0.3"), result["rules"][0]["max_regression"])
        self.assertEqual(alarm_rate(12, quality["extra"], 0, 1), 1)
        self.assertEqual(alarm_rate(12, 12, 0, 1), 0)
        self.assertAlmostEqual(upper_rate(0, 72), 0.036215, delta=0.00001)
        self.assertEqual(len(stats["aa"]["comparisons"]), 6)
        self.assertEqual(stats["aa"]["wait_s"], {"min": 2, "max": 17, "max_difference": 15})

    def test_success_and_reliability_alarms_share_the_policy_budget(self) -> None:
        decision = dict(policy(), reliability_alpha=0.04)
        result = gates(decision, [candidate(24)], COMPUTED)
        quality = result["statistics"]["success_rate"]
        reliability = result["statistics"]["unfinished_rate"]

        self.assertEqual((result["status"], result["repetitions"], quality["extra"]), ("ready", 4, 2))
        self.assertLessEqual(
            quality["false_alarm"] + reliability["false_alarm"], Decimal(str(decision["alpha"])),
        )

    def test_one_failure_requires_more_disjoint_blocks_and_accepts_new_repetitions(self) -> None:
        first = candidate()
        first["units"][0]["outcome"] = "failure"
        short = gates(policy(), [first], COMPUTED)
        self.assertEqual(short["status"], "insufficient_data")
        self.assertEqual(short["needed"], {"repetitions": 4, "per_case": 24})
        result = gates(policy(), [first, candidate(6, start_rep=19)], COMPUTED)
        self.assertEqual((result["status"], result["repetitions"]), ("ready", 4))

    def test_calibration_count_cannot_exceed_the_approved_limit(self) -> None:
        with self.assertRaisesRegex(Invalid, "too_many_calibrations"):
            gates(dict(policy(), max_calibrations=1), [candidate(), candidate(6, start_rep=19)], COMPUTED)

    def test_additional_calibration_must_use_the_same_arm(self) -> None:
        extra = candidate(6, start_rep=19)
        extra["candidate"]["revision"] = "a" * 40
        extra["candidate"]["plugins"]["qa"]["sha256"] = "1" * 64
        with self.assertRaisesRegex(Invalid, r"^second_variable: calibrations\.1\.candidate$"):
            gates(policy(), [candidate(), extra], COMPUTED)

    def test_quality_or_reliability_upper_bound_above_half_stops_calibration(self) -> None:
        for changes in ({"outcome": "failure"}, {"unfinished": True, "attempt_count": 2}):
            with self.subTest(changes=changes):
                data = candidate()
                for unit in data["units"][:32]:
                    unit.update(changes)
                result = gates(policy(), [data], COMPUTED)
                self.assertEqual(result["status"], "insufficient_data")
                self.assertEqual({gap["code"] for gap in result["gaps"]}, {"upper_rate_too_high"})

    def test_no_single_pair_or_short_calibration_is_enough(self) -> None:
        for reps in (6, 12):
            with self.subTest(reps=reps):
                self.assertEqual(gates(policy(), [candidate(reps)], COMPUTED)["status"], "insufficient_data")
        result = gates(dict(policy(), max_repetitions=2), [candidate()], COMPUTED)
        self.assertIsNone(result["needed"])

    def test_successful_retry_only_counts_against_reliability(self) -> None:
        data = candidate()
        data["units"][0].update(unfinished=True, attempt_count=2)
        result = gates(policy(), [data], COMPUTED)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["statistics"]["success_rate"]["bad"], 0)
        self.assertEqual(result["statistics"]["unfinished_rate"]["bad"], 1)

    def test_exhausted_timeouts_change_gate_but_missing_data_is_not_a_timeout(self) -> None:
        for attempts, exhausted, code in (
            (2, True, "timeouts_change_gate"), (0, False, "missing_repetition"),
            (1, False, "missing_repetition"),
        ):
            with self.subTest(attempts=attempts):
                data = candidate(19)
                data["units"][0].update(
                    outcome="unknown", unfinished=True, attempt_count=attempts, exhausted=exhausted,
                    wait_s=None, work_cost=[], execution=data["execution"] if attempts else None,
                )
                data["gaps"] = [{"code": "missing_repetition", "field": "execution.missing_required"}]
                result = gates(policy(), [data], COMPUTED)
                self.assertEqual(result["status"], "insufficient_data")
                self.assertIn(code, {gap["code"] for gap in result["gaps"]})

    def test_exhausted_timeout_can_pass_if_it_does_not_change_the_gate(self) -> None:
        data = candidate(30)
        data["units"][0].update(
            outcome="unknown", unfinished=True, attempt_count=data["stop"]["max_attempts_per_repetition"],
            exhausted=True, wait_s=None, work_cost=[],
        )
        result = gates(policy(), [data], COMPUTED)

        self.assertEqual(result["status"], "ready")
        stats = result["statistics"]
        self.assertEqual(stats["unfinished_rate"]["total"], 120)
        self.assertEqual(stats["success_rate"]["total"], 119)
        self.assertEqual(stats["aa"]["excluded_exhausted_units"], 1)

    def test_disqualifications_and_evidence_gaps_are_not_ignored(self) -> None:
        data = candidate()
        data["units"][0]["disqualified"] = True
        data["gaps"] = [{"code": "evidence_missing", "field": "judgment"}]
        result = gates(policy(), [data], COMPUTED)
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual({gap["code"] for gap in result["gaps"]}, {"evidence_missing", "disqualified"})

    def test_policy_probabilities_must_be_strictly_between_zero_and_one(self) -> None:
        for key, value in (("alpha", 1), ("effect", 1.5), ("power", 0)):
            with self.subTest(key=key), self.assertRaisesRegex(Invalid, rf"^invalid_field: calibration_policy\.{key}$"):
                gates(dict(policy(), **{key: value}), [candidate()], COMPUTED)

    def test_invalid_policies_and_cross_series_inputs_are_rejected(self) -> None:
        for key, value in (("min_disjoint_pairs", 2), ("reliability_alpha", 0.05), ("max_repetitions", 1)):
            with self.subTest(key=key), self.assertRaisesRegex(Invalid, key):
                gates(dict(policy(), **{key: value}), [candidate()], COMPUTED)
        with self.assertRaisesRegex(Invalid, "policy_after_data"):
            gates(dict(policy(), decided_at=END), [candidate()], COMPUTED)
        with self.assertRaisesRegex(Invalid, "gates_before_calibration_end"):
            gates(policy(), [candidate()], START)
        for field, update, code in (
            ("execution", {"mode": "automated"}, "variant_mismatch"),
            ("stop", {"max_attempts_per_repetition": 3}, "second_variable"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(Invalid, code):
                extra = candidate(6, start_rep=19)
                extra[field].update(update)
                gates(policy(), [candidate(), extra], COMPUTED)
        with self.assertRaisesRegex(Invalid, "duplicate_id"):
            gates(policy(), [candidate(), candidate()], COMPUTED)
        extra = candidate(6, start_rep=19)
        extra["cases"][0].update(case_sha256=digest("new input"), input_sha256=digest("new bytes"))
        with self.assertRaisesRegex(Invalid, "cases_changed"):
            gates(policy(), [candidate(), extra], COMPUTED)

    def test_calibrations_must_use_the_same_metric_profile(self) -> None:
        extra = candidate(6, start_rep=19)
        extra["metric_profile"]["criterion_id"] = "other"

        with self.assertRaisesRegex(Invalid, r"^second_variable: calibrations\.1\.metric_profile$"):
            gates(policy(), [candidate(), extra], COMPUTED)

    def test_role_edition_and_blocking_metrics_cannot_be_substituted(self) -> None:
        changed = (
            ("target_mismatch", lambda data: data.update(metric_profile_id="qa-scenario:fe-tester")),
            ("target_mismatch", lambda data: data["execution"].update(agent="qa:be-tester")),
            ("edition", lambda data: data["candidate"].update(edition="claude")),
            ("missing_metric", lambda data: data["metric_profile"]["metrics"].pop("unfinished_rate")),
        )
        for i, (code, change) in enumerate(changed):
            with self.subTest(i=i), self.assertRaisesRegex(Invalid, code):
                data, decision = candidate(), policy()
                if i == 1:
                    data["metric_profile_id"] = decision["target"] = "qa-scenario:fe-tester"
                change(data)
                gates(decision, [data], COMPUTED)

    def test_calibration_rejects_an_arm_without_a_model(self) -> None:
        data = candidate()
        data["candidate"].update(uses_model=False, roles=[])
        with self.assertRaisesRegex(Invalid, r"^invalid_field: calibrations\.0\.candidate\.uses_model$"):
            gates(policy(), [data], COMPUTED)

    def test_calibration_requires_an_experiment(self) -> None:
        data = candidate()
        del data["experiment"]
        with self.assertRaisesRegex(Invalid, r"^missing_experiment: calibrations\.0\.experiment$"):
            gates(policy(), [data], COMPUTED)

    def test_mode_label_must_match_execution_evidence(self) -> None:
        data = candidate()
        data["execution"]["mode"] = "automated"
        with self.assertRaisesRegex(Invalid, "execution_mismatch"):
            gates(dict(policy(), variant="automated"), [data], COMPUTED)


class ProposalTests(unittest.TestCase):
    def test_finished_holdout_and_detected_control_make_a_ready_proposal(self) -> None:
        args = proposal_inputs()
        result = propose(*args)
        self.assertEqual((result["kind"], result["status"], result["gaps"]), ("baseline_proposal", "ready", []))
        self.assertEqual(result["stop"], args[3]["stop"])
        self.assertEqual(result["execution"], args[3]["execution"])
        self.assertEqual(result["holdout_cases"][0]["case_version"], "1")
        self.assertEqual(result["inputs"]["gates"], digest(args[1]))
        self.assertTrue(all("source" not in rule for rule in result["rules"]))

    def test_saved_gates_and_proposal_keep_their_digests(self) -> None:
        for alpha, retry in ((0.002, False), (0.000002, True)):
            with self.subTest(retry=retry):
                decision, _, calibrations, holdout, broken = proposal_inputs()
                decision = _round_trip(dict(decision, reliability_alpha=alpha))
                calibrations = [_round_trip(data) for data in calibrations]
                frozen = gates(decision, calibrations, COMPUTED)
                holdout["baseline_gates_sha256"] = digest(frozen)
                if retry:
                    holdout["units"][0].update(unfinished=True, attempt_count=2)

                result = propose(
                    decision, _round_trip(frozen), calibrations, _round_trip(holdout), _round_trip(broken),
                )
                self.assertEqual(result["status"], "ready")
                self.assertEqual(digest(_round_trip(result)), digest(result))

    def test_cost_spread_keeps_quota_windows_separate(self) -> None:
        decision, _, calibrations, holdout, broken = proposal_inputs()
        for data in (calibrations[0], holdout):
            for row in data["units"]:
                first_block = int(row["repetition_id"]) <= 3
                row["work_cost"] = [
                    {"basis": "quota", "unit": "percent", "window": "5h", "amount": 10 if first_block else 11},
                    {"basis": "quota", "unit": "percent", "window": "week", "amount": 2 if first_block else 5},
                ]
        frozen = gates(decision, calibrations, COMPUTED)
        holdout["baseline_gates_sha256"] = digest(frozen)
        result = propose(decision, frozen, calibrations, holdout, broken)
        self.assertEqual(result["status"], "ready")
        expected = [
            {"basis": "quota", "unit": "percent", "window": "5h", "min": 120, "max": 132, "max_difference": 12},
            {"basis": "quota", "unit": "percent", "window": "week", "min": 24, "max": 60, "max_difference": 36},
        ]
        for stage in ("aa", "holdout"):
            with self.subTest(stage=stage):
                self.assertEqual(result["statistics"][stage]["work_cost"], expected)

    def test_recomputing_gates_rejects_an_edited_rule_even_with_a_matching_holdout_binding(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        frozen["rules"][0]["max_regression"] = Decimal("0.25")
        holdout["baseline_gates_sha256"] = digest(frozen)
        with self.assertRaisesRegex(Invalid, r"^gates_mismatch: baseline_gates$"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_gates_cannot_be_changed_backdated_or_replaced_after_holdout(self) -> None:
        for change, code in (
            ({"status": "insufficient_data"}, "gates_mismatch"),
            ({"computed_at": START}, "gates_before_calibration_end"),
            ({"computed_at": END}, "gates_mismatch"),
        ):
            decision, frozen, calibration, holdout, broken = proposal_inputs()
            with self.subTest(change=change), self.assertRaisesRegex(Invalid, code):
                propose(decision, frozen | change, calibration, holdout, broken)
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        holdout.update(frozen_at=END, started_at=END)
        with self.assertRaisesRegex(Invalid, "holdout_before_gates"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_holdout_and_control_must_use_the_calibrated_arm_and_experiment(self) -> None:
        for field in ("candidate", "experiment"):
            with self.subTest(field=field):
                decision, frozen, calibration, holdout, broken = proposal_inputs()
                for data in (holdout, broken):
                    if field == "candidate":
                        data["candidate"]["revision"] = "a" * 40
                    else:
                        experiment = data["experiment"]
                        experiment["profile"]["experiment_id"] = "different"
                        experiment["experiment_sha256"] = digest(experiment["profile"])

                with self.assertRaisesRegex(Invalid, rf"^second_variable: holdout\.{field}$"):
                    propose(decision, frozen, calibration, holdout, broken)

    def test_real_calibration_rejects_synthetic_holdout_and_control(self) -> None:
        decision, _, calibration, holdout, broken = proposal_inputs()
        calibration[0]["synthetic"] = False
        frozen = gates(decision, calibration, COMPUTED)
        holdout["baseline_gates_sha256"] = digest(frozen)

        with self.assertRaisesRegex(Invalid, r"^synthetic_mismatch: holdout\.synthetic$"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_holdout_and_control_must_use_the_calibrated_metric_profile(self) -> None:
        for changed in ("holdout", "broken"):
            with self.subTest(changed=changed):
                decision, frozen, calibration, holdout, broken = proposal_inputs()
                broken["metric_profile"]["criterion_id"] = "other"
                if changed == "holdout":
                    holdout["metric_profile"]["criterion_id"] = "other"

                with self.assertRaisesRegex(Invalid, rf"^second_variable: {changed}\.metric_profile$"):
                    propose(decision, frozen, calibration, holdout, broken)

    def test_calibration_split_cannot_be_used_as_holdout(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        holdout["split"] = "calibration"
        with self.assertRaisesRegex(Invalid, r"^split_conflict: holdout\.split$"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_cross_catalog_family_and_input_overlap_are_both_rejected(self) -> None:
        for field in ("family_id", "input_sha256"):
            decision, frozen, calibration, holdout, broken = proposal_inputs()
            holdout["cases"][0][field] = calibration[0]["cases"][0][field]
            with self.subTest(field=field), self.assertRaisesRegex(Invalid, "split_conflict"):
                propose(decision, frozen, calibration, holdout, broken)

    def test_holdout_alarm_and_increased_holdout_rate_each_fail_confirmation(self) -> None:
        for per_case, both, code in ((1, False, "holdout_alarm"), (1, True, "holdout_rate_differs")):
            decision, frozen, calibration, holdout, broken = proposal_inputs()
            for unit in holdout["units"]:
                if int(unit["repetition_id"]) in ((per_case, per_case + 3) if both else (per_case,)):
                    unit["outcome"] = "failure"
            result = propose(decision, frozen, calibration, holdout, broken)
            with self.subTest(code=code):
                self.assertEqual(result["status"], "not_confirmed")
                self.assertIn(code, {gap["code"] for gap in result["gaps"]})

    def test_holdout_retries_can_trigger_an_alarm_even_when_all_outcomes_succeed(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        for unit in holdout["units"]:
            if unit["repetition_id"] == "1":
                unit.update(unfinished=True, attempt_count=2)

        result = propose(decision, frozen, calibration, holdout, broken)

        self.assertEqual(result["status"], "not_confirmed")
        self.assertEqual(result["gaps"], [{"code": "holdout_alarm", "field": "holdout.units"}])

    def test_control_that_passes_quality_fails_confirmation(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        for unit in broken["units"]:
            unit["outcome"] = "success"
        result = propose(decision, frozen, calibration, holdout, broken)
        self.assertEqual(result["status"], "not_confirmed")
        self.assertEqual(result["gaps"][0]["code"], "broken_version_passed")

    def test_control_alarm_against_only_one_holdout_block_is_not_enough(self) -> None:
        decision, _, calibration, original, broken = proposal_inputs()
        decision["alpha"] = 0.06
        frozen = gates(decision, calibration, COMPUTED)
        for unit in broken["units"][2:]:
            unit["outcome"] = "success"
        for repetition in ("1", "4"):
            with self.subTest(repetition=repetition):
                holdout = deepcopy(original)
                holdout["baseline_gates_sha256"] = digest(frozen)
                holdout["units"][int(repetition) - 1]["outcome"] = "failure"
                result = propose(decision, frozen, calibration, holdout, broken)
                self.assertEqual(result["status"], "not_confirmed")
                self.assertEqual({gap["code"] for gap in result["gaps"]}, {"broken_version_passed"})

    def test_broken_control_can_change_revision_and_instructions(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        broken["candidate"].update(revision="a" * 40, instructions_sha256="b" * 64)

        result = propose(decision, frozen, calibration, holdout, broken)

        self.assertEqual(result["status"], "ready")

    def test_broken_control_must_change_the_selected_plugin(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        plugin = decision["broken_plugin"]
        broken["candidate"]["plugins"][plugin] = holdout["candidate"]["plugins"][plugin].copy()
        broken["candidate"].update(revision="a" * 40, instructions_sha256="b" * 64)

        with self.assertRaisesRegex(Invalid, r"^no_change: broken\.candidate\.plugins$"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_control_cannot_change_a_second_plugin_or_replace_a_holdout_case(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        changed_plugin = deepcopy(broken)
        changed_plugin["candidate"]["plugins"]["review"]["version"] = "2"
        with self.assertRaisesRegex(Invalid, "second_variable"):
            propose(decision, frozen, calibration, holdout, changed_plugin)

        broken["cases"][0]["case_sha256"] = digest("different case")
        with self.assertRaisesRegex(Invalid, "cases_changed"):
            propose(decision, frozen, calibration, holdout, broken)

    def test_holdout_requires_the_calibrated_case_count_and_twice_the_repetitions(self) -> None:
        for remove_case in (True, False):
            with self.subTest(remove_case=remove_case):
                decision, frozen, calibration, holdout, broken = proposal_inputs()
                if remove_case:
                    for data in (holdout, broken):
                        case = data["cases"].pop()
                        data["units"] = [u for u in data["units"] if u["case_id"] != case["case_id"]]
                else:
                    holdout["cases"][-1]["repetition_ids"].pop()
                    holdout["units"].pop()

                result = propose(decision, frozen, calibration, holdout, broken)
                self.assertEqual(result["status"], "insufficient_data")
                self.assertEqual({gap["code"] for gap in result["gaps"]}, {"holdout_incomplete"})

    def test_holdout_with_an_exhausted_unknown_repetition_is_incomplete(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        holdout["units"][0].update(
            outcome="unknown", unfinished=True, exhausted=True, wait_s=None,
            attempt_count=holdout["stop"]["max_attempts_per_repetition"],
        )
        result = propose(decision, frozen, calibration, holdout, broken)
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["gaps"], [{"code": "holdout_incomplete", "field": "holdout.units"}])

    def test_holdout_with_disqualification_or_evidence_gaps_is_incomplete(self) -> None:
        for defect in ("disqualified_retry", "evidence_gap"):
            with self.subTest(defect=defect):
                decision, frozen, calibration, holdout, broken = proposal_inputs()
                if defect == "disqualified_retry":
                    holdout["units"][0].update(disqualified=True, unfinished=True, attempt_count=2)
                else:
                    holdout["gaps"] = [{"code": "evidence_missing", "field": "judgment"}]

                result = propose(decision, frozen, calibration, holdout, broken)

                self.assertEqual(result["status"], "insufficient_data")
                self.assertEqual(result["gaps"], [{"code": "holdout_incomplete", "field": "holdout.units"}])

    def test_control_requires_every_case_to_have_the_frozen_repetition_count(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        broken["cases"][-1]["repetition_ids"].pop()
        broken["units"].pop()
        result = propose(decision, frozen, calibration, holdout, broken)
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["gaps"], [{"code": "control_incomplete", "field": "broken.units"}])

    def test_control_rejects_another_role_grader_and_retry_policy(self) -> None:
        decision, frozen, calibration, holdout, original = proposal_inputs()
        for field, value, code in (
            ("metric_profile_id", "qa-scenario:fe-tester", "target_mismatch"),
            ("grader_version", "other", "second_variable"),
            ("max_attempts_per_repetition", 3, "second_variable"),
        ):
            broken = deepcopy(original)
            if field == "grader_version":
                broken["candidate"][field] = value
            elif field == "max_attempts_per_repetition":
                calibration[0]["stop"][field] = holdout["stop"][field] = 1
                frozen = gates(decision, calibration, COMPUTED)
                holdout["baseline_gates_sha256"] = digest(frozen)
                broken["stop"][field] = value
            else:
                broken[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(Invalid, code):
                propose(decision, frozen, calibration, holdout, broken)

    def test_control_with_evidence_gaps_cannot_count_as_detection(self) -> None:
        decision, frozen, calibration, holdout, broken = proposal_inputs()
        broken["gaps"] = [{"code": "evidence_missing", "field": "judgment"}]

        result = propose(decision, frozen, calibration, holdout, broken)

        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["gaps"], [{"code": "control_incomplete", "field": "broken.units"}])

    def test_control_timeouts_retries_and_disqualifications_cannot_count_as_detection(self) -> None:
        decision, frozen, calibration, holdout, original = proposal_inputs()
        for changes in (
            {"outcome": "unknown", "unfinished": True, "wait_s": None},
            {"unfinished": True, "attempt_count": 2},
            {"disqualified": True},
        ):
            broken = deepcopy(original)
            broken["units"][0].update(changes)
            with self.subTest(changes=changes):
                result = propose(decision, frozen, calibration, holdout, broken)
                self.assertEqual(result["status"], "insufficient_data")
                self.assertIn("control_incomplete", {gap["code"] for gap in result["gaps"]})


if __name__ == "__main__":
    unittest.main()
