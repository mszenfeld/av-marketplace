import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from eval_contract import Invalid, arms, case_sha256, digest, freeze, loads, validate_frozen
from eval_experiment import to_arm, validate_plan
from test_av_eval_experiment import NEON, google, role
from test_av_eval_experiment import profile as experiment_profile

STAMP = "2026-01-01T00:00:00Z"
CLI = Path(__file__).with_name("av_eval.py")


def inputs() -> tuple[dict, dict, dict]:
    case = {
        "case_id": "test",
        "case_version": "1",
        "task_id": "task",
        "task_version": "1",
        "family_id": "bug",
        "family_version": "1",
        "source_id": "fixture",
        "consent": "public",
        "initial_sha": "a" * 40,
        "input_sha256": digest({"file": 1}),
        "tools": ["read"],
        "limits": {"seconds": 30},
        "expected": "detect",
        "does_not_prove": "general accuracy",
    }
    catalog = {
        "kind": "catalog",
        "schema_version": 1,
        "catalog_version": "1",
        "cases": [case],
        "families": [{"family_id": "bug", "split": "holdout"}],
    }
    arm = {
        "edition": "omp",
        "harness_version": "1",
        "revision": "b" * 40,
        "plugins": {"review": {"version": "1", "sha256": "c" * 64}},
        "instructions_sha256": "d" * 64,
        "config_sha256": "e" * 64,
        "test_version": "1",
        "grader_version": "1",
        "uses_model": True,
        "roles": [
            {
                "role": "reviewer",
                "requested_model": "a",
                "reasoning": "high",
                "producer": "p",
                "operator": "o",
                "billing_source": "subscription",
            }
        ],
    }
    metrics = {
        "version": "1",
        "work_unit": "review",
        "start_event": "started_at",
        "end_event": "visible_at",
        "criterion_id": "detect",
        "p95_min_n": 20,
        "aggregation": "ratio",
        "metrics": {
            "success_rate": {
                "direction": "higher",
                "unit": "fraction",
                "category": "quality",
            }
        },
    }
    profile = {
        "kind": "profile",
        "schema_version": 1,
        "approved": True,
        "profile_version": "1",
        "quality_baseline_id": "approved",
        "baseline": arm,
        "metric_profiles": {"quality": metrics},
    }
    threshold = {
        "edition": "omp",
        "quality_baseline_id": "approved",
        "metric_profile_id": "quality",
    }
    plan = {
        "kind": "plan",
        "schema_version": 1,
        "series_id": "run",
        "goal": "compare",
        "level": "L1",
        "variable": {"kind": "model", "name": "reviewer"},
        "quality_baseline_id": "approved",
        "git_base_sha": "f" * 40,
        "candidate_id": "new",
        "candidate_sha": arm["revision"],
        "candidate": deepcopy(arm),
        "metric_profile_id": "quality",
        "split": "holdout",
        "cases": [
            {
                "case_id": "test",
                "case_version": "1",
                "repetition_ids": ["1"],
                "scope": "required",
            }
        ],
        "stop": {"max_attempts_per_repetition": 2, "time": None, "cost": None},
        "rules": [
            {
                "metric": "success_rate",
                "scope": "required",
                "unit": "fraction",
                "direction": "higher",
                "max_regression": 0,
                "source": threshold,
            }
        ],
    }
    plan["candidate"]["roles"][0]["requested_model"] = "b"
    return catalog, profile, plan


def configured_arm(experiment: dict, uses: list[str], arm: dict) -> dict:
    return to_arm(
        experiment,
        uses,
        **{
            key: arm[key]
            for key in ("revision", "plugins", "instructions_sha256", "test_version", "grader_version")
        },
    )


def single_arm_inputs(edition: str = "omp") -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    catalog["families"][0]["split"] = "calibration"
    profile.update(approved=False, baseline=None)
    del profile["quality_baseline_id"]
    for key in ("quality_baseline_id", "variable", "rules"):
        del plan[key]
    plan.update(purpose="single_arm", split="calibration")
    if edition == "omp":
        experiment = experiment_profile()
        uses = ["default"]
        plan["candidate"] = configured_arm(experiment, uses, plan["candidate"])
        plan["experiments"] = {"candidate": {"profile": experiment, "uses": uses}}
    else:
        plan["candidate"]["edition"] = edition
    return catalog, profile, plan


def tester_execution_inputs() -> tuple[dict, dict, dict]:
    catalog, profile, plan = single_arm_inputs()
    target = "qa-scenario:fe-tester"
    profile["metric_profiles"][target] = profile["metric_profiles"].pop("quality")
    plan.update(metric_profile_id=target, execution={"agent": "qa:fe-tester", "mode": "automated"})
    experiment = plan["experiments"]["candidate"]
    settings = experiment["profile"]
    settings["roles"]["tester"] = settings["roles"]["default"]
    experiment["uses"] = ["tester"]
    plan["candidate"] = configured_arm(settings, experiment["uses"], plan["candidate"])
    return catalog, profile, plan


def role_comparison_inputs(name: str = "plan") -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    baseline = experiment_profile()
    candidate = deepcopy(baseline)
    candidate["routes"]["google"] = google()
    group = "agents" if ":" in name else "roles"
    if group == "agents":
        baseline["agents"][name] = dict(baseline["roles"]["plan"])
    candidate[group][name] = role(NEON, "google", "google", "xhigh")
    uses = [name]
    plan["experiments"] = {
        "baseline": {"profile": baseline, "uses": uses},
        "candidate": {"profile": candidate, "uses": uses},
    }
    profile["baseline"] = configured_arm(baseline, uses, profile["baseline"])
    plan["candidate"] = configured_arm(candidate, uses, plan["candidate"])
    plan["variable"] = {"kind": "role", "name": name}
    return catalog, profile, plan


def experiment_comparison_inputs(
    kind: str, *, changed: bool = True,
) -> tuple[dict, dict, dict]:
    catalog, profile, plan = inputs()
    baseline = experiment_profile()
    candidate = deepcopy(baseline)
    if changed:
        if kind == "harness":
            candidate["harness_version"] = "19.5.0"
        else:
            candidate["roles"]["default"]["reasoning"] = "low"
            candidate["roles"]["plan"]["reasoning"] = "xhigh"
    uses = ["default", "plan"]
    profile["baseline"] = configured_arm(baseline, uses, profile["baseline"])
    plan["candidate"] = configured_arm(candidate, uses, plan["candidate"])
    plan["experiments"] = {
        "baseline": {"profile": baseline, "uses": uses},
        "candidate": {"profile": candidate, "uses": uses},
    }
    plan["variable"] = {"kind": kind, "name": "omp" if kind == "harness" else "roles"}
    return catalog, profile, plan


class FreezeTests(unittest.TestCase):
    def test_digest_and_expanded_plan(self) -> None:
        catalog, profile, plan = inputs()
        frozen = freeze(catalog, profile, plan, STAMP)
        self.assertEqual(
            frozen["cases"][0]["input_sha256"], catalog["cases"][0]["input_sha256"]
        )
        self.assertEqual(frozen["differences"][0]["after"], "b")
        self.assertEqual(frozen["purpose"], "omp_quality")
        self.assertEqual(
            frozen, freeze(dict(reversed(catalog.items())), profile, plan, STAMP)
        )
        plan["cases"][0]["repetition_ids"].append("2")
        self.assertNotEqual(
            frozen["plan_sha256"], freeze(catalog, profile, plan, STAMP)["plan_sha256"]
        )

    def test_single_arm_round_trip_without_an_approved_baseline(self) -> None:
        for edition in ("omp", "claude"):
            with self.subTest(edition=edition):
                frozen = freeze(*single_arm_inputs(edition), STAMP)
                validate_frozen(frozen)
                validate_plan(frozen)
                self.assertEqual(arms(frozen), ("candidate",))
                self.assertEqual(set(frozen["arm_sha256"]), {"candidate"})
                self.assertEqual(frozen["metric_profile"]["metrics"]["success_rate"]["unit"], "fraction")
                self.assertEqual(frozen["family_splits"]["bug"], "calibration")
                for field in ("quality_baseline_id", "rules", "variable", "calibration"):
                    self.assertNotIn(field, frozen)

    def test_calibration_rejects_comparison_fields_or_missing_experiment(self) -> None:
        for key in ("quality_baseline_id", "rules", "variable", "calibration", "experiments"):
            with self.subTest(key=key):
                catalog, profile, plan = single_arm_inputs()
                if key == "experiments":
                    del plan[key]
                else:
                    plan[key] = inputs()[2].get(key, [])
                expected = "missing_experiment" if key == "experiments" else "unexpected_field"
                with self.assertRaisesRegex(Invalid, expected):
                    freeze(catalog, profile, plan, STAMP)

    def test_single_arm_still_validates_metric_definitions_and_case_scope(self) -> None:
        catalog, profile, plan = single_arm_inputs()
        profile["metric_profiles"]["quality"]["metrics"]["success_rate"]["unit"] = "count"
        with self.assertRaisesRegex(Invalid, "success_rate"):
            freeze(catalog, profile, plan, STAMP)

        catalog, profile, plan = single_arm_inputs()
        catalog["families"][0]["split"] = plan["split"] = "work"
        with self.assertRaisesRegex(Invalid, "split_conflict"):
            freeze(catalog, profile, plan, STAMP)

        catalog, profile, plan = single_arm_inputs()
        plan["cases"].append(dict(plan["cases"][0], case_id="extra", scope="informational"))
        catalog["cases"].append(dict(catalog["cases"][0], case_id="extra"))
        with self.assertRaisesRegex(Invalid, "plan.scope"):
            freeze(catalog, profile, plan, STAMP)

    def test_holdout_binds_the_gates_to_a_single_arm_frozen_plan(self) -> None:
        catalog, profile, plan = single_arm_inputs()
        catalog["families"][0]["split"] = plan["split"] = "holdout"
        plan["baseline_gates_sha256"] = digest("gates")
        frozen = freeze(catalog, profile, plan, STAMP)
        validate_frozen(frozen)
        self.assertEqual(frozen["split"], "holdout")
        frozen["baseline_gates_sha256"] = digest("different gates")
        with self.assertRaisesRegex(Invalid, "plan_mismatch"):
            validate_frozen(frozen)

    def test_freeze_rejects_an_execution_agent_that_does_not_match_the_target(self) -> None:
        catalog, profile, plan = tester_execution_inputs()
        plan["execution"]["agent"] = "qa:be-tester"
        with self.assertRaisesRegex(Invalid, r"target_mismatch: plan\.execution\.agent"):
            freeze(catalog, profile, plan, STAMP)

    def test_freeze_identifies_workflows_without_a_single_target_agent(self) -> None:
        for target, agent in (
            ("code-review-omp:code-review", "code-review-omp:code-review"),
            ("delivery-scenario:delivery", "delivery-scenario:delivery"),
            ("fix-hidden-tests:fix", "code-review:fix"),
        ):
            with self.subTest(target=target):
                catalog, profile, plan = single_arm_inputs()
                profile["metric_profiles"][target] = profile["metric_profiles"].pop("quality")
                plan.update(metric_profile_id=target, execution={"agent": agent, "mode": "manual"})
                experiment = plan["experiments"]["candidate"]
                experiment["uses"] = list(experiment["profile"]["roles"])
                plan["candidate"] = configured_arm(experiment["profile"], experiment["uses"], plan["candidate"])

                with self.assertRaisesRegex(Invalid, r"^unsupported_target: plan\.execution\.agent$"):
                    freeze(catalog, profile, plan, STAMP)

    def test_execution_requires_an_experiment_that_uses_the_target_role(self) -> None:
        catalog, profile, plan = tester_execution_inputs()
        frozen = freeze(catalog, profile, plan, STAMP)
        del frozen["experiments"]
        with self.assertRaisesRegex(Invalid, r"missing_experiment: plan\.experiments"):
            validate_plan(frozen)

        experiment = plan["experiments"]["candidate"]
        experiment["uses"] = ["default"]
        plan["candidate"] = configured_arm(experiment["profile"], experiment["uses"], plan["candidate"])
        frozen = freeze(catalog, profile, plan, STAMP)
        with self.assertRaisesRegex(Invalid, r"target_mismatch: plan\.experiments\.candidate\.uses"):
            validate_plan(frozen)

    def test_unfinished_rate_has_a_fixed_blocking_metric_definition(self) -> None:
        for key, value in (
            ("category", "time"), ("direction", "higher"),
            ("unit", "count"), ("aggregation", "sum"),
        ):
            with self.subTest(key=key):
                catalog, profile, plan = single_arm_inputs()
                spec = dict(category="quality", direction="lower", unit="fraction")
                profile["metric_profiles"]["quality"]["metrics"]["unfinished_rate"] = spec
                validate_frozen(freeze(catalog, profile, plan, STAMP))
                spec[key] = value
                with self.assertRaisesRegex(Invalid, "unfinished_rate"):
                    freeze(catalog, profile, plan, STAMP)

    def test_case_identity_ignores_selection_but_binds_input_and_evaluation_conditions(self) -> None:
        case, = freeze(*single_arm_inputs(), STAMP)["cases"]
        reference = case_sha256(case)
        self.assertEqual(case_sha256(dict(case, repetition_ids=["8"], scope="informational")), reference)
        for key, value in (
            ("input_sha256", digest("different input")), ("initial_sha", "b" * 40),
            ("family_id", "other"), ("task_id", "other"), ("tools", []),
            ("limits", {"seconds": 2}), ("expected", "different result"),
        ):
            with self.subTest(key=key):
                self.assertNotEqual(case_sha256(case | {key: value}), reference)

    def test_role_changes_model_and_reasoning_or_agent_override(self) -> None:
        for name in ("plan", "qa:test-planner"):
            with self.subTest(name=name):
                catalog, profile, plan = role_comparison_inputs(name)
                frozen = freeze(catalog, profile, plan, STAMP)
                validate_frozen(frozen)
                validate_plan(frozen)
                changes = {row["path"]: row["after"] for row in frozen["differences"]}
                group = "agents" if ":" in name else "roles"
                self.assertEqual(changes[f"{group}.{name}.reasoning"], "xhigh")
                self.assertEqual(changes[f"{group}.{name}.model"], NEON)
                self.assertEqual(changes["routes.google"]["hosts"], google()["hosts"])
                plan["variable"]["kind"] = "model"
                with self.assertRaisesRegex(Invalid, "second_variable"):
                    freeze(catalog, profile, plan, STAMP)
                plan["variable"]["kind"] = "role"
                del plan["experiments"]
                with self.assertRaisesRegex(Invalid, "missing_experiment"):
                    freeze(catalog, profile, plan, STAMP)

    def test_harness_changes_only_the_version(self) -> None:
        catalog, profile, plan = experiment_comparison_inputs("harness")
        frozen = freeze(catalog, profile, plan, STAMP)
        validate_frozen(frozen)
        validate_plan(frozen)
        self.assertEqual(frozen["differences"], [
            {"path": "harness_version", "before": "19.4.0", "after": "19.5.0"},
        ])

        plan["experiments"]["candidate"]["profile"]["experiment_id"] = "new-version"
        validate_plan(freeze(catalog, profile, plan, STAMP))

    def test_harness_rejects_additional_changes(self) -> None:
        for field in ("observed_role", "unused_role", "tools", "plugin"):
            with self.subTest(field=field):
                catalog, profile, plan = experiment_comparison_inputs("harness")
                candidate = plan["experiments"]["candidate"]
                experiment = candidate["profile"]
                if field in ("observed_role", "unused_role"):
                    name = "plan" if field == "observed_role" else "executor"
                    experiment["roles"][name]["reasoning"] = "low"
                elif field == "tools":
                    experiment["tools"]["read"] = False
                else:
                    plan["candidate"]["plugins"]["review"]["version"] = "2"
                plan["candidate"] = configured_arm(
                    experiment, candidate["uses"], plan["candidate"],
                )

                with self.assertRaisesRegex(Invalid, "second_variable"):
                    if field in ("unused_role", "tools"):
                        validate_plan(freeze(catalog, profile, plan, STAMP))
                    else:
                        freeze(catalog, profile, plan, STAMP)

    def test_configuration_changes_two_roles_together(self) -> None:
        frozen = freeze(*experiment_comparison_inputs("configuration"), STAMP)
        validate_frozen(frozen)
        validate_plan(frozen)
        self.assertEqual(frozen["differences"], [
            {"path": "roles.default.reasoning", "before": "high", "after": "low"},
            {"path": "roles.plan.reasoning", "before": "max", "after": "xhigh"},
        ])

    def test_configuration_includes_unprojected_agent_overrides_and_routes(self) -> None:
        catalog, profile, plan = experiment_comparison_inputs("configuration", changed=False)
        before, after = (
            plan["experiments"][arm]["profile"] for arm in ("baseline", "candidate")
        )
        agent = "qa:test-planner"
        before["agents"][agent] = dict(before["roles"]["plan"])
        after["agents"][agent] = dict(after["roles"]["plan"], reasoning="low")
        after["routes"]["codex"]["variant"] = "fast"
        after["routes"]["google"] = google()

        frozen = freeze(catalog, profile, plan, STAMP)
        validate_frozen(frozen)
        validate_plan(frozen)
        self.assertEqual(frozen["differences"], [
            {"path": "agents.qa:test-planner.reasoning", "before": "max", "after": "low"},
            {
                "path": "routes.codex",
                "before": before["routes"]["codex"],
                "after": after["routes"]["codex"],
            },
            {"path": "routes.google", "before": None, "after": google()},
        ])

    def test_configuration_rejects_changes_to_shared_environment(self) -> None:
        for field, value in (("harness_version", "19.5.0"), ("tools", {"read": False})):
            with self.subTest(field=field):
                catalog, profile, plan = experiment_comparison_inputs("configuration", changed=False)
                candidate = plan["experiments"]["candidate"]
                candidate["profile"][field] = value
                plan["candidate"] = configured_arm(
                    candidate["profile"], candidate["uses"], plan["candidate"],
                )
                with self.assertRaisesRegex(Invalid, "second_variable"):
                    freeze(catalog, profile, plan, STAMP)

    def test_configuration_cannot_add_role_or_override_names(self) -> None:
        for group, name in (("roles", "tester"), ("agents", "qa:test-planner")):
            with self.subTest(group=group):
                catalog, profile, plan = experiment_comparison_inputs("configuration")
                candidate = plan["experiments"]["candidate"]["profile"]
                candidate[group][name] = dict(candidate["roles"]["plan"])
                frozen = freeze(catalog, profile, plan, STAMP)
                with self.assertRaisesRegex(Invalid, "second_variable"):
                    validate_plan(frozen)

    def test_harness_and_configuration_require_a_change(self) -> None:
        for kind in ("harness", "configuration"):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(Invalid, "no_change"):
                    freeze(*experiment_comparison_inputs(kind, changed=False), STAMP)

    def test_harness_and_configuration_require_both_experiments(self) -> None:
        for kind in ("harness", "configuration"):
            for arm in (None, "baseline", "candidate"):
                with self.subTest(kind=kind, missing=arm):
                    catalog, profile, plan = experiment_comparison_inputs(kind)
                    if arm is None:
                        del plan["experiments"]
                    else:
                        del plan["experiments"][arm]
                    with self.assertRaisesRegex(Invalid, "missing_experiment"):
                        freeze(catalog, profile, plan, STAMP)

    def test_harness_and_configuration_are_omp_only_and_have_fixed_names(self) -> None:
        for kind in ("harness", "configuration"):
            with self.subTest(kind=kind):
                catalog, profile, plan = experiment_comparison_inputs(kind)
                plan["purpose"] = "claude_control"
                with self.assertRaisesRegex(Invalid, r"invalid_field: plan\.variable\.kind"):
                    freeze(catalog, profile, plan, STAMP)

                del plan["purpose"]
                plan["variable"]["name"] = "wrong"
                with self.assertRaisesRegex(Invalid, r"invalid_field: plan\.variable\.name"):
                    freeze(catalog, profile, plan, STAMP)

    def test_model_comparison_rejects_route_changes_outside_the_arm(self) -> None:
        catalog, profile, plan = inputs()
        baseline = experiment_profile()
        baseline["roles"]["plan"]["route"] = "dedicated"
        baseline["routes"]["dedicated"] = deepcopy(baseline["routes"]["claude"])
        candidate = deepcopy(baseline)
        candidate["roles"]["plan"]["model"] = "anthropic/claude-opus-5-5"
        candidate_route = candidate["routes"]["dedicated"]
        candidate_route.update(operator="another-operator", billing_source="payg")
        uses = ["plan"]
        plan["experiments"] = {
            "baseline": {"profile": baseline, "uses": uses},
            "candidate": {"profile": candidate, "uses": uses},
        }
        profile["baseline"] = configured_arm(baseline, uses, profile["baseline"])
        plan["candidate"] = configured_arm(candidate, uses, plan["candidate"])
        plan["variable"] = {"kind": "model", "name": "plan"}

        validate_plan(freeze(catalog, profile, plan, STAMP))

        candidate_route["variant"] = "fast"
        frozen = freeze(catalog, profile, plan, STAMP)
        with self.assertRaisesRegex(Invalid, "second_variable"):
            validate_plan(frozen)

        plan["variable"]["kind"] = "role"
        frozen = freeze(catalog, profile, plan, STAMP)
        validate_plan(frozen)
        self.assertIn(
            {
                "path": "routes.dedicated",
                "before": baseline["routes"]["dedicated"],
                "after": candidate_route,
            },
            frozen["differences"],
        )

    def test_experiment_backed_plugin_comparison_keeps_both_profiles_fixed(self) -> None:
        catalog, profile, plan = role_comparison_inputs()
        baseline = plan["experiments"]["baseline"]
        plan["experiments"]["candidate"] = deepcopy(baseline)
        plan["candidate"] = deepcopy(profile["baseline"])
        plan["candidate"]["plugins"]["review"]["version"] = "2"
        plan["variable"] = {"kind": "plugin", "name": "review"}
        frozen = freeze(catalog, profile, plan, STAMP)
        validate_plan(frozen)
        self.assertEqual(frozen["differences"], [
            {"path": "plugins.review.version", "before": "1", "after": "2"}
        ])

        plan["experiments"]["candidate"]["profile"]["routes"]["codex"]["variant"] = "fast"
        frozen = freeze(catalog, profile, plan, STAMP)
        with self.assertRaisesRegex(Invalid, "second_variable"):
            validate_plan(frozen)

    def test_experiment_comparison_rejects_second_role_and_wrong_arm_projection(self) -> None:
        catalog, profile, plan = role_comparison_inputs()
        plan["candidate"]["roles"][0]["operator"] = "not-the-approved-operator"
        with self.assertRaisesRegex(Invalid, "experiment_mismatch"):
            validate_plan(freeze(catalog, profile, plan, STAMP))

        catalog, profile, plan = role_comparison_inputs()
        plan["experiments"]["candidate"]["profile"]["roles"]["executor"]["reasoning"] = "low"
        with self.assertRaisesRegex(Invalid, "second_variable"):
            validate_plan(freeze(catalog, profile, plan, STAMP))

    def test_role_can_change_only_the_variant_of_its_route(self) -> None:
        catalog, profile, plan = role_comparison_inputs()
        baseline = plan["experiments"]["baseline"]
        plan["experiments"]["candidate"] = deepcopy(baseline)
        plan["candidate"] = deepcopy(profile["baseline"])
        for entry in plan["experiments"].values():
            entry["profile"]["roles"]["plan"]["route"] = "dedicated"
            entry["profile"]["routes"]["dedicated"] = deepcopy(entry["profile"]["routes"]["claude"])
        plan["experiments"]["candidate"]["profile"]["routes"]["dedicated"]["variant"] = "fast"
        frozen = freeze(catalog, profile, plan, STAMP)
        validate_plan(frozen)
        self.assertEqual([row["path"] for row in frozen["differences"]], ["routes.dedicated"])

    def test_existing_claude_control_plan_identity_is_unchanged(self) -> None:
        catalog, profile, plan = inputs()
        profile["baseline"]["edition"] = "claude"
        plan["candidate"]["edition"] = "claude"
        plan["rules"][0]["source"]["edition"] = "claude"
        plan["purpose"] = "claude_control"
        self.assertEqual(
            freeze(catalog, profile, plan, STAMP)["plan_sha256"],
            "c6eb03a29cf4035af917d6517ceaf6b9401227a56aa119c0cff4eaeb32985ed7",
        )

    def test_plugin_without_model(self) -> None:
        catalog, profile, plan = inputs()
        for arm in (profile["baseline"], plan["candidate"]):
            arm.update(uses_model=False, roles=[])
        plan.update(
            variable={"kind": "plugin", "name": "review"}, candidate_sha="0" * 40
        )
        plan["candidate"].update(
            revision="0" * 40, plugins={"review": {"version": "2", "sha256": "1" * 64}}
        )
        self.assertEqual(len(freeze(catalog, profile, plan, STAMP)["differences"]), 3)

    def test_rejects_unfair_or_ambiguous_plans(self) -> None:
        for change in [
            lambda c, p, s: p.update(approved=False),
            lambda c, p, s: c["cases"][0].pop("consent"),
            lambda c, p, s: c["cases"][0].update(consent="denied"),
            lambda c, p, s: s["candidate"].update(edition="claude"),
            lambda c, p, s: s["candidate"]["roles"][0].update(reasoning="low"),
            lambda c, p, s: s["rules"][0]["source"].update(edition="claude"),
            lambda c, p, s: s["rules"][0].update(max_regression=False),
            lambda c, p, s: s["cases"][0]["repetition_ids"].append("1"),
            lambda c, p, s: s.update(rules=[]),
            lambda c, p, s: s.update(level="1"),
            lambda c, p, s: c["families"].append({"family_id": "bug", "split": "work"}),
        ]:
            args = inputs()
            change(*args)
            with self.subTest(change=change), self.assertRaises(Invalid):
                freeze(*args, STAMP)

    def test_common_fingerprint_keeps_fixed_reasoning(self) -> None:
        catalog, profile, plan = inputs()
        before = freeze(catalog, profile, plan, STAMP)
        for arm in (profile["baseline"], plan["candidate"]):
            arm["roles"][0]["reasoning"] = "low"
        after = freeze(catalog, profile, plan, STAMP)
        self.assertNotEqual(before["common_sha256"], after["common_sha256"])

    def test_builtin_cost_cannot_be_the_only_quality_gate(self) -> None:
        catalog, profile, plan = inputs()
        profile["metric_profiles"]["quality"]["metrics"] = {
            "cost": {
                "direction": "lower",
                "category": "quality",
                "unit": "USD",
                "basis": "tariff",
                "aggregation": "sum",
            }
        }
        plan["rules"][0].update(metric="cost", unit="USD", direction="lower")
        with self.assertRaises(Invalid):
            freeze(catalog, profile, plan, STAMP)

    def test_unused_version_cannot_leak_across_splits(self) -> None:
        catalog, profile, plan = inputs()
        catalog["families"].append({"family_id": "other", "split": "work"})
        catalog["cases"].append(
            dict(catalog["cases"][0], family_id="other", case_version="2")
        )
        with self.assertRaisesRegex(Invalid, "split_conflict"):
            freeze(catalog, profile, plan, STAMP)

    def test_invalid_json(self) -> None:
        for raw in ['{"x":1,"x":2}', "NaN", "Infinity", "-Infinity"]:
            with self.assertRaises(Invalid):
                loads(raw)

    def test_cli_never_overwrites_or_creates_partial_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cmd = [sys.executable, str(CLI), "freeze", "--out", str(root / "lock")]
            for doc in inputs():
                path = root / doc["kind"]
                path.write_text(json.dumps(doc))
                cmd.extend(["--" + doc["kind"], str(path)])

            def run() -> int:
                return subprocess.run(cmd, capture_output=True, check=False).returncode

            self.assertEqual(run(), 0)
            original = (root / "lock").read_bytes()
            self.assertEqual(run(), 2)
            self.assertEqual((root / "lock").read_bytes(), original)
            (root / "lock").unlink()
            (root / "profile").write_text("{}")
            self.assertEqual(run(), 2)
            self.assertFalse((root / "lock").exists())
