import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import av_l0
from eval_baseline import approve, switch
from eval_contract import Invalid, encode, freeze, loads
from eval_ready import (
    Evidence, assess, bundle_evidence, changes, identity, judge,
    l0_evidence, package, readiness, revision, scope_document, unit, validate_index,
)
from eval_scope import validate_scope
from eval_select import MODEL_DOCS, select
from l0_replay import export_tree, load_index
from l0_result import Recordings, Run, finish, prepare, stamp
from test_av_eval_baseline import (
    APPROVED, FE_TARGET, FIX_AUTO, REPLACED, WITHDRAWN, comparison_bundle, registered_comparison,
)
from test_av_eval_calibration import TARGET
from test_av_eval_contract import STAMP, inputs
from test_av_eval_evidence import save, trial
from test_av_l0_cli import git

SCRIPTS = Path(__file__).resolve().parent
CODE = "plugins/code-review/commands/review.md"
PLAN = "omp/native/plan-review/extensions/plan-review.ts"
IMPLEMENTER = "plugins-omp/delivery/agents/implementer.md"
QA = "plugins-omp/qa/agents/be-tester.md"
QA_FE = "plugins-omp/qa/agents/fe-tester.md"
FIX = "fix-hidden-tests:fix"
FIX_AGENT = "plugins-omp/code-review/agents/fix-auto.md"
COMPARE = "code-review-eval:code-review"
REPLAY = "plan-review-replay:plan-review"
REVIEWERS = "plan-review-reviewers:reviewer"
PLANNER = "planning-scenario:planner"
DELIVERY = "delivery-scenario:delivery"
DEBUG = "debug-scenario:debug"
L0 = "l0:rules"


def note(model: str) -> str:
    return f"```yaml\nmodelRoles:\n  advisor: {model}\n```\n"


def state(row: dict) -> tuple[str, str | None]:
    return row["state"], row["reason"]


class ReadyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.base = self.commit("base", {CODE: "before", PLAN: "before", IMPLEMENTER: "before", "README.md": "before"})
        self.head = self.commit("candidate", {CODE: "after"})
        self.roots = {"r": self.root}
        self.proof = save(self.root, "work.json", {"assessed": True})

    def commit(self, message: str, files: dict[str, str]) -> str:
        for name, body in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD")

    def entry(self, target: str = COMPARE, **fields: object) -> dict:
        edition, acceptance = {
            COMPARE: ("claude", None), REPLAY: ("none", None), REVIEWERS: ("omp", None),
            DELIVERY: ("omp", {"passed": 2, "required": 2}),
            PLANNER: ("omp", {"passed": 2, "required": 2}),
            TARGET: ("omp", {"passed": 2, "required": 2}),
            FE_TARGET: ("omp", {"passed": 2, "required": 2}),
        }[target]
        return {
            "id": "compare", "target": target, "edition": edition,
            "candidate_sha": self.head, "baseline_id": "approved",
            "configuration": {"roles": {}, "models": [], "harness": []},
            "completed_at": STAMP, "scope": {"complete": True, "detail": "full cohort"},
            "acceptance": acceptance, "verdict": "PASS", "blocking_failed": False,
            "regressions": [], "reasons": [], "files": [self.proof], **fields,
        }

    def proof_state(self, target: str, *entries: dict, base: str | None = None,
                    head: str | None = None, waivers: dict | None = None, **evidence: object) -> dict:
        subject = unit(self.repo, base or self.base, head or self.head, waivers)
        selection = select(changes(subject.merge_base, subject.head))
        requirement = next(row for row in selection["requirements"] if row["id"] == target)
        return judge(requirement, subject, Evidence(roots=self.roots, entries=list(entries), **evidence))

    def test_judgment_order_and_regression_precedence(self) -> None:
        cases = (
            ({"edition": "omp", "candidate_sha": "0" * 40}, ("error", "wrong_edition")),
            ({"candidate_sha": "0" * 40}, ("error", "unknown_revision")),
            ({"candidate_sha": self.base}, ("stale", "inputs_changed")),
            ({"files": [dict(self.proof, path="missing")]}, ("error", "evidence_missing")),
            ({"files": [dict(self.proof, sha256="0" * 64)]}, ("error", "evidence_mismatch")),
            ({"scope": {"complete": False}, "verdict": "FAIL", "blocking_failed": True}, ("incomplete", "partial_scope")),
            ({"verdict": "INCOMPLETE", "blocking_failed": True}, ("incomplete", "verdict_incomplete")),
            ({"verdict": "FAIL", "blocking_failed": True}, ("regression", "blocking_rule")),
            ({"verdict": "FAIL"}, ("regression", "unidentified")),
            ({"verdict": "FAIL", "regressions": ["latency"]}, ("regression", "metrics")),
            ({"reasons": ["recomputed_differs"]}, ("checked", None)),
            ({}, ("checked", None)),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.assertEqual(state(self.proof_state(COMPARE, self.entry(**fields))), expected)
        row = self.proof_state(COMPARE, self.entry(id="fail", verdict="FAIL", regressions=["latency"]), self.entry(id="pass"))
        self.assertEqual((row["state"], row["basis"]["id"], row["rejected"][0]["state"]), ("regression", "fail", "checked"))
        self.assertEqual(state(self.proof_state(COMPARE)), ("missing", "no_evidence"))

    def test_matched_failure_with_unverifiable_evidence_outranks_passes(self) -> None:
        self.head = self.commit("Delivery inputs", {IMPLEMENTER: "after"})
        reused = self.entry(DELIVERY, id="older-pass")
        self.head = self.commit("same trial inputs", {"README.md": "after"})
        checked = self.entry(DELIVERY, id="current-pass")
        for proof, reason in (
            (dict(self.proof, path="missing"), "evidence_missing"),
            (dict(self.proof, sha256="0" * 64), "evidence_mismatch"),
        ):
            for fields in (
                {"verdict": "FAIL"},
                {"blocking_failed": True},
                {"acceptance": {"passed": 1, "required": 2}},
            ):
                with self.subTest(reason=reason, fields=fields):
                    fail = self.entry(DELIVERY, id="failed", files=[proof], **fields)
                    row = self.proof_state(DELIVERY, checked, reused, fail)
                    self.assertEqual((row["state"], row["reason"], row["basis"]["id"]), ("error", reason, "failed"))

    def test_non_regression_states_follow_their_precedence(self) -> None:
        old = self.entry(id="reused")
        self.head = self.commit("same trial inputs", {"README.md": "after"})
        evidence = [
            self.entry(id="stale", candidate_sha=self.base),
            self.entry(id="incomplete", verdict="INCOMPLETE"),
            self.entry(id="error", candidate_sha="0" * 40, verdict="FAIL"),
            old,
            self.entry(id="checked"),
        ]
        for count, expected in enumerate(("stale", "incomplete", "error", "reused", "checked"), 1):
            with self.subTest(state=expected):
                row = self.proof_state(COMPARE, *evidence[:count])
                self.assertEqual((row["state"], row["basis"]["id"]), (expected, expected))

    def test_unrecognized_gitlink_is_a_change_not_an_empty_range(self) -> None:
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{self.base},vendor")
        git(self.repo, "commit", "-qm", "register gitlink")
        head = git(self.repo, "rev-parse", "HEAD")
        result = readiness(unit(self.repo, self.head, head), Evidence(), "pr")
        self.assertEqual(result["units"][0]["unknown"], ["vendor"])

    def test_only_matching_inputs_are_reusable(self) -> None:
        old = self.entry()
        self.head = self.commit("tests only", {"plugins/code-review/tests/review.json": "test"})
        self.assertEqual(state(self.proof_state(COMPARE, old)), ("reused", None))
        self.head = self.commit("one byte", {CODE: "after!"})
        self.assertEqual(state(self.proof_state(COMPARE, old)), ("stale", "inputs_changed"))
        self.head = self.commit("restore", {CODE: "after"})
        self.assertEqual(state(self.proof_state(COMPARE, old)), ("reused", None))
        broken = self.commit("revert", {CODE: "before"})
        fixed = self.commit("fix", {CODE: "after"})
        self.assertEqual(state(self.proof_state(COMPARE, self.entry(candidate_sha=fixed), base=self.head, head=broken)),
                         ("stale", "inputs_changed"))
        self.assertEqual(state(self.proof_state(COMPARE, self.entry(candidate_sha=broken, verdict="FAIL"), base=broken, head=fixed)),
                         ("stale", "inputs_changed"))

    def test_overview_releases_keep_review_evidence(self) -> None:
        manifest = "plugins/code-review/.claude-plugin/plugin.json"
        overview = "plugins/code-review/skills/overview-format"
        skill = "---\nname: overview-format\n---\n\nBody\n"
        self.head = self.commit("release", {manifest: '{"version":"1"}', f"{overview}/SKILL.md": skill, f"{overview}/template.html": "a"})
        old = self.entry()
        self.head = self.commit("overview release", {
            manifest: '{"version":"2"}', f"{overview}/SKILL.md": skill.replace("Body", "New body"), f"{overview}/template.html": "b",
        })
        self.assertEqual(state(self.proof_state(COMPARE, old)), ("reused", None))
        self.head = self.commit("listing", {f"{overview}/SKILL.md": skill.replace("overview-format", "overview")})
        self.assertEqual(state(self.proof_state(COMPARE, old)), ("stale", "inputs_changed"))

    def test_base_movement_and_merge_base_command(self) -> None:
        self.head = self.commit("Plan Review", {PLAN: "after"})
        git(self.repo, "checkout", "-q", "--detach", self.base)
        moved = self.commit("accepted upstream change", {CODE: "other"})
        subject = unit(self.repo, moved, self.head)
        result = assess(subject, changes(subject.merge_base, subject.head), Evidence(
            roots=self.roots, entries=[self.entry(), self.entry(REPLAY, id="replay")]), "pr")
        by_id = {row["id"]: row for row in result["requirements"]}
        self.assertEqual(state(by_id[COMPARE]), ("stale", "base_moved"))
        self.assertEqual(state(by_id[REPLAY]), ("checked", None))
        self.assertIn(f"--base {self.base} --head {self.head}", by_id[L0]["next"]["command"])

    def test_upstream_recommendation_changes_only_stale_evidence_for_relevant_roles(self) -> None:
        model_roles = "```yaml\nmodelRoles:\n  advisor: provider/a\n  tester: provider/t\n```\n"
        self.base = self.commit("model recommendations", {MODEL_DOCS[0]: model_roles})
        self.head = self.commit("reviewer timeout", {PLAN: "const REVIEW_TIMEOUT_MS = 20;"})
        reviewed = self.entry(REVIEWERS, configuration={"roles": {"advisor": "provider/a:high"}})
        for change, updated, expected in (
            ("advisor", model_roles.replace("provider/a", "provider/new"), ("stale", "base_moved")),
            ("tester", model_roles.replace("provider/t", "provider/new"), ("checked", None)),
            ("duplicate", model_roles.replace("tester:", "advisor:"), ("error", "recommendation_conflict")),
        ):
            with self.subTest(change=change):
                git(self.repo, "checkout", "-q", "--detach", self.base)
                moved = self.commit("upstream recommendation", {MODEL_DOCS[0]: updated})
                self.assertEqual(state(self.proof_state(REVIEWERS, reviewed, base=moved)), expected)

    def test_unreadable_recommendations_do_not_accept_other_models(self) -> None:
        malformed = note("provider/recommended").replace("  advisor:", "    advisor:")
        self.base = self.commit("unreadable recommendations", dict.fromkeys(MODEL_DOCS, malformed))
        self.head = self.commit("reviewer timeout", {PLAN: "const REVIEW_TIMEOUT_MS = 20;"})
        reviewed = self.entry(REVIEWERS, configuration={"roles": {"advisor": "provider/other"}})
        self.assertEqual(state(self.proof_state(REVIEWERS, reviewed)), ("error", "recommendation_conflict"))

    def test_facets_and_model_recommendations_have_independent_identities(self) -> None:
        prompt = "\n".join(("const REVIEW_TIMEOUT_MS = 15;", 'const REVIEWER_ARGS = ["review"];',
                           "const REVIEWER_PROMPT = `review`;", "const PLAN_REVIEW_PROMPT = `plan`;",
                           'const result = await pi.exec("omp", args, { timeout: REVIEW_TIMEOUT_MS });'))
        self.base = self.commit("original prompt", {PLAN: prompt, **dict.fromkeys(MODEL_DOCS, note("provider/old"))})
        self.head = self.commit("timeout", {PLAN: prompt.replace("15", "20")})
        replay = self.entry(REPLAY)
        reviewed = self.entry(REVIEWERS, configuration={"roles": {"advisor": "provider/old:high"}})
        newer = self.commit("longer timeout", {PLAN: prompt.replace("15", "25")})
        for target, evidence in ((REVIEWERS, reviewed), (REPLAY, replay)):
            self.assertEqual(state(self.proof_state(target, evidence, head=newer)), ("stale", "inputs_changed"))
        conflict = self.commit("one doc", {MODEL_DOCS[0]: note("provider/new:high")})
        self.assertEqual(state(self.proof_state(REVIEWERS, reviewed, base=newer, head=conflict)), ("stale", "inputs_changed"))
        observed = dict(reviewed, candidate_sha=newer)
        self.assertEqual(state(self.proof_state(REVIEWERS, observed, base=newer, head=conflict)), ("error", "recommendation_conflict"))
        agreed = self.commit("both docs", {MODEL_DOCS[1]: note("provider/new:high")})
        self.assertEqual(state(self.proof_state(REVIEWERS, observed, base=newer, head=agreed)), ("stale", "configuration_changed"))
        self.assertEqual(state(self.proof_state(REVIEWERS, dict(observed, configuration={"roles": {}}), base=newer, head=agreed)),
                         ("stale", "configuration_unknown"))
        self.assertEqual(state(self.proof_state(REPLAY, dict(replay, candidate_sha=newer), base=newer, head=agreed)), ("reused", None))
        self.assertEqual(state(self.proof_state(REVIEWERS, reviewed)), ("checked", None))

    def test_planner_evidence_is_stale_when_an_interpolated_value_changes(self) -> None:
        source = (SCRIPTS.parent / PLAN).read_text(encoding="utf-8")
        self.base = self.commit("original planner prompt", {PLAN: source})
        prompt = source.replace("This session has the plan-review plugin:", "Plan Review is installed:")
        self.head = self.commit("updated planner prompt", {PLAN: prompt})
        evidence = self.entry(PLANNER)
        comment = self.commit("unrelated comment", {PLAN: prompt + "\n// An unrelated comment.\n"})
        self.assertEqual(state(self.proof_state(PLANNER, evidence, head=comment)), ("reused", None))
        changed = self.commit("new round limit", {PLAN: prompt.replace("const MAX_ROUNDS = 2;", "const MAX_ROUNDS = 3;")})
        self.assertEqual(state(self.proof_state(PLANNER, evidence, head=changed)), ("stale", "inputs_changed"))

    def test_runtime_manifest_projection_preserves_extension_changes(self) -> None:
        manifest = "plugins-omp/delivery/package.json"
        self.head = self.commit("manifest", {manifest: '{"name":"delivery","version":"1","omp":{"extensions":["a.ts"]}}'})
        recorded = identity("delivery-scenario", revision(self.repo, self.head))
        bump = self.commit("version only", {manifest: '{"name":"delivery","version":"2","omp":{"extensions":["a.ts"]}}'})
        switched = self.commit("load another extension", {manifest: '{"name":"delivery","version":"2","omp":{"extensions":["b.ts"]}}'})
        self.assertEqual(recorded, identity("delivery-scenario", revision(self.repo, bump)))
        self.assertNotEqual(recorded, identity("delivery-scenario", revision(self.repo, switched)))

    def test_waivers_require_every_metric_and_never_hide_a_blocker(self) -> None:
        fail = self.entry(verdict="FAIL", regressions=["cost", "latency"], reasons=["cost", "latency"])
        self.assertFalse(self.proof_state(COMPARE, fail, waivers={"cost": "accepted"})["waived"])
        waivers = {"cost": "accepted", "latency": "accepted"}
        self.assertTrue(self.proof_state(COMPARE, fail, waivers=waivers)["waived"])
        partial = self.proof_state(COMPARE, dict(fail, scope={"complete": False}), waivers=waivers)
        self.assertEqual((partial["state"], partial["waived"]), ("incomplete", False))
        blocker = self.entry(id="blocker", verdict="FAIL", blocking_failed=True)
        row = self.proof_state(COMPARE, fail, blocker, waivers=waivers)
        self.assertEqual((row["reason"], row["waived"]), ("blocking_rule", False))
        unreadable = dict(blocker, id="unreadable", files=[dict(self.proof, path="missing")])
        row = self.proof_state(COMPARE, fail, unreadable, waivers=waivers)
        self.assertEqual((state(row), row["waived"]), (("error", "evidence_missing"), False))
        row = self.proof_state(COMPARE, unreadable, blocker, waivers=waivers)
        self.assertEqual(state(row), ("regression", "blocking_rule"))
        self.head = self.commit("replay inputs", {PLAN: "changed again"})
        self.assertFalse(self.proof_state(REPLAY, self.entry(REPLAY, verdict="FAIL", regressions=["cost"]), waivers=waivers)["waived"])

    def test_index_rejects_malformed_evidence_and_unpriced_work_needs_approval(self) -> None:
        runner = {"target": COMPARE, "command": "compare {head} {base} {merge_base}", "maximum_usd": None,
                  "excludes": [], "duration_s": None, "duration_reason": "no_history", "approval_ref": None}
        entry = self.entry()
        doc = {"kind": "evidence_index", "schema_version": 1, "entries": [entry], "runners": [runner]}
        validate_index(doc)
        omp_runner = dict(runner, target=TARGET)
        for invalid in (
            dict(doc, entries=[entry, entry]), dict(doc, runners=[runner, runner]),
            dict(doc, runners=[dict(omp_runner, variant="unknown")]),
            dict(doc, runners=[dict(runner, variant="any")]),
            dict(doc, runners=[omp_runner, dict(omp_runner, variant="any")]),
            dict(doc, entries=[dict(entry, target="l0:rules")]), dict(doc, entries=[dict(entry, files=[])]),
            dict(doc, entries=[dict(entry, target="qa-scenario:unknown")]),
            dict(doc, runners=[dict(runner, duration_s={"low": 0, "expected": 1, "high": 2})]),
            dict(doc, entries=[self.entry(DELIVERY, acceptance={"passed": 3, "required": 2})]),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                validate_index(invalid)
        for usd in (None, 42):
            row = self.proof_state(COMPARE, runners=[dict(runner, maximum_usd=usd)])
            self.assertEqual(row["next"]["approval"], "required")
            self.assertEqual(row["next"]["maximum_usd"], usd)
        self.head = self.commit("delivery", {IMPLEMENTER: "new"})
        row = self.proof_state(DELIVERY, runners=[dict(runner, target=DELIVERY, maximum_usd=42)])
        self.assertEqual((row["next"]["command"], row["next"]["cost_reason"]), (None, "runner_incompatible"))

    def test_reviewer_runner_explicitly_passes_the_candidate_advisor(self) -> None:
        self.base = self.commit("recommended role", {MODEL_DOCS[0]: note("provider/advisor:high")})
        self.head = self.commit("reviewer change", {PLAN: "changed script"})
        runner = {"target": REVIEWERS, "command": "plan-compare --head {head}", "maximum_usd": 200,
                  "excludes": [], "duration_reason": "no_history", "approval_ref": None}
        incompatible = self.proof_state(REVIEWERS, runners=[runner])["next"]
        self.assertEqual((incompatible["command"], incompatible["cost_reason"]), (None, "runner_incompatible"))
        compatible = self.proof_state(REVIEWERS, runners=[
            dict(runner, command="plan-compare --head {head} --reviewer {advisor}"),
        ])["next"]
        self.assertEqual(compatible["command"], f"plan-compare --head {self.head} --reviewer provider/advisor:high")
        self.assertEqual(compatible["approval"], "required")

    def test_reviewer_runner_rejects_an_invalid_candidate_advisor(self) -> None:
        self.head = self.commit("invalid advisor", {MODEL_DOCS[0]: note("provider/advisor&#39;")})
        runner = {"target": REVIEWERS, "command": "plan-compare --head {head} --reviewer {advisor}", "maximum_usd": 200,
                  "excludes": [], "duration_reason": "no_history", "approval_ref": None}
        action = self.proof_state(REVIEWERS, runners=[runner])["next"]
        self.assertIsNone(action["command"])
        self.assertEqual(action["cost_reason"], "runner_incompatible")

    def test_omp_runner_with_mismatched_roles_is_not_offered(self) -> None:
        models = "```yaml\nmodelRoles:\n  executor: provider/new:high\n```\n"
        self.base = self.commit("recommend executor", {MODEL_DOCS[0]: models})
        self.head = self.commit("debug instructions", {"plugins-omp/delivery/commands/debug.md": "new"})
        runner = {"target": DEBUG, "command": "debug {head}", "maximum_usd": 100,
                  "excludes": [], "duration_reason": "no_history", "approval_ref": None}
        for roles, expected in (
            ({"executor": "provider/old:high"}, (None, "runner_incompatible", None)),
            ({}, (None, "runner_incompatible", None)),
            ({"executor": "provider/new:high"}, (f"debug {self.head}", None, 100)),
        ):
            with self.subTest(roles=roles):
                configured = dict(runner, configuration={"roles": roles, "models": [], "harness": []})
                validate_index({"kind": "evidence_index", "schema_version": 1, "entries": [], "runners": [configured]})
                step = self.proof_state(DEBUG, runners=[configured])["next"]
                self.assertEqual((step["command"], step["cost_reason"], step["maximum_usd"]), expected)

    def test_unpriced_or_unresolved_estimate_does_not_replace_runner(self) -> None:
        plan = "a" * 64
        proof = self.entry(verdict="INCOMPLETE", series_id="run", plan_sha256=plan,
                           missing_required=[["candidate", "case", "1", "2"]])
        work = {"trial_id": "t", "arm": "candidate", "stage": "candidate", "case_id": "case",
                "case_version": "1", "repetition_ids": ["2"]}
        quote = {"plan_sha256": plan, "series_id": "run", "trials": [work]}
        forecast = {"state": "no_estimate", "reason": "no_history"}
        runner = {"target": COMPARE, "command": "compare {head}", "maximum_usd": 42,
                  "excludes": [], "duration_s": None, "duration_reason": "no_history", "approval_ref": None}
        for coverage in (None, {"states": {"t": "missing"}, "costs": {"to_finish": None}},
                         {"states": {"t": "running"}, "costs": {"to_finish": {"api_usd": 0, "plan_usd": 0}}}):
            with self.subTest(coverage=coverage):
                row = self.proof_state(COMPARE, proof, runners=[runner], estimates=[{
                    "kind": "estimate", "schema_version": 1, "quote": quote if coverage else None,
                    "coverage": coverage, "forecast": forecast if coverage else None,
                }])
                self.assertEqual((row["next"]["maximum_usd"], row["next"]["approval"]), (42, "required"))
        coverage = {"states": {"t": "missing"}, "costs": {"to_finish": {"api_usd": 2, "plan_usd": 3}}}
        row = self.proof_state(COMPARE, proof, runners=[runner], estimates=[{
            "kind": "estimate", "schema_version": 1, "quote": quote, "coverage": coverage, "forecast": forecast,
        }])
        self.assertEqual((row["next"]["maximum_usd"], row["next"]["duration_reason"]), (5, "no_history"))

    def test_bundle_requires_independent_scope_and_absolute_success(self) -> None:
        self.head = self.commit("QA role", {QA: "new", QA_FE: "new"})
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        good = comparison_bundle(self.root, freeze(catalog, profile, dict(plan, series_id="good"), STAMP))
        bad = comparison_bundle(
            self.root, freeze(catalog, profile, dict(plan, series_id="bad"), STAMP),
            candidate_outcome="failure", baseline="failure",
        )
        bundle = dict(good, series=[*good["series"], *bad["series"]])
        entries, ignored = bundle_evidence(bundle, self.roots, None)
        self.assertEqual(entries, [])
        self.assertEqual({row["reason"] for row in ignored}, {"no_trial_contract"})
        bad_entry, good_entry = bundle_evidence(bundle, self.roots, registry)[0]
        self.assertEqual(bad_entry["verdict"], "PASS")
        self.assertEqual(state(self.proof_state(TARGET, bad_entry, baselines=registry)), ("regression", "acceptance_failed"))
        self.assertEqual(state(self.proof_state(TARGET, good_entry, baselines=registry)), ("checked", None))

        mismatched_catalog = deepcopy(catalog)
        mismatched_catalog["cases"][0]["expected"] = "different outcome"
        wrong_plan = freeze(mismatched_catalog, profile, dict(plan, series_id="different"), STAMP)
        wrong, = bundle_evidence(comparison_bundle(self.root, wrong_plan), self.roots, registry)[0]
        self.assertIn("cases_changed", wrong["reasons"])
        self.assertFalse(wrong["scope"]["complete"])

        report = readiness(unit(self.repo, self.base, self.head), Evidence(
            roots=self.roots, entries=[good_entry], baselines=registry,
        ), "release")
        self.assertEqual(report["units"][0]["omp_quality"]["targets"], {TARGET: "confirmed", FE_TARGET: "missing"})
        self.assertEqual(report["units"][0]["omp_quality"]["state"], "missing")

        for relative in ("attempt-bad-candidate-2.out", bad["series"][0]["sources"][0]["path"]):
            with self.subTest(corrupted=relative):
                file = self.root / relative
                original = file.read_bytes()
                file.write_bytes(original + b"\n")
                broken, clean = bundle_evidence(bundle, self.roots, registry)[0]
                file.write_bytes(original)
                self.assertEqual(state(self.proof_state(TARGET, broken, baselines=registry)), ("error", "evidence_mismatch"))
                self.assertEqual(state(self.proof_state(TARGET, clean, baselines=registry)), ("checked", None))

    def test_bundle_absolute_failure_survives_baseline_withdrawal_or_replacement(self) -> None:
        base = self.head
        self.head = self.commit("QA role", {QA: "new"})
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        bad = comparison_bundle(
            self.root, freeze(catalog, profile, dict(plan, series_id="absolute-failure"), STAMP),
            candidate_outcome="failure", baseline="failure",
        )
        good = comparison_bundle(self.root, freeze(catalog, profile, dict(plan, series_id="passing-run"), STAMP))
        bundle = dict(good, series=[*good["series"], *bad["series"]])
        original = registry["baselines"][0]["proposal"]
        replacement = dict(original, arm=dict(original["arm"], revision=self.base))
        replaced = approve(registry, replacement, approval_ref="replace", at=REPLACED)
        withdrawn = switch(registry, target=TARGET, variant="any", to=None,
                           approval_ref="withdraw", reason="replacement pending", at=WITHDRAWN)

        for lifecycle, baselines in (("withdrawn", withdrawn), ("replaced", replaced)):
            with self.subTest(lifecycle=lifecycle):
                entries, ignored = bundle_evidence(bundle, self.roots, baselines)
                self.assertEqual(ignored, [{"id": "passing-run", "target": TARGET, "reason": "no_trial_contract"}])
                row = self.proof_state(TARGET, *entries, baselines=baselines)
                self.assertEqual((state(row), row["basis"]["id"]),
                                 (("regression", "acceptance_failed"), "absolute-failure"))
                evidence = Evidence(roots=self.roots, entries=entries, baselines=baselines)
                result = package(self.repo, self.package_doc(self.head, self.head, base=base), evidence, "release")
                self.assertEqual(scope_document(result, STAMP, STAMP)["pull_requests"][0]["series"], ["absolute-failure"])

    def test_only_holdout_with_multiple_verified_repetitions_counts_as_evidence(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        plan["cases"][0]["case_id"] = "calibrate"
        frozen = freeze(catalog, profile, dict(plan, split="calibration"), STAMP)
        calibration = comparison_bundle(self.root, frozen, candidate_outcome="failure")
        entry, = bundle_evidence(calibration, self.roots, registry)[0]
        self.assertEqual(entry["verdict"], "FAIL")
        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=registry)), ("incomplete", "partial_scope"))

        registry, catalog, profile, plan = registered_comparison(head=self.head, repetitions=1)
        single = comparison_bundle(self.root, freeze(catalog, profile, dict(plan, series_id="single"), STAMP))
        entry, = bundle_evidence(single, self.roots, registry)[0]
        self.assertEqual(entry["verdict"], "PASS")
        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=registry)), ("incomplete", "partial_scope"))

    def test_bundle_excludes_synthetic_and_claude_control(self) -> None:
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        native = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP))
        entries, ignored = bundle_evidence(dict(native, synthetic=True), self.roots, registry)
        self.assertEqual((entries, ignored[0]["reason"]), ([], "synthetic_bundle"))

        catalog, profile, plan = inputs()
        profile["baseline"]["edition"] = plan["candidate"]["edition"] = "claude"
        plan["rules"][0]["source"]["edition"] = "claude"
        plan["purpose"] = "claude_control"
        frozen = freeze(catalog, profile, plan, STAMP)
        control = dict(native, series=[dict(native["series"][0], frozen_plan=save(self.root, "control", frozen))])
        entries, ignored = bundle_evidence(control, self.roots, registry)
        self.assertEqual((entries, ignored[0]["reason"]), ([], "claude_control"))

    def test_omp_bundle_cannot_supply_claude_code_review_evidence(self) -> None:
        catalog, profile, plan = inputs()
        plan["metric_profile_id"] = COMPARE
        plan["rules"][0]["source"]["metric_profile_id"] = COMPARE
        profile["metric_profiles"][COMPARE] = profile["metric_profiles"].pop("quality")
        bundle = {
            "kind": "bundle", "schema_version": 1, "synthetic": False,
            "series": [{
                **{key: plan[key] for key in ("series_id", "candidate_sha", "git_base_sha")},
                "started_at": STAMP, "ended_at": STAMP, "sources": [],
                "frozen_plan": save(self.root, "compare.lock", freeze(catalog, profile, plan, STAMP)),
            }],
        }

        entries, ignored = bundle_evidence(bundle, self.roots, None)
        self.assertEqual(entries, [])
        self.assertEqual(ignored, [{"id": plan["series_id"], "target": COMPARE, "reason": "bundle_not_allowed"}])

    def test_bundle_requires_verified_native_evidence_even_with_every_required_pair(self) -> None:
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        frozen = freeze(catalog, profile, plan, STAMP)
        bundle = comparison_bundle(self.root, frozen)
        series, = bundle["series"]
        unverified = trial(self.root, frozen, rep="3", name="unverified")
        (self.root / "unverified.out").write_bytes(b"corrupt")
        native = dict(save(self.root, "unverified", unverified), adapter="native", consent="public")
        imported = dict(save(self.root, "archive", {"arms": [{"name": "archive", "sha": self.head, "version": "1"}],
            "results": {"archive": [{"id": "test", "rounds": []}]}}), adapter="plan_replay", consent="public")
        for extra, artifact in ((native, "unverified.out"), (imported, "archive")):
            with self.subTest(adapter=extra["adapter"]):
                combined = dict(bundle, series=[dict(series, sources=[*series["sources"], extra])])
                entry, = bundle_evidence(combined, self.roots, registry)[0]
                self.assertEqual(entry["missing_required"], [])
                self.assertIn(artifact, [ref["path"] for ref in entry["files"]])
                self.assertFalse(entry["scope"]["complete"])

    def test_failed_approved_rule_is_a_blocking_rule_regression(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP), candidate_outcome="failure")
        entry, = bundle_evidence(bundle, self.roots, registry)[0]
        self.assertEqual(entry["verdict"], "FAIL")
        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=registry)), ("regression", "blocking_rule"))

    def test_exhausted_timeouts_are_a_blocking_rule_regression(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, catalog, profile, plan = registered_comparison(head=self.head)
        frozen = freeze(catalog, profile, plan, STAMP)
        bundle = comparison_bundle(self.root, frozen, candidate_timeouts={"1": 1, "2": 1})

        entry, = bundle_evidence(bundle, self.roots, registry)[0]
        self.assertEqual(entry["regressions"], ["unfinished_rate"])
        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=registry)), ("regression", "blocking_rule"))

    def test_any_baseline_requires_its_exact_active_id_for_comparisons(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, _, _, plan = registered_comparison(variant="any", head=self.head)
        entry = self.entry(TARGET, baseline_id=plan["quality_baseline_id"])
        other = dict(entry, id="other-run", baseline_id="older", acceptance={"passed": 0, "required": 2})

        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=registry)), ("checked", None))
        for evidence, comparison in (((other,), "missing"), ((entry, other), "checked")):
            with self.subTest(comparison=comparison):
                row = self.proof_state(TARGET, *evidence, baselines=registry)
                self.assertEqual((state(row), row["basis"]["id"]), (("regression", "acceptance_failed"), "other-run"))
                self.assertEqual(row["variants"], {"any": comparison})
                self.assertEqual(row["rejected"], [
                    {"id": entry["id"], "state": "checked", "reason": None},
                ] if comparison == "checked" else [])

        comparative_failure = dict(entry, id="old-comparison", baseline_id="older", verdict="FAIL")
        row = self.proof_state(TARGET, entry, comparative_failure, baselines=registry)
        self.assertEqual(state(row), ("checked", None))
        self.assertEqual(row["rejected"], [
            {"id": comparative_failure["id"], "state": "stale", "reason": "other_baseline"},
        ])

        withdrawn = switch(registry, target=TARGET, variant="any", to=None,
                           approval_ref="withdraw", reason="replacement pending", at=WITHDRAWN)
        self.assertEqual(state(self.proof_state(TARGET, entry, baselines=withdrawn)),
                         ("missing", "no_approved_baseline"))

    def test_inactive_absolute_failure_still_requires_matching_inputs_and_proof(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, _, _, plan = registered_comparison(head=self.head)
        active = self.entry(TARGET, baseline_id=plan["quality_baseline_id"])
        fail = dict(active, id="failed", baseline_id="older", acceptance={"passed": 1, "required": 2},
                    verdict="FAIL", blocking_failed=True)
        unverified = dict(fail, id="unverified", files=[dict(self.proof, path="missing")])
        changed = dict(fail, id="changed", candidate_sha=self.base)

        row = self.proof_state(TARGET, active, changed, unverified, baselines=registry)
        self.assertEqual((state(row), row["basis"]["id"]), (("error", "evidence_missing"), "unverified"))
        self.assertIn({"id": "changed", "state": "stale", "reason": "other_baseline"}, row["rejected"])

        stale = dict(active, candidate_sha=self.base)
        row = self.proof_state(TARGET, stale, unverified, fail, baselines=registry)
        self.assertEqual((state(row), row["basis"]["id"]), (("regression", "acceptance_failed"), "failed"))
        self.assertNotIn("changed_inputs", row)
        self.assertIn({"id": stale["id"], "state": "stale", "reason": "inputs_changed", "changed_inputs": [QA]},
                      row["rejected"])
        self.assertIn({"id": "unverified", "state": "error", "reason": "evidence_missing"}, row["rejected"])

    def test_readiness_requires_both_exact_variant_ids_and_proposes_the_missing_runner(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        manual, _, _, _ = registered_comparison(variant="manual", head=self.head)
        automated, _, _, _ = registered_comparison(variant="automated", head=self.head)
        both = approve(manual, automated["baselines"][0]["proposal"], approval_ref="automated", at=APPROVED)
        by_mode = {"manual": manual, "automated": automated}
        runners = [
            {"target": TARGET, "variant": mode, "command": mode + " {head}", "maximum_usd": 1,
             "excludes": [], "duration_reason": "no_history", "approval_ref": None}
            for mode in by_mode
        ]
        entries = {
            mode: self.entry(TARGET, baseline_id=registry["baselines"][0]["baseline_id"], id=mode)
            for mode, registry in by_mode.items()
        }
        generic = self.entry(TARGET)
        for ordered in (runners, list(reversed(runners))):
            validate_index({"kind": "evidence_index", "schema_version": 1, "entries": [], "runners": ordered})
            for mode, missing in (("manual", "automated"), ("automated", "manual")):
                for registry in (by_mode[mode], both):
                    with self.subTest(order=ordered[0]["variant"], mode=mode, both=registry is both):
                        row = self.proof_state(TARGET, entries[mode], generic, runners=ordered, baselines=registry)
                        self.assertEqual(row["state"], "missing")
                        self.assertEqual(row["variants"], {mode: "checked", missing: "missing"})
                        self.assertEqual(row["next"]["command"], f"{missing} {self.head}")
        self.assertEqual(self.proof_state(TARGET, *entries.values(), baselines=both)["state"], "checked")

    def test_regression_and_incomplete_variant_evidence_outrank_missing(self) -> None:
        self.head = self.commit("QA role", {QA: "new"})
        registry, _, _, manual = registered_comparison(variant="manual", head=self.head)
        registry, _, _, automated = registered_comparison(registry, variant="automated", head=self.head)
        baselines = {"manual": manual["quality_baseline_id"], "automated": automated["quality_baseline_id"]}

        for variant, other, fields, expected in (
            ("manual", "automated", {"acceptance": {"passed": 1, "required": 2}}, ("regression", "acceptance_failed")),
            ("automated", "manual", {"acceptance": {"passed": 1, "required": 2}}, ("regression", "acceptance_failed")),
            ("automated", "manual", {"verdict": "INCOMPLETE"}, ("incomplete", "verdict_incomplete")),
        ):
            with self.subTest(variant=variant, state=expected[0]):
                entry = self.entry(TARGET, baseline_id=baselines[variant], **fields)
                row = self.proof_state(TARGET, entry, baselines=registry)
                self.assertEqual(state(row), expected)
                self.assertEqual(row["variants"], {variant: expected[0], other: "missing"})

    def test_required_omp_quality_blocks_until_every_selected_role_has_evidence(self) -> None:
        self.head = self.commit("BE tester change", {QA: "new"})
        for targets, expected_outcome, with_evidence in (
            ({TARGET: "confirmed"}, "PASS", True),
            ({TARGET: "unconfirmed"}, "INCOMPLETE", False),
            ({TARGET: "confirmed", FE_TARGET: "unconfirmed"}, "INCOMPLETE", True),
        ):
            with self.subTest(targets=targets):
                if FE_TARGET in targets:
                    self.head = self.commit("FE tester change", {QA_FE: "new"})
                registry, catalog, profile, plan = registered_comparison(head=self.head)
                if FE_TARGET in targets:
                    registry, _, _, _ = registered_comparison(registry, target=FE_TARGET, head=self.head)

                entries = [self.entry()]
                if with_evidence:
                    bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP))
                    entries.extend(bundle_evidence(bundle, self.roots, registry)[0])

                subject = unit(self.repo, self.base, self.head)
                with patch("eval_ready.OMP_BASELINE_REQUIRED", True):
                    report = readiness(subject, Evidence(
                        roots=self.roots, entries=entries, baselines=registry, l0=self.passing_l0(),
                    ), "release")

                blocked = expected_outcome == "INCOMPLETE"
                self.assertEqual(report["units"][0]["omp_quality"], {
                    "targets": targets,
                    "state": "unconfirmed" if blocked else "confirmed",
                    "reason": "missing_baseline_evidence" if blocked else None,
                    "blocks": blocked,
                })
                self.assertEqual(report["outcome"], expected_outcome)

    def test_runner_roles_match_the_published_recommendations_without_claiming_full_fix(self) -> None:
        documentation = (SCRIPTS.parent / MODEL_DOCS[0]).read_text(encoding="utf-8")
        self.base = self.commit("published recommendations", {MODEL_DOCS[0]: documentation})
        self.head = self.commit("role instructions", {QA: "be", QA_FE: "fe", FIX_AGENT: "fix-auto"})
        for target in (TARGET, FE_TARGET, FIX_AUTO):
            with self.subTest(target=target):
                registry, catalog, profile, plan = registered_comparison(target=target, head=self.head)
                bundle = comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP))
                entry, = bundle_evidence(bundle, self.roots, registry)[0]
                runner = {"target": target, "command": "run {head}", "maximum_usd": 1,
                          "excludes": [], "duration_reason": "no_history", "approval_ref": None,
                          "configuration": entry["configuration"]}
                self.assertEqual(state(self.proof_state(target, entry, baselines=registry)), ("checked", None))
                action = self.proof_state(target, runners=[runner], baselines=registry)["next"]
                self.assertEqual(action["command"], f"run {self.head}")
                if target == FIX_AUTO:
                    self.assertEqual(state(self.proof_state(FIX, dict(entry, target=FIX), baselines=registry)),
                                     ("stale", "configuration_unknown"))

    def test_stage_and_quality_outcomes(self) -> None:
        for name, path, pr, release in (
            ("docs", "README.md", "NOT_REQUIRED", "NOT_REQUIRED"),
            ("unknown", "extra.txt", "INCOMPLETE", "INCOMPLETE"),
            ("delivery", IMPLEMENTER, "NOT_REQUIRED", "INCOMPLETE"),
            ("qa", QA, "NOT_REQUIRED", "NOT_REQUIRED"),
        ):
            with self.subTest(name=name):
                head = self.commit(name, {path: name})
                subject = unit(self.repo, f"{head}^", head)
                on_pr = readiness(subject, Evidence(), "pr")
                self.assertEqual(on_pr["outcome"], pr)
                self.assertEqual(readiness(subject, Evidence(), "release")["outcome"], release)
                if name == "qa":
                    self.assertEqual(on_pr["units"][0]["unverified"][0]["id"], "qa-scenario:be-tester")
                    with patch("eval_ready.OMP_BASELINE_REQUIRED", True):
                        self.assertEqual(readiness(subject, Evidence(), "release")["outcome"], "INCOMPLETE")
        self.assertEqual(readiness(unit(self.repo, self.head, self.head), Evidence(), "pr")["units"][0]["reason"], "empty_change")

    def package_doc(self, source: str, applied: str, *, base: str | None = None) -> dict:
        return {"kind": "package", "schema_version": 1, "name": "trial", "version": "1.0.0",
                "upstream_base": self.base, "fork_head": source, "base": base or self.base, "head": applied,
                "pull_requests": [{"number": 1, "title": "One", "waivers": {},
                                   "picks": [{"source_sha": source, "applied_sha": applied, "adapted": None}]}],
                "requirements": []}

    def test_package_replays_each_pick_and_rejects_adapted_null(self) -> None:
        second = self.commit("second", {"README.md": "second"})
        doc = self.package_doc(second, second, base=self.head)
        self.assertEqual(package(self.repo, doc, Evidence(), "pr")["outcome"], "NOT_REQUIRED")
        invalid = deepcopy(doc)
        invalid["pull_requests"][0]["picks"][0].update(applied_sha=None, adapted="skip it")
        invalid["head"] = self.head
        with self.assertRaisesRegex(Invalid, "package_mismatch"):
            package(self.repo, invalid, Evidence(), "pr")
        invalid = deepcopy(doc)
        invalid["pull_requests"][0]["picks"][0]["source_sha"] = self.head
        with self.assertRaisesRegex(Invalid, "package_mismatch"):
            package(self.repo, invalid, Evidence(), "pr")

        invalid = deepcopy(doc)
        invalid["pull_requests"][0]["picks"][0]["adapted"] = "not really adapted"
        with self.assertRaisesRegex(Invalid, "package_mismatch"):
            package(self.repo, invalid, Evidence(), "pr")

        already_applied = self.package_doc(second, second, base=second)
        already_applied["pull_requests"][0]["picks"][0]["applied_sha"] = None
        result = package(self.repo, already_applied, Evidence(), "pr")
        self.assertEqual(result["units"][1]["transfer"], "exact")
        picks = already_applied["pull_requests"][0]["picks"]
        picks.append(dict(picks[0]))
        with self.assertRaisesRegex(Invalid, r"package_mismatch: .*\.source_sha"):
            package(self.repo, already_applied, Evidence(), "pr")

        git(self.repo, "checkout", "-q", "--detach", self.base)
        unrelated = self.commit("unrelated upstream", {"README.md": "outside"})
        with self.assertRaisesRegex(Invalid, "package_mismatch: base"):
            package(self.repo, dict(doc, upstream_base=unrelated), Evidence(), "pr")

    def test_package_reports_git_pick_replay_failure(self) -> None:
        run = subprocess.run

        def git_run(args: list[str | Path], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            if "merge-tree" in args:
                return subprocess.CompletedProcess(args, 129, b"", b"error: unknown option 'merge-base'\n")
            return run(args, **kwargs)

        with patch("subprocess.run", new=git_run), self.assertRaisesRegex(ValueError, "unknown option 'merge-base'"):
            package(self.repo, self.package_doc(self.head, self.head), Evidence(), "pr")

    def test_package_scope_lists_the_series_that_support_each_approved_variant(self) -> None:
        base = self.head
        head = self.commit("QA role", {QA: "new"})
        doc = self.package_doc(head, head, base=base)
        modes = ("manual", "automated")
        for approved, recorded in (
            (("any",), ("any",)),
            (modes, modes),
            (modes, ("manual",)),
            (modes, ("automated",)),
        ):
            with self.subTest(approved=approved, recorded=recorded):
                registry, bundles = None, []
                for mode in approved:
                    registry, catalog, profile, plan = registered_comparison(registry, variant=mode, head=head)
                    if mode in recorded:
                        plan["series_id"] = f"s-{mode}"
                        bundles.append(comparison_bundle(self.root, freeze(catalog, profile, plan, STAMP)))

                bundle = dict(bundles[0], series=[series for source in bundles for series in source["series"]])
                entries, _ = bundle_evidence(bundle, self.roots, registry)
                result = package(self.repo, doc, Evidence(roots=self.roots, entries=entries, baselines=registry), "release")
                self.assertEqual(scope_document(result, STAMP, STAMP)["pull_requests"][0]["series"],
                                 sorted(f"s-{mode}" for mode in recorded))

    def test_package_exempts_docs_but_an_unknown_requirement_keeps_it_pending(self) -> None:
        head = self.commit("docs only", {"README.md": "updated"})
        doc = self.package_doc(head, head, base=self.head)
        result = package(self.repo, doc, Evidence(), "pr")
        scope = scope_document(result, STAMP, STAMP)
        self.assertEqual(result["outcome"], "NOT_REQUIRED")
        self.assertEqual(scope["pull_requests"][0]["series"], [])
        self.assertIn("documentation", scope["pull_requests"][0]["exempt"])
        doc["requirements"] = [{"name": "CI", "state": "unknown", "detail": "Awaiting results"}]
        pending = package(self.repo, doc, Evidence(), "pr")
        self.assertEqual((pending["outcome"], pending["reasons"]),
                         ("INCOMPLETE", [{"source": "CI", "outcome": "INCOMPLETE"}]))

    def test_package_ignores_global_merge_drivers_but_rejects_local_drivers(self) -> None:
        self.base = self.commit("merge fixture", {".gitattributes": "README.md merge=custom\n", "README.md": "one\n\nthree\n"})
        source = self.commit("source edits first line", {"README.md": "ONE\n\nthree\n"})
        git(self.repo, "checkout", "-q", "--detach", self.base)
        upstream = self.commit("upstream edits last line", {"README.md": "one\n\nTHREE\n"})
        applied = self.commit("transfer edits first line", {"README.md": "ONE\n\nTHREE\n"})
        doc = self.package_doc(source, applied, base=upstream)
        config = self.root / "user.gitconfig"
        git(self.repo, "config", "--file", str(config), "merge.custom.driver", "false")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config)}):
            result = package(self.repo, doc, Evidence(), "pr")
        self.assertEqual(result["units"][1]["transfer"], "exact")
        git(self.repo, "config", "merge.local.driver", "false")
        with self.assertRaisesRegex(Invalid, "package_mismatch: git merge drivers"):
            package(self.repo, doc, Evidence(), "pr")

    def test_package_rechecks_both_prs_on_the_combined_tree(self) -> None:
        first = self.head
        path = "plugins/code-review/commands/fix.md"
        second = self.commit("second", {path: "another input"})
        git(self.repo, "checkout", "-q", "--detach", self.base)
        second_only = self.commit("second alone", {path: "another input"})
        doc = self.package_doc(first, first)
        doc.update(head=second, fork_head=second)
        doc["pull_requests"].append({"number": 2, "title": "Two", "waivers": {},
                                     "picks": [{"source_sha": second, "applied_sha": second, "adapted": None}]})
        result = package(self.repo, doc, Evidence(roots=self.roots, entries=[
            self.entry(candidate_sha=first), self.entry(id="second", candidate_sha=second_only),
        ]), "pr")
        self.assertEqual([next(row["state"] for row in value["requirements"] if row["id"] == COMPARE)
                          for value in result["units"]], ["stale", "stale", "stale"])
        scope = scope_document(result, STAMP, STAMP)
        self.assertEqual(set(scope), {"kind", "schema_version", "package", "started_at", "reported_at", "pull_requests", "requirements"})
        self.assertEqual(scope["pull_requests"][0]["candidate_sha"], second)
        self.assertIn({"name": "Pull request #2", "state": "unknown", "detail": "INCOMPLETE"}, scope["requirements"])
        validate_scope(scope)
        doc["requirements"] = [{"name": "CI", "state": "unmet", "detail": "failed"}]
        self.assertEqual(package(self.repo, doc, Evidence(), "pr")["outcome"], "FAIL")

    def test_different_plugin_evidence_survives_transfer_and_invalid_pick_sequences_do_not(self) -> None:
        first = self.head
        new_path = "omp/native/plan-review/agents/plan-review.md"
        second = self.commit("second", {new_path: "another plugin"})
        git(self.repo, "checkout", "-q", "--detach", self.base)
        second_only = self.commit("second alone", {new_path: "another plugin"})
        doc = self.package_doc(first, first)
        doc.update(head=second, fork_head=second)
        doc["pull_requests"].append({"number": 2, "title": "Two", "waivers": {},
                                     "picks": [{"source_sha": second, "applied_sha": second, "adapted": None}]})
        evidence = Evidence(roots=self.roots, entries=[
            self.entry(candidate_sha=first), self.entry(REPLAY, id="second", candidate_sha=second_only),
        ])
        result = package(self.repo, doc, evidence, "pr")
        self.assertEqual([[row["state"] for row in value["requirements"] if row["id"] in (COMPARE, REPLAY)]
                          for value in result["units"]], [["reused", "reused"], ["reused"], ["reused"]])
        for corrupt in ("order", "missing", "foreign", "swapped", "base"):
            with self.subTest(corrupt=corrupt), self.assertRaisesRegex(Invalid, "package_mismatch"):
                invalid = deepcopy(doc)
                one, two = invalid["pull_requests"]
                if corrupt == "order":
                    invalid["pull_requests"].reverse()
                elif corrupt == "missing":
                    invalid["pull_requests"].pop()
                elif corrupt == "foreign":
                    two["picks"][0]["source_sha"] = second_only
                elif corrupt == "swapped":
                    one["picks"][0]["source_sha"], two["picks"][0]["source_sha"] = second, first
                else:
                    invalid["base"] = second_only
                package(self.repo, invalid, evidence, "pr")

    def passing_l0(self, *, base: str | None = None, candidate: str | None = None) -> dict:
        base, candidate = base or self.base, candidate or self.head
        controls, _, _ = load_index(SCRIPTS / "l0_recordings", {})
        modules = {row["id"]: row["module"] for row in controls}
        return {"base": base, "candidate": candidate, "reason": None,
                "controls": dict.fromkeys(modules, "checked"), "modules": modules, "basis": {
                    "id": "l0", "candidate_sha": candidate, "baseline_id": base, "completed_at": STAMP,
                    "scope": {"complete": True, "detail": "all required controls"}, "files": [self.proof],
                }}

    def test_l0_requires_the_exact_revisions_and_passed_controls(self) -> None:
        good = self.passing_l0()
        subject = unit(self.repo, self.base, self.head)
        delta = changes(subject.merge_base, subject.head)
        requirement = next(row for row in select(delta)["requirements"] if row["id"] == L0)
        control = next(cid for cid, module in good["modules"].items() if module in requirement["modules"])
        for patch_l0, expected, outcome in (
            ({}, ("checked", None), "PASS"),
            ({"candidate": self.base}, ("stale", "other_revision"), "INCOMPLETE"),
            ({"base": self.head}, ("stale", "other_revision"), "INCOMPLETE"),
            ({"controls": dict(good["controls"], **{control: "regression"})}, ("regression", "blocking_rule"), "FAIL"),
            ({"controls": dict(good["controls"], **{control: "incomplete"})}, ("incomplete", "verdict_incomplete"), "INCOMPLETE"),
        ):
            with self.subTest(expected=expected, revisions=set(patch_l0) & {"base", "candidate"}):
                result = assess(subject, delta, Evidence(roots=self.roots, entries=[self.entry()], l0=good | patch_l0), "pr")
                row = next(row for row in result["requirements"] if row["id"] == L0)
                self.assertEqual((state(row), result["outcome"]), (expected, outcome))

    def test_unknown_path_blocks_even_with_passing_l0_and_is_reported_in_scope(self) -> None:
        head = self.commit("new unclassified path", {"extra.txt": "new"})
        doc = self.package_doc(head, head, base=self.head)
        l0 = self.passing_l0(base=self.head, candidate=head)
        result = package(self.repo, doc, Evidence(l0=l0), "pr")
        release = result["units"][0]
        self.assertEqual(state(next(row for row in release["requirements"] if row["id"] == L0)), ("checked", None))
        self.assertEqual((result["outcome"], release["reason"]), ("INCOMPLETE", "unknown_path"))
        self.assertIn({"name": "Unknown paths", "state": "unknown", "detail": "extra.txt"},
                      scope_document(result, STAMP, STAMP)["requirements"])

    def test_measured_regression_fails_even_when_another_path_has_no_rule(self) -> None:
        head = self.commit("new unclassified path", {"extra.txt": "new"})
        regressed = self.entry(candidate_sha=head, verdict="FAIL", blocking_failed=True)
        for l0 in (self.passing_l0(candidate=head), None):
            with self.subTest(l0_passed=l0 is not None):
                result = readiness(unit(self.repo, self.base, head),
                                   Evidence(roots=self.roots, entries=[regressed], l0=l0), "pr")
                self.assertEqual(result["units"][0]["unknown"], ["extra.txt"])
                self.assertEqual(result["outcome"], "FAIL")

    def test_scope_accepts_a_waived_comparison_but_reports_a_pr_only_failure(self) -> None:
        good_l0 = self.passing_l0()
        doc = self.package_doc(self.head, self.head)
        doc["pull_requests"][0]["waivers"] = {"cost": "Accepted threshold difference"}
        evidence = Evidence(roots=self.roots, entries=[self.entry(verdict="FAIL", regressions=["cost"])], l0=good_l0)
        result = package(self.repo, doc, evidence, "pr")
        self.assertEqual(result["outcome"], "PASS")
        scope = scope_document(result, STAMP, STAMP)
        self.assertIn({"name": COMPARE, "state": "met", "detail": "cost: Accepted threshold difference"},
                      scope["requirements"])

        reverted = self.commit("undo inputs", {CODE: "before", "README.md": "documentation"})
        doc.update(head=reverted, fork_head=reverted)
        doc["pull_requests"].append({"number": 2, "title": "Undo", "waivers": {},
                                     "picks": [{"source_sha": reverted, "applied_sha": reverted, "adapted": None}]})
        evidence = Evidence(roots=self.roots, entries=[self.entry(candidate_sha=reverted, verdict="FAIL", blocking_failed=True)],
                            l0=self.passing_l0(candidate=reverted))
        result = package(self.repo, doc, evidence, "pr")
        self.assertEqual((result["units"][0]["outcome"], result["outcome"]), ("NOT_REQUIRED", "FAIL"))
        self.assertIn({"name": "Pull request #1", "state": "unmet", "detail": "FAIL"},
                      scope_document(result, STAMP, STAMP)["requirements"])

    def test_conflict_requires_an_adapted_commit_and_stales_source_evidence(self) -> None:
        source = self.head
        git(self.repo, "checkout", "-q", "--detach", self.base)
        upstream = self.commit("upstream", {CODE: "conflicting"})
        applied = self.commit("resolve", {CODE: "adapted"})
        doc = self.package_doc(source, applied, base=upstream)
        with self.assertRaisesRegex(Invalid, "package_mismatch"):
            package(self.repo, doc, Evidence(), "pr")
        doc["pull_requests"][0]["picks"][0]["adapted"] = "resolve upstream edit"
        result = package(self.repo, doc, Evidence(roots=self.roots, entries=[self.entry()]), "pr")
        pr = result["units"][1]
        self.assertEqual(pr["transfer"], "adapted")
        self.assertEqual(state(next(row for row in pr["requirements"] if row["id"] == COMPARE)), ("stale", "inputs_changed"))

        git(self.repo, "checkout", "-q", "--detach", upstream)
        outside = self.commit("resolve and edit unrelated file", {CODE: "adapted", "README.md": "unrelated"})
        doc["head"] = doc["pull_requests"][0]["picks"][0]["applied_sha"] = outside
        with self.assertRaisesRegex(Invalid, r"package_mismatch: .*\.adapted"):
            package(self.repo, doc, Evidence(), "pr")

    def test_l0_verifies_real_replay_and_committed_trees(self) -> None:
        locations = ("plugins-omp/qa/skills/engine/scripts", "plugins/qa/skills/engine/scripts")
        for location in locations:
            shutil.copytree(SCRIPTS.parent / location, self.repo / location, ignore=shutil.ignore_patterns("__pycache__"))
        self.base = self.commit("qa code", {})
        paths = [f"{location}/qa.py" for location in locations]
        body = (self.repo / paths[0]).read_text(encoding="utf-8")
        self.head = self.commit("qa candidate", dict.fromkeys(paths, body + "\n# committed\n"))
        out = self.root / "l0"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(av_l0.main(["run", "--repo", str(self.repo), "--base", self.base, "--head", self.head,
                                         "--control", "qa.skip", "--out", str(out)]), 0)
        observed = l0_evidence(out, SCRIPTS, repo=self.repo)
        result = self.proof_state(L0, l0=observed)
        self.assertEqual(state(result), ("incomplete", "controls_missing"))
        result_path = out / "result.json"
        recorded = result_path.read_bytes()
        result_path.write_bytes(recorded + b"\n")
        self.assertEqual(l0_evidence(out, SCRIPTS, repo=self.repo)["reason"], "evidence_mismatch")
        result_path.write_bytes(recorded)
        summary_path = out / "l0.json"
        summary = loads(summary_path.read_bytes())
        summary_path.write_bytes(encode(dict(summary, outcome="FAIL")))
        self.assertEqual(l0_evidence(out, SCRIPTS, repo=self.repo)["reason"], "evidence_mismatch")
        summary_path.write_bytes(encode(summary))
        alternate = self.root / "trusted"
        shutil.copytree(SCRIPTS / "l0_recordings", alternate / "l0_recordings")
        index_path = alternate / "l0_recordings/index.json"
        index_path.write_bytes(index_path.read_bytes() + b"\n")
        self.assertEqual(l0_evidence(out, alternate, repo=self.repo)["reason"], "evidence_mismatch")
        proof = out / "evidence/candidate.qa.skip.output.json"
        proof.write_bytes(b"corrupt")
        self.assertEqual(l0_evidence(out, SCRIPTS, repo=self.repo)["reason"], "evidence_mismatch")
        proof.unlink()
        self.assertEqual(l0_evidence(out, SCRIPTS, repo=self.repo)["reason"], "evidence_missing")
        for path in paths:
            (self.repo / path).write_text(body + "\n# dirty\n", encoding="utf-8")
        dirty = self.root / "dirty"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(av_l0.main(["run", "--repo", str(self.repo), "--base", self.base,
                                         "--control", "qa.skip", "--out", str(dirty)]), 0)
        summary_path = dirty / "l0.json"
        summary = loads(summary_path.read_bytes())
        summary["candidate"]["dirty"] = False
        summary_path.write_bytes(encode(summary))
        self.assertEqual(l0_evidence(dirty, SCRIPTS, repo=self.repo)["reason"], "evidence_mismatch")

    def test_l0_baseline_gap_and_candidate_failure_precedence(self) -> None:
        control_rows, recordings, index = load_index(SCRIPTS / "l0_recordings", {})
        control = next(row for row in control_rows if row["id"] == "qa.skip")
        cid = control["id"]
        base = export_tree(self.repo, self.root / "trees", "baseline", self.base)
        head = export_tree(self.repo, self.root / "trees", "candidate", self.head)
        for status, outcome in (("pass", "INCOMPLETE"), ("fail", "FAIL")):
            with self.subTest(status=status):
                out = self.root / status
                frozen = prepare(out, base, head, [control], Recordings({cid: [row for row in recordings if row.control == cid]}, index), "omp-absent")
                start = stamp()
                gap = {"status": "gap", "gaps": [{"code": "timeout", "detail": "fixture"}], "observations": []}
                candidate = {"status": status, "gaps": [], "observations": []}
                finish(out, frozen, [Run("baseline", control, gap, start, stamp(), 0),
                                     Run("candidate", control, candidate, start, stamp(), 0)], start, stamp())
                (out / "l0.json").write_bytes(encode({"kind": "l0", "schema_version": 1, "outcome": outcome,
                    "base": {"revision": self.base, "dirty": False, "tree_sha256": base.sha256},
                    "candidate": {"revision": self.head, "dirty": False, "tree_sha256": head.sha256},
                }))
                result = l0_evidence(out, SCRIPTS, repo=self.repo)
                self.assertIsNone(result["reason"])
                self.assertEqual(result["controls"][cid], "checked" if status == "pass" else "regression")

    def test_verifier_only_spawns_git(self) -> None:
        run, popen = subprocess.run, subprocess.Popen

        def git_run(args: list, **kwargs: object) -> subprocess.CompletedProcess:
            self.assertEqual(args[0], "git")
            return run(args, **kwargs)

        def git_popen(args: list, **kwargs: object) -> subprocess.Popen:
            self.assertEqual(args[0], "git")
            return popen(args, **kwargs)

        with patch("subprocess.run", new=git_run), patch("subprocess.Popen", new=git_popen):
            result = package(self.repo, self.package_doc(self.head, self.head),
                             Evidence(roots=self.roots, entries=[self.entry()]), "pr")
        self.assertEqual(result["model_calls"], 0)


if __name__ == "__main__":
    unittest.main()
