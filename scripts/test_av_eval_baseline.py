import unittest
from copy import deepcopy
from pathlib import Path

from eval_baseline import approve, comparison_profile, comparison_rules, contract, current, problems, switch, validate
from eval_calibration import gates, propose
from eval_contract import BLOCKING_METRICS, Invalid, case_sha256, digest, freeze
from test_av_eval_calibration import COMPUTED, TARGET, candidate, policy
from test_av_eval_contract import STAMP, configured_arm, inputs
from test_av_eval_evidence import save
from test_av_eval_experiment import proc, profile as experiment_profile, telemetry
from test_av_eval_ledger import audit_bundle, audited_record

APPROVED = "2026-01-07T00:00:00Z"
REPLACED = "2026-01-08T00:00:00Z"
RESTORED = "2026-01-09T00:00:00Z"
WITHDRAWN = "2026-01-10T00:00:00Z"
FE_TARGET = "qa-scenario:fe-tester"


def role_evidence(
    *, target: str = TARGET, variant: str = "manual", synthetic: bool = True,
    repetitions: int = 18, grader_version: str = "1", broken_fails: bool = True,
) -> tuple[dict, dict, list[dict], dict, dict]:
    decision = dict(policy(), target=target, variant=variant)
    calibration = candidate(repetitions)
    holdout = candidate(6, split="holdout")
    broken = candidate(3, split="holdout")
    for doc in (calibration, holdout, broken):
        doc["synthetic"] = synthetic
        doc["metric_profile_id"] = target
        doc["stop"]["max_attempts_per_repetition"] = 1
        execution = {"agent": "qa:" + target.partition(":")[2],
                     "mode": "automated" if variant == "automated" else "manual"}
        doc["execution"] = execution
        doc["candidate"]["grader_version"] = grader_version
        for row in doc["units"]:
            row["execution"] = execution
    frozen = gates(decision, [calibration], COMPUTED)
    holdout["baseline_gates_sha256"] = digest(frozen)
    broken["candidate"]["plugins"]["qa"]["sha256"] = "1" * 64
    for row in broken["units"]:
        row["outcome"] = "failure" if broken_fails else "success"
    return decision, frozen, [calibration], holdout, broken


FIX_AUTO = "fix-hidden-tests:fix-auto"


def registered_comparison(
    registry: dict | None = None, *, target: str = TARGET, variant: str = "any",
    head: str = "b" * 40, repetitions: int = 2, max_attempts: int = 1,
    unfinished_threshold: float = 0,
) -> tuple[dict, dict, dict, dict]:
    catalog, profile, plan = inputs()
    test = catalog["cases"][0]
    calibration = dict(test, case_id="calibrate", family_id="training", input_sha256=digest({"file": 2}))
    catalog["families"].append({"family_id": "training", "split": "calibration"})
    catalog["cases"].append(calibration)
    plugin, role = ("code-review", "executor") if target == FIX_AUTO else ("qa", "tester")
    experiment = experiment_profile()
    experiment["roles"]["default"].update(model="anthropic/claude-haiku-5-5", reasoning="low")
    experiment["roles"]["executor"]["reasoning"] = "xhigh"
    experiment["roles"]["tester"] = dict(experiment["roles"]["executor"], reasoning="low")
    uses = ["default", role]
    ref = {"profile": experiment, "uses": uses}
    arm = configured_arm(experiment, uses, dict(profile["baseline"], revision=head))
    arm["plugins"][plugin] = {"version": "1", "sha256": "0" * 64}
    mode = "automated" if variant == "automated" else "manual"
    execution = {"agent": f"{plugin}:{target.partition(':')[2]}", "mode": mode}
    stop = dict(plan["stop"], max_attempts_per_repetition=max_attempts)
    metric_profile = candidate()["metric_profile"]

    def case_description(case: dict) -> dict:
        return {key: case[key] for key in ("case_id", "case_version", "family_id", "input_sha256")} | {
            "case_sha256": case_sha256(case),
        }

    proposal = {
        "kind": "baseline_proposal", "schema_version": 1, "status": "ready", "synthetic": False,
        "target": target, "variant": variant, "arm": arm, "stop": stop, "execution": execution,
        "experiment": dict(ref, experiment_sha256=digest(experiment)), "metric_profile": metric_profile,
        "calibration_cases": [case_description(calibration)], "holdout_cases": [case_description(test)],
        "repetitions": repetitions,
        "rules": [
            {"metric": name, "scope": "required", "direction": direction, "unit": "fraction",
             "max_regression": unfinished_threshold if name == "unfinished_rate" else 0}
            for name, direction in BLOCKING_METRICS.items()
        ],
    }
    registry = approve(registry, proposal, approval_ref="fixture approval", at=APPROVED)
    entry = registry["baselines"][-1]
    plan.update(
        candidate_sha=head, metric_profile_id=target, quality_baseline_id=entry["baseline_id"],
        candidate=deepcopy(arm), variable={"kind": "plugin", "name": plugin},
        experiments={"baseline": ref, "candidate": deepcopy(ref)}, execution=execution,
        stop=deepcopy(stop), rules=comparison_rules(entry),
    )
    plan["candidate"]["plugins"][plugin]["sha256"] = "1" * 64
    plan["cases"][0]["repetition_ids"] = [str(n) for n in range(1, repetitions + 1)]
    return registry, catalog, comparison_profile(entry), plan


def comparison_bundle(
    root: Path, frozen: dict, *, baseline: str = "success", candidate_outcome: str = "success",
    observed_agent: str | None = None, observed_mode: str | None = None, retry_candidate: bool = False,
    candidate_timeouts: dict[str, int] | None = None,
) -> dict:
    run = frozen["series_id"]
    case = frozen["cases"][0]
    records = []
    for arm, outcome in (("baseline", baseline), ("candidate", candidate_outcome)):
        settings = frozen["experiments"][arm]["profile"]
        role = frozen["experiments"][arm]["uses"][1]
        raw = telemetry(settings, proc("session"), proc("agent", role, "session"))
        raw["processes"][1]["agent"] = observed_agent or frozen["execution"]["agent"]
        raw["execution_mode"] = observed_mode or frozen["execution"]["mode"]
        for index, rep in enumerate(case["repetition_ids"]):
            work = {"stage": arm, "arm": arm, "repetition_ids": [rep]}
            run_id = f"{run}-{arm}-{rep}"
            attempts = ((run_id, 1, "completed"),)
            if arm == "candidate":
                timeouts = candidate_timeouts.get(rep, 0) if candidate_timeouts else 0
                if timeouts:
                    attempts = tuple(
                        (f"{run_id}-timeout-{n + 1}", 1 + n * 3, "timeout")
                        for n in range(timeouts)
                    )
                elif retry_candidate and index == 0:
                    attempts = ((run_id + "-timeout", 1, "timeout"), (run_id, 4, "completed"))

            retry_of = None
            for attempt, start, status in attempts:
                record = audited_record(
                    root, frozen, work, {"run_id": attempt}, outcome=outcome, raw=deepcopy(raw), start=start,
                )
                record.update(case_id=case["case_id"], execution_status=status, retry_of=retry_of)
                if status == "timeout":
                    record["visible_at"] = None
                    for proof in ("output", "judgment"):
                        del record["evidence"][proof]
                if case["input_sha256"] != digest({"file": 1}):
                    record["evidence"]["input"] = save(root, "training.input", {"file": 2})
                records.append(record)
                retry_of = record["attempt_id"]
    bundle = audit_bundle(root, frozen, records, "incomplete" if candidate_timeouts else None)
    if candidate_timeouts:
        bundle["series"][0]["ended_at"] = max(record["ended_at"] for record in records)
    return dict(bundle, synthetic=False)


class BaselineRegistryTests(unittest.TestCase):
    def test_comparison_checks_each_part_of_the_approved_contract(self) -> None:
        registry, catalog, profile, plan = registered_comparison(variant="manual")
        frozen = freeze(catalog, profile, plan, STAMP)
        trusted = contract(registry["baselines"][0], "holdout")
        self.assertEqual(problems(registry, frozen), [])
        self.assertTrue(trusted.matches(frozen))
        cases = (
            ("missing_baseline", ("quality_baseline_id",), "invented"),
            ("grader_changed", ("profile", "baseline", "grader_version"), "2"),
            ("grader_changed", ("candidate", "test_version"), "2"),
            ("metric_profile_changed", ("metric_profile", "criterion_id"), "another criterion"),
            ("experiment_changed", ("experiments", "baseline", "profile", "experiment_id"), "another experiment"),
            ("missing_experiment", ("experiments",), None),
            ("baseline_mismatch", ("profile", "baseline", "revision"), "a" * 40),
            ("baseline_mismatch", ("execution", "agent"), "qa:fe-tester"),
            ("baseline_mismatch", ("execution", "mode"), "automated"),
            ("baseline_mismatch", ("stop", "max_attempts_per_repetition"), 3),
            ("cases_changed", ("cases", 0, "input_sha256"), digest({"file": 99})),
            ("cases_changed", ("cases", 0, "case_version"), "another version"),
            ("cases_changed", ("cases", 0, "scope"), "informational"),
            ("cases_changed", ("cases", 0, "repetition_ids"), ["1", "2", "3"]),
            ("cases_changed", ("split",), "work"),
            ("insufficient_data", ("cases", 0, "repetition_ids"), ["1"]),
            ("threshold_mismatch", ("rules", 0, "max_regression"), 1),
        )
        for code, path, value in cases:
            with self.subTest(path=path):
                changed = deepcopy(frozen)
                field = changed
                for part in path[:-1]:
                    field = field[part]
                if value is None:
                    del field[path[-1]]
                else:
                    field[path[-1]] = value
                self.assertEqual([problem["code"] for problem in problems(registry, changed)], [code])
                if code in ("cases_changed", "insufficient_data", "threshold_mismatch") or path[0] == "stop":
                    self.assertFalse(trusted.matches(changed))

        withdrawn = switch(registry, target=TARGET, variant="manual", to=None,
                           approval_ref="withdraw", reason="replacement pending", at=WITHDRAWN)
        self.assertEqual([p["code"] for p in problems(withdrawn, frozen)], ["superseded_baseline"])

    def test_comparison_rejects_a_profile_other_than_the_one_approved(self) -> None:
        registry, catalog, profile, plan = registered_comparison()
        profile["profile_version"] += "-local"
        frozen = freeze(catalog, profile, plan, STAMP)

        self.assertEqual(
            problems(registry, frozen),
            [{"code": "baseline_mismatch", "field": "plan.profile_sha256"}],
        )

    def test_frontend_comparison_cannot_use_backend_baseline_id(self) -> None:
        registry, catalog, profile, plan = registered_comparison(target=TARGET)
        profile["metric_profiles"][FE_TARGET] = profile["metric_profiles"].pop(TARGET)
        plan["metric_profile_id"] = FE_TARGET
        plan["execution"]["agent"] = "qa:fe-tester"
        for rule in plan["rules"]:
            rule["source"]["metric_profile_id"] = FE_TARGET
        frozen = freeze(catalog, profile, plan, STAMP)

        self.assertEqual(
            problems(registry, frozen),
            [{"code": "missing_baseline", "field": "plan.quality_baseline_id"}],
        )

    def test_approval_replacement_restore_and_withdraw_keep_the_history(self) -> None:
        first = propose(*role_evidence())
        second = propose(*role_evidence(grader_version="2"))
        original = deepcopy(first)
        initial = approve(None, first, approval_ref="ticket #1", at=APPROVED)
        initial_id = f"{TARGET}/manual/{digest(first)[:12]}"
        newer = approve(initial, second, approval_ref="ticket #2", at=REPLACED)
        new_id = f"{TARGET}/manual/{digest(second)[:12]}"
        restored = switch(newer, target=TARGET, variant="manual", to=initial_id,
                          approval_ref="ticket #3", reason="check older version", at=RESTORED)
        withdrawn = switch(restored, target=TARGET, variant="manual", to=None,
                           approval_ref="ticket #4", reason="pause comparisons", at=WITHDRAWN)

        self.assertEqual(first, original)
        self.assertEqual([entry["baseline_id"] for entry in current(initial, TARGET)], [initial_id])
        self.assertEqual([entry["baseline_id"] for entry in current(newer, TARGET)], [new_id])
        self.assertEqual([entry["baseline_id"] for entry in current(restored, TARGET)], [initial_id])
        self.assertEqual(current(withdrawn, TARGET), [])
        self.assertEqual(withdrawn["baselines"], newer["baselines"])
        self.assertEqual([event["action"] for event in withdrawn["events"]],
                         ["approve", "approve", "restore", "withdraw"])
        self.assertEqual(withdrawn["events"][-1]["reason"], "pause comparisons")
        self.assertEqual(withdrawn["baselines"][0]["proposal"], original)
        validate(withdrawn)

    def test_boundary_marks_grader_case_and_stop_changes_but_not_arm_only_as_new_series(self) -> None:
        first = propose(*role_evidence())
        initial = approve(None, first, approval_ref="initial", at=APPROVED)
        different_revision = deepcopy(first)
        different_revision["arm"]["revision"] = "f" * 40
        updated = approve(initial, different_revision, approval_ref="revision", at=REPLACED)
        self.assertEqual(updated["baselines"][-1]["boundary"], ["arm"])
        self.assertFalse(updated["baselines"][-1]["new_series"])

        next_series = deepcopy(different_revision)
        next_series["arm"]["grader_version"] = "2"
        next_series["holdout_cases"][0]["case_sha256"] = "f" * 64
        updated = approve(updated, next_series, approval_ref="new series", at=RESTORED)
        self.assertEqual(updated["baselines"][-1]["boundary"], ["arm", "grader_version", "cases"])
        self.assertTrue(updated["baselines"][-1]["new_series"])

        more_attempts = deepcopy(next_series)
        more_attempts["stop"]["max_attempts_per_repetition"] = 3
        updated = approve(updated, more_attempts, approval_ref="more attempts", at=WITHDRAWN)
        entry = current(updated, TARGET)[0]
        self.assertEqual(entry["boundary"], ["stop"])
        self.assertTrue(entry["new_series"])

    def test_reordering_cases_does_not_start_a_new_series(self) -> None:
        proposal = propose(*role_evidence())
        registry = approve(None, proposal, approval_ref="initial", at=APPROVED)
        reordered = dict(proposal, calibration_cases=proposal["calibration_cases"][::-1],
                         holdout_cases=proposal["holdout_cases"][::-1])

        updated = approve(registry, reordered, approval_ref="reordered", at=REPLACED)
        entry = current(updated, TARGET)[0]
        self.assertEqual(entry["boundary"], [])
        self.assertFalse(entry["new_series"])

    def test_approval_after_withdraw_compares_to_the_previous_in_force_baseline(self) -> None:
        next_proposal = propose(*role_evidence(grader_version="2"))
        for variant in ("manual", "any"):
            with self.subTest(previous_variant=variant):
                first = propose(*role_evidence(variant=variant))
                registry = approve(None, first, approval_ref="initial", at=APPROVED)
                withdrawn = switch(registry, target=TARGET, variant=variant, to=None, approval_ref="withdraw",
                                   reason="pause comparisons", at=REPLACED)

                updated = approve(withdrawn, next_proposal, approval_ref="resume", at=RESTORED)
                entry = current(updated, TARGET)[0]
                self.assertEqual(entry["boundary"], ["arm", "grader_version"])
                self.assertTrue(entry["new_series"])

    def test_manual_approval_uses_newer_any_baseline_after_withdrawal(self) -> None:
        manual = propose(*role_evidence(variant="manual"))
        any_variant = propose(*role_evidence(variant="any", grader_version="2"))
        registry = approve(None, manual, approval_ref="manual", at=APPROVED)
        registry = switch(registry, target=TARGET, variant="manual", to=None, approval_ref="withdraw manual",
                          reason="merge variants", at=REPLACED)
        registry = approve(registry, any_variant, approval_ref="any", at=RESTORED)
        registry = switch(registry, target=TARGET, variant="any", to=None, approval_ref="withdraw any",
                          reason="split variants", at=WITHDRAWN)

        revised_manual = dict(manual, arm=dict(manual["arm"], revision="f" * 40))
        updated = approve(registry, revised_manual, approval_ref="revised manual", at=WITHDRAWN)
        entry = current(updated, TARGET)[0]
        self.assertEqual(entry["boundary"], ["arm", "grader_version"])
        self.assertTrue(entry["new_series"])

    def test_any_approval_uses_the_last_conflicting_variant_in_force(self) -> None:
        manual = propose(*role_evidence(variant="manual"))
        automated = propose(*role_evidence(variant="automated", grader_version="2"))
        registry = approve(None, manual, approval_ref="manual", at=APPROVED)
        registry = approve(registry, automated, approval_ref="automated", at=APPROVED)
        for variant in ("automated", "manual"):
            registry = switch(registry, target=TARGET, variant=variant, to=None, approval_ref="withdraw",
                              reason="merge variants", at=REPLACED)

        updated = approve(registry, propose(*role_evidence(variant="any")), approval_ref="any", at=RESTORED)
        entry = current(updated, TARGET)[0]
        self.assertEqual(entry["boundary"], ["arm", "grader_version"])
        self.assertTrue(entry["new_series"])

    def test_any_conflicts_with_either_specific_variant_only_while_active(self) -> None:
        proposals = {variant: propose(*role_evidence(variant=variant))
                     for variant in ("manual", "automated", "any")}
        initial = approve(None, proposals["manual"], approval_ref="manual", at=APPROVED)
        both = approve(initial, proposals["automated"], approval_ref="automated", at=REPLACED)
        self.assertEqual({entry["variant"] for entry in current(both, TARGET)}, {"manual", "automated"})
        with self.assertRaisesRegex(Invalid, "variant_conflict"):
            approve(both, proposals["any"], approval_ref="any", at=RESTORED)

        any_only = approve(None, proposals["any"], approval_ref="any", at=APPROVED)
        with self.assertRaisesRegex(Invalid, "variant_conflict"):
            approve(any_only, proposals["automated"], approval_ref="automated", at=REPLACED)
        any_id = current(any_only, TARGET)[0]["baseline_id"]
        withdrawn = switch(any_only, target=TARGET, variant="any", to=None, approval_ref="withdraw",
                           reason="split modes", at=REPLACED)
        manual = approve(withdrawn, proposals["manual"], approval_ref="manual", at=RESTORED)
        with self.assertRaisesRegex(Invalid, "variant_conflict"):
            switch(manual, target=TARGET, variant="any", to=any_id, approval_ref="restore",
                   reason="revert split", at=WITHDRAWN)

    def test_non_ready_and_mixed_synthetic_proposals_are_rejected(self) -> None:
        proposal = propose(*role_evidence())
        real = approve(None, propose(*role_evidence(synthetic=False)), approval_ref="real", at=APPROVED)
        with self.assertRaisesRegex(Invalid, "synthetic_mismatch"):
            approve(real, proposal, approval_ref="demo", at=REPLACED)
        for status in ("not_confirmed", "insufficient_data"):
            with self.subTest(status=status), self.assertRaisesRegex(Invalid, "proposal_not_ready"):
                approve(None, dict(proposal, status=status), approval_ref="invalid", at=APPROVED)

    def test_validate_rejects_modified_proposals_duplicate_entries_and_invalid_events(self) -> None:
        proposal = propose(*role_evidence())
        registry = approve(None, proposal, approval_ref="approved", at=APPROVED)
        weakened = deepcopy(registry)
        weakened["baselines"][0]["proposal"]["rules"][0]["max_regression"] = 1
        duplicate = dict(registry, baselines=registry["baselines"] * 2)
        unknown = dict(registry, events=[dict(registry["events"][0], baseline_id="unknown")])
        wrong_id = dict(registry, baselines=[dict(registry["baselines"][0], baseline_id="unknown")])
        backdated = switch(registry, target=TARGET, variant="manual", to=None, approval_ref="withdraw",
                           reason="pause comparisons", at=REPLACED)
        backdated["events"][-1]["at"] = COMPUTED
        for invalid, problem in ((weakened, "proposal_mismatch"), (duplicate, "duplicate_id"),
                                 (unknown, "unknown_baseline"), (wrong_id, "baseline_mismatch"),
                                 (backdated, "reversed_interval")):
            with self.subTest(problem=problem), self.assertRaisesRegex(Invalid, problem):
                validate(invalid)

    def test_exported_profile_and_rules_freeze_a_comparison(self) -> None:
        proposal = propose(*role_evidence())
        registry = approve(None, proposal, approval_ref="approved", at=APPROVED)
        entry = current(registry, TARGET)[0]
        baseline_id = entry["baseline_id"]
        catalog, _, plan = inputs()
        plan.update(
            variable={"kind": "plugin", "name": "qa"}, quality_baseline_id=baseline_id,
            metric_profile_id=TARGET, candidate=deepcopy(proposal["arm"]), rules=comparison_rules(entry),
        )
        plan["candidate"]["plugins"]["qa"]["sha256"] = "3" * 64
        profile = comparison_profile(entry)
        self.assertIs(profile["approved"], True)
        self.assertEqual(profile["profile_version"], baseline_id)
        self.assertEqual(set(profile["metric_profiles"]), {TARGET})
        frozen = freeze(catalog, profile, plan, REPLACED)
        self.assertEqual(frozen["quality_baseline_id"], baseline_id)
        self.assertEqual(frozen["differences"][0]["path"], "plugins.qa.sha256")
        self.assertNotIn("source", proposal["rules"][0])
