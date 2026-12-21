import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from eval_contract import Invalid, digest, freeze, loads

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
