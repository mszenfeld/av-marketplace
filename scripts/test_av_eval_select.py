import unittest
from pathlib import Path

from eval_select import (
    CLAUDE_RULES_SHA256,
    MODEL_DOCS,
    ROLE_TARGETS,
    RULES,
    TRIALS,
    WORK_KINDS,
    Change,
    claude_rules_sha256,
    has_probe,
    is_runtime_manifest,
    projected_input,
    recommended_models,
    rule_for,
    select,
)
from l0_replay import git_bytes
from l0_select import MODULES, scope
from l0_select import select as select_l0


REPO = Path(__file__).resolve().parents[1]
PLAN_REVIEW = "omp/native/plan-review/extensions/plan-review.ts"
NATIVE_MANIFEST = "omp/native/plan-review/.omp-plugin/plugin.json"
DELIVERY_PACKAGE = "plugins-omp/delivery/package.json"
DELIVERY_MANIFEST = "plugins-omp/delivery/.omp-plugin/plugin.json"
DELIVERY_EXTENSION = "plugins-omp/delivery/extensions/delivery.ts"
REVIEW_MANIFEST = "plugins/code-review/.claude-plugin/plugin.json"
OVERVIEW_SKILL = "plugins/code-review/skills/overview-format/SKILL.md"
OVERVIEW_TEXTS = (OVERVIEW_SKILL, "plugins/code-review/commands/overview.md", "plugins/code-review/agents/overview-reader.md")
MARKETPLACE = ".omp-plugin/marketplace.json"
L0 = "l0:rules"
REPLAY = "plan-review-replay:plan-review"
REVIEWERS = "plan-review-reviewers:reviewer"
PLANNER = "planning-scenario:planner"
DELIVERY = "delivery-scenario:delivery"
DEBUG = "debug-scenario:debug"
REVIEW = "code-review-omp:code-review"
CLAUDE_REVIEW = "code-review-eval:code-review"
FLOW = "full-flow:flow"
FIX = "fix-hidden-tests:fix"
FIX_AUTO = "fix-hidden-tests:fix-auto"
DISCLOSURE = "CLAUDE.md: the pull request body says that it was not evaluated."


def model_doc(**roles: str) -> bytes:
    rows = "".join(f"  {role}: {model}\n" for role, model in roles.items())
    return f"Description\n\n```yaml\nmodelRoles:\n{rows}```\n".encode()


def targets(result: dict) -> set[str]:
    return {entry["id"] for entry in result["requirements"]}


class RuleSelectionTests(unittest.TestCase):
    def assert_l0_is_subset(self, paths: list[str], result: dict) -> None:
        controls = [{"id": module, "module": module} for module in MODULES]
        _, selected_modules = select_l0(paths, controls)
        required_modules = {module for req in result["requirements"] for module in req.get("modules", ())}
        self.assertLessEqual(required_modules, set(selected_modules))

    def test_each_rule_selects_its_targets(self) -> None:
        examples = (
            ("tests", "scripts/test_av_eval_select.py", ()),
            ("omp-manifest", DELIVERY_PACKAGE, ()),
            ("plan-review", "omp/native/plan-review/scripts/records_setting.py", (L0, REPLAY)),
            ("overview", "plugins/code-review/skills/overview-format/template.html", (L0,)),
            ("review-manifest", REVIEW_MANIFEST, (L0,)),
            ("code-review", "plugins/code-review/agents/challenger.md", (L0, CLAUDE_REVIEW)),
            ("claude-manifest", "plugins/qa/.claude-plugin/plugin.json", ()),
            ("plan-review-copy", "plugins-omp/plan-review/extensions/plan-review.ts", (L0,)),
            ("review-agents", "plugins-omp/code-review/agents/challenger.md", (REVIEW, "role-decisions:challenger")),
            ("side-agents", "plugins-omp/code-review/agents/overview-reader.md", ("role-decisions:overview-reader",)),
            ("fix-agent", "plugins-omp/code-review/agents/fix-auto.md", (FIX_AUTO, FIX)),
            ("fixes", "plugins-omp/code-review/commands/fix-report.md", (FIX,)),
            ("review-handoff", "plugins-omp/code-review/skills/verdict-protocol/SKILL.md", (REVIEW, FLOW)),
            ("review-uncovered", "plugins-omp/code-review/commands/overview.md", ()),
            ("review-skills", "plugins-omp/code-review/skills/docs-drift/SKILL.md", (REVIEW,)),
            ("qa-agents", "plugins-omp/qa/agents/be-tester.md", ("qa-scenario:be-tester",)),
            ("qa-testing", "plugins-omp/qa/skills/fe-testing/SKILL.md", ("qa-scenario:fe-tester",)),
            ("qa-planning", "plugins-omp/qa/commands/create-plan.md", ("qa-scenario:test-planner", "qa-scenario:test-plan-reviewer")),
            ("qa-config", "plugins-omp/qa/skills/env-config/SKILL.md", ("qa-scenario:config-author",)),
            ("qa-handoff", "plugins-omp/qa/commands/run.md", ("qa-scenario:coordinator", FLOW)),
            ("qa-other", "plugins-omp/qa/skills/loop-engineering/SKILL.md", ("qa-scenario:coordinator",)),
            ("debug", "plugins-omp/delivery/skills/debugging/SKILL.md", (DEBUG,)),
            ("delivery-extension", DELIVERY_EXTENSION, (L0, DELIVERY, FLOW)),
            ("delivery-handoff", "plugins-omp/delivery/scripts/route_task.py", (L0, DELIVERY, FLOW)),
            ("delivery-other", "plugins-omp/python-developer/skills/tdd-workflow/SKILL.md", (DELIVERY,)),
            ("commit-text", "plugins-omp/commit/commands/commit.md", ()),
            ("rust-text", "plugins-omp/rust-developer/skills/tokio-patterns/SKILL.md", ()),
            ("omp-code", "plugins-omp/qa/skills/engine/scripts/qa.py", (L0,)),
            ("commit-code", "plugins-omp/commit/extensions/claude-hooks.ts", ()),
            ("omp-source", "omp/claude-hooks/claude-hooks.ts", (L0,)),
            ("claude-code", "plugins/delivery/scripts/route_task.py", (L0,)),
            ("claude-only", "plugins/web-auditor/commands/audit.md", ()),
            ("evaluators", "scripts/eval_select.py", (L0,)),
            ("models", MODEL_DOCS[0], ()),
            ("docs", "README.md", ()),
            ("tooling", ".github/workflows/l0-replay.yml", ()),
        )
        self.assertEqual({name for name, _, _ in examples}, {rule.name for rule in RULES})

        for name, path, expected in examples:
            with self.subTest(path=path):
                result = select([Change(path, None, None)])
                self.assertEqual(result["paths"][0]["rule"], name)
                self.assertTrue(result["paths"][0]["why"])
                self.assertEqual(result["paths"][0]["targets"], sorted(expected))
                self.assertEqual(targets(result), set(expected))
                self.assert_l0_is_subset([path], result)

    def test_rust_developer_sources_need_l0_and_its_text_has_no_evaluator(self) -> None:
        source = "plugins/rust-developer/agents/developer.md"
        result = select([Change(source, None, None)])
        self.assertEqual(result["paths"][0]["rule"], "omp-source")
        self.assertEqual(targets(result), {L0})

        generated = "plugins-omp/rust-developer/agents/developer.md"
        result = select([Change(generated, None, None)])
        self.assertEqual(result["uncovered"], [{"path": generated, "why": "No evaluator runs this text."}])
        self.assertEqual(result["unknown"], [])

    def test_mixed_change_combines_requirements_with_sorted_attribution(self) -> None:
        qa = "plugins-omp/qa/commands/run.md"
        review = "plugins-omp/code-review/commands/review.md"
        paths = [review, qa, "README.md", "plugins/code-review/commands/review.md"]
        result = select([Change(path, None, None) for path in paths])
        requirements = result["requirements"]
        self.assertEqual([row["id"] for row in requirements], sorted((FLOW, REVIEW, CLAUDE_REVIEW, L0, "qa-scenario:coordinator")))
        self.assertEqual([row["path"] for row in result["paths"]], sorted(paths))
        flow = next(row for row in requirements if row["id"] == FLOW)
        self.assertEqual(flow["paths"], [review, qa])
        self.assertEqual(flow["metric_profile_id"], FLOW)
        self.assertEqual((flow["work_unit"], flow["cost_metric"], flow["time_metric"]), ("card", "cost_per_success", "wait_s"))
        self.assertEqual(flow["stage"], "release")
        self.assertFalse(flow["blocking"])
        self.assertEqual(
            {row["trial"]: row["why"] for row in result["not_needed"]},
            dict.fromkeys(TRIALS.keys() - {row["trial"] for row in requirements}, "No changed path selects it."),
        )
        self.assert_l0_is_subset(paths, result)

    def test_omp_only_changes_keep_claude_disclosure_and_explain_generated_scope(self) -> None:
        preamble = "omp/preamble.md"
        paths = [preamble, "plugins-omp/qa/agents/be-tester.md", "plugins-omp/code-review/agents/challenger.md"]
        result = select([Change(path, None, None) for path in paths])
        self.assertEqual(targets(result), {"qa-scenario:be-tester", "role-decisions:challenger", REVIEW, L0})
        self.assertEqual(result["notes"], [DISCLOSURE])
        preamble_row = next(row for row in result["paths"] if row["path"] == preamble)
        self.assertIn("code-review, qa", preamble_row["why"])
        self.assert_l0_is_subset(paths, result)

        for path, notes in (
            ("plugins/code-review/tests/test_eval.py", [DISCLOSURE]),
            ("plugins/code-review/commands/review.md", []),
        ):
            with self.subTest(path=path):
                result = select([Change(preamble, None, None), Change(path, None, None)])
                self.assertEqual(result["notes"], notes)
                self.assertIn("the generated edition is unchanged", result["paths"][0]["why"])

    def test_shared_hook_and_unknown_paths_require_all_controls(self) -> None:
        for path, name, unknown in (
            ("omp/claude-hooks/claude-hooks.ts", "omp-source", []),
            ("another/tool.py", "unknown", ["another/tool.py"]),
        ):
            with self.subTest(path=path):
                result = select([Change(path, None, None)])
                self.assertEqual(result["unknown"], unknown)
                self.assertEqual(result["paths"][0]["rule"], name)
                self.assertEqual(result["requirements"][0]["modules"], sorted(MODULES))
                self.assertEqual(result["requirements"][0]["paths"], [path])
                self.assert_l0_is_subset([path], result)

    def test_tests_and_documentation_need_no_trials(self) -> None:
        for paths in (
            ("plugins/code-review/tests/test_eval.py", "omp/native/plan-review/tests/plan-review.test.ts", "omp/claude-hooks/tests/format.test.ts"),
            ("README.md", "docs/plugins/qa.md"),
            (),
        ):
            with self.subTest(paths=paths):
                result = select([Change(path, None, None) for path in paths])
                self.assertEqual(result["requirements"], [])
                self.assertEqual(result["unknown"], [])
                self.assertTrue(all(row["why"] for row in result["paths"]))
                self.assert_l0_is_subset(list(paths), result)

    def test_uncovered_reasons_distinguish_claude_only_from_unexercised_omp_text(self) -> None:
        review = "plugins-omp/code-review/commands/overview.md"
        claude = "plugins/delivery/commands/execute.md"
        result = select([Change(review, None, None), Change(claude, None, None)])
        self.assertEqual(result["uncovered"], [
            {"path": review, "why": "No evaluator runs this text."},
            {"path": claude, "why": "Claude Code only: docs/contributing.md asks for a run on a real project."},
        ])
        self.assertEqual(result["unknown"], [])


class ProbeTests(unittest.TestCase):
    def test_plan_review_selects_only_changed_facets(self) -> None:
        source = (REPO / PLAN_REVIEW).read_bytes()
        for before, after, expected in (
            (b"15 * 60_000", b"20 * 60_000", {REVIEWERS}),
            (b"// so a rename fails those tests.", b"// Keep this name stable.", set()),
            (b"This session has the plan-review plugin:", b"Plan Review is installed:", {PLANNER}),
            (b"const MAX_ROUNDS = 2;", b"const MAX_ROUNDS = 3;", {PLANNER}),
            (b"const body = writable ? withoutOpenFindings(plan.content) : plan.content;",
             b"const body = plan.content;", {REVIEWERS}),
            (b"const REVIEWER_ARGS =", b"const RETIRED_ARGS =", {REVIEWERS}),
            (b"const REVIEWER_ARGS =", b"const REVIEWER_ARGS = []; const REVIEWER_ARGS =", {REVIEWERS}),
            (b"Plan (${plan.url}):", b"Proposal (${plan.url}):", {REVIEWERS}),
        ):
            with self.subTest(before=before, after=after):
                edited = source.replace(before, after, 1)
                self.assertNotEqual(edited, source)
                self.assertEqual(targets(select([Change(PLAN_REVIEW, source, edited)])), {L0, REPLAY} | expected)

    def test_unresolved_prompt_interpolation_uses_the_whole_file(self) -> None:
        source = (REPO / PLAN_REVIEW).read_bytes()
        for declaration in (
            b"import { MAX_ROUNDS } from './limits';",
            b"const MAX_ROUNDS = 2;\nfunction other() { const MAX_ROUNDS = 3; }",
        ):
            with self.subTest(declaration=declaration):
                before = source.replace(b"export const MAX_ROUNDS = 2;", declaration)
                after = before + b"\n// An unrelated comment.\n"
                self.assertEqual(targets(select([Change(PLAN_REVIEW, before, after)])), {L0, REPLAY, PLANNER})

    def test_unclosed_reviewer_block_comment_uses_the_whole_file(self) -> None:
        source = (
            b"const REVIEW_TIMEOUT_MS = 100;\n"
            b"const REVIEWER_ARGS = [];\n"
            b"const REVIEWER_PROMPT = `review`;\n"
            b"const PLAN_REVIEW_PROMPT = `plan`;\n"
            b'const result = await pi.exec("omp", /* note{end});\n'
        )
        for end, expected in ((b" */ []", {L0, REPLAY}), (b"", {L0, REPLAY, REVIEWERS})):
            with self.subTest(end=end):
                before = source.replace(b"{end}", end)
                after = before + b"// An unrelated comment.\n"
                self.assertEqual(targets(select([Change(PLAN_REVIEW, before, after)])), expected)

    def test_delivery_template_includes_escaped_backticks_and_semicolons(self) -> None:
        before = b"const PLAN_FORMAT = `An escaped \\`; change text here`;\nconst OTHER = 0;\n"
        for after, extra in (
            (before.replace(b"text here", b"this text"), {PLANNER, DEBUG}),
            (before.replace(b"OTHER = 0", b"OTHER = 1"), set()),
        ):
            with self.subTest(after=after):
                self.assertEqual(targets(select([Change(DELIVERY_EXTENSION, before, after)])), {L0, DELIVERY, FLOW} | extra)

    def test_advisor_recommendation_is_checked_in_each_document_and_deduplicated(self) -> None:
        expected = {REPLAY, REVIEWERS, "qa-scenario:test-plan-reviewer", DEBUG}
        for paths in ((MODEL_DOCS[0],), (MODEL_DOCS[1],), MODEL_DOCS):
            with self.subTest(paths=paths):
                changes = [Change(path, model_doc(advisor="host/old"), model_doc(advisor="host/new")) for path in paths]
                result = select(changes)
                self.assertEqual(targets(result), expected)
                self.assertEqual(len(result["requirements"]), len(expected))
                self.assertTrue(all(row["paths"] == sorted(paths) for row in result["requirements"]))

    def test_model_prose_and_later_examples_are_not_recommendations(self) -> None:
        original = model_doc(executor="host/current:xhigh") + model_doc(judge="local/example")
        prose_edit = (
            original.replace(b"Description", b"New description")
            .replace(b"local/example", b"local/alternate")
            .replace(b"\n", b"\r\n")
        )
        self.assertEqual(recommended_models(original), {"executor": "host/current:xhigh"})
        self.assertEqual(targets(select([Change(MODEL_DOCS[0], original, prose_edit)])), set())

    def test_yaml_examples_inside_a_longer_fence_are_not_recommendations(self) -> None:
        example = b"  ````markdown\r\n" + model_doc(advisor="local/example")
        self.assertEqual(recommended_models(example), {})

        doc = example + b"   ````` \t\r\n" + model_doc(advisor="host/current")
        self.assertEqual(recommended_models(doc), {"advisor": "host/current"})

    def test_executor_and_other_runner_roles_route_to_their_actual_trials(self) -> None:
        for role, expected in (
            ("executor", {DELIVERY, DEBUG, FIX, FIX_AUTO}),
            ("plan", {PLANNER, "qa-scenario:test-planner", "qa-scenario:config-author"}),
            ("tester", {"qa-scenario:be-tester", "qa-scenario:fe-tester", "qa-scenario:desktop-tester"}),
            ("judge", {DELIVERY, FIX}),
            ("code_review", {
                "code-review-omp:code-review",
                "role-decisions:security-auditor",
                "role-decisions:code-quality-auditor",
                "role-decisions:documentation-auditor",
                "delivery-scenario:delivery",
                "debug-scenario:debug",
            }),
            ("challenger", {
                "code-review-omp:code-review",
                "role-decisions:challenger",
                "role-decisions:cross-verifier",
                "role-decisions:overview-reader",
                "delivery-scenario:delivery",
                "debug-scenario:debug",
            }),
            ("analyst", {
                "fix-hidden-tests:fix",
                "role-decisions:feedback-analyzer",
                "delivery-scenario:delivery",
                "debug-scenario:debug",
            }),
        ):
            with self.subTest(role=role):
                before = model_doc(**{role: "host/old"})
                after = model_doc(**{role: "host/new"})
                self.assertEqual(targets(select([Change(MODEL_DOCS[0], before, after)])), expected)

    def test_removing_the_model_block_selects_all_its_roles(self) -> None:
        before = model_doc(**dict.fromkeys(ROLE_TARGETS, "host/model"))
        result = select([Change(MODEL_DOCS[0], before, b"No recommendations remain.")])
        self.assertEqual(targets(result), {f"{trial}:{role}" for group in ROLE_TARGETS.values() for trial, role in group})

    def test_unknown_or_ambiguous_recommendations_require_attention(self) -> None:
        duplicate = model_doc(advisor="host/model").replace(b"```\n", b"  advisor: host/other\n```\n")
        with self.assertRaisesRegex(ValueError, "advisor"):
            recommended_models(duplicate)

        advisor = model_doc(advisor="host/model")
        for after in (
            model_doc(unrecognized_role="host/model"),
            duplicate,
            advisor.replace(b"  advisor:", b"    advisor:"),
            advisor.replace(b"  advisor:", b"\tadvisor:"),
        ):
            path = MODEL_DOCS[1]
            with self.subTest(after=after):
                result = select([Change(path, None, after)])
                self.assertEqual(result["unknown"], [path])
                self.assertEqual(result["paths"][0]["rule"], "unknown")
                self.assertEqual(targets(result), {L0})
                self.assertEqual(result["requirements"][0]["modules"], scope(path)[0])


class RuntimeIdentityTests(unittest.TestCase):
    def test_delivery_tracks_native_plan_generation_and_installed_runtime_files(self) -> None:
        inputs = TRIALS["delivery-scenario"].inputs
        assert inputs is not None
        for path in (PLAN_REVIEW, NATIVE_MANIFEST, DELIVERY_PACKAGE, MARKETPLACE, "plugins-omp/php-developer/agents/developer.md"):
            with self.subTest(path=path):
                self.assertIsNotNone(inputs.fullmatch(path))
        self.assertIsNone(inputs.fullmatch("plugins-omp/qa/commands/run.md"))
        self.assertIsNone(inputs.fullmatch("plugins-omp/rust-developer/agents/developer.md"))

    def test_debug_tracks_every_installed_plugin_and_catalog_but_not_uninstalled_source(self) -> None:
        inputs = TRIALS["debug-scenario"].inputs
        assert inputs is not None
        for path in (MARKETPLACE, DELIVERY_PACKAGE, "plugins-omp/qa/commands/run.md", "plugins-omp/plan-review/.omp-plugin/plugin.json"):
            with self.subTest(path=path):
                self.assertIsNotNone(inputs.fullmatch(path))
        self.assertIsNone(inputs.fullmatch(PLAN_REVIEW))

    def test_manifest_projection_ignores_versions_but_not_extension_registration(self) -> None:
        before = b'{"version":"1.0.0","omp":{"extensions":["./extensions/delivery.ts"]}}'
        version_only = before.replace(b"1.0.0", b"1.1.0")
        entrypoint = version_only.replace(b"delivery.ts", b"new.ts")
        for trial in ("delivery-scenario", "debug-scenario"):
            with self.subTest(trial=trial):
                self.assertEqual(projected_input(trial, DELIVERY_PACKAGE, before), projected_input(trial, DELIVERY_PACKAGE, version_only))
                self.assertNotEqual(projected_input(trial, DELIVERY_PACKAGE, before), projected_input(trial, DELIVERY_PACKAGE, entrypoint))
        self.assertEqual(targets(select([Change(DELIVERY_PACKAGE, before, version_only)])), set())
        self.assertEqual(targets(select([Change(DELIVERY_PACKAGE, before, entrypoint)])), {DELIVERY, DEBUG})

    def test_description_edits_do_not_invalidate_runtime_manifests(self) -> None:
        for path, before, expected in (
            (MARKETPLACE, b'{"plugins":[{"name":"delivery","source":"./delivery","description":"Old text"}]}', set()),
            (DELIVERY_MANIFEST, b'{"name":"delivery","description":"Old text"}', set()),
            (DELIVERY_PACKAGE, b'{"description":"Old text","omp":{"extensions":["./extensions/delivery.ts"]}}', set()),
            (NATIVE_MANIFEST, b'{"name":"plan-review","version":"0.7.3","description":"Old text"}', {L0, REPLAY}),
        ):
            with self.subTest(path=path):
                after = before.replace(b"Old text", b"New text")
                self.assertEqual(targets(select([Change(path, before, after)])), expected)
                for trial in ("delivery-scenario", "debug-scenario"):
                    self.assertEqual(projected_input(trial, path, before), projected_input(trial, path, after))

    def test_overview_release_needs_no_review_eval(self) -> None:
        body = b"---\nname: overview\ndescription: Old text\n---\n\n# Overview\n\n---\n\nOld body\n"
        version = b'{"name":"code-review","version":"2.12.0"}'
        result = select([
            *(Change(path, body, body.replace(b"Old body", b"New body")) for path in OVERVIEW_TEXTS),
            Change("plugins/code-review/skills/overview-format/template.html", None, None),
            Change("plugins/code-review/skills/overview-format/scripts/overview.py", None, None),
            Change(REVIEW_MANIFEST, version, version.replace(b"2.12.0", b"2.12.1")),
        ])
        self.assertEqual(targets(result), {L0})
        self.assertNotIn(REVIEW_MANIFEST, [row["path"] for row in result["uncovered"]])
        self.assertEqual(len(result["uncovered"]), 5)

    def test_what_a_review_session_lists_still_needs_the_eval(self) -> None:
        body = b"---\nname: overview\ndescription: Old text\n---\n\nBody\n"
        manifest = b'{"name":"code-review","version":"2.12.0"}'
        for path, before, after in (
            *((path, body, body.replace(b"Old text", b"New text")) for path in OVERVIEW_TEXTS),
            (OVERVIEW_SKILL, body, None),
            (OVERVIEW_SKILL, None, body),
            (OVERVIEW_SKILL, b"No frontmatter", b"No frontmatter here"),
            (REVIEW_MANIFEST, manifest, manifest.replace(b"}", b',"hooks":"./hooks.json"}')),
            (REVIEW_MANIFEST, manifest, b"not JSON"),
        ):
            with self.subTest(path=path, after=after):
                self.assertEqual(targets(select([Change(path, before, after)])), {L0, CLAUDE_REVIEW})

    def test_native_version_projection_keeps_the_plan_generation_cutoff(self) -> None:
        early = b'{"version":"0.2.0"}'
        replayed = b'{"version":"0.3.0"}'
        later = b'{"version":"0.7.3"}'
        trial = "delivery-scenario"
        self.assertNotEqual(projected_input(trial, NATIVE_MANIFEST, early), projected_input(trial, NATIVE_MANIFEST, replayed))
        self.assertEqual(projected_input(trial, NATIVE_MANIFEST, replayed), projected_input(trial, NATIVE_MANIFEST, later))
        self.assertEqual(targets(select([Change(NATIVE_MANIFEST, early, replayed)])), {L0, REPLAY, DELIVERY})
        self.assertEqual(targets(select([Change(NATIVE_MANIFEST, replayed, later)])), {L0, REPLAY})

    def test_marketplace_projection_tracks_the_plugins_the_runner_installs(self) -> None:
        original = b'{"plugins":[{"name":"qa","source":"./qa","version":"1.0.0"}]}'
        version = original.replace(b"1.0.0", b"1.1.0")
        debug_only = original.replace(b"./qa", b"./other")
        for trial in ("delivery-scenario", "debug-scenario"):
            with self.subTest(trial=trial):
                self.assertEqual(projected_input(trial, MARKETPLACE, original), projected_input(trial, MARKETPLACE, version))
        self.assertEqual(targets(select([Change(MARKETPLACE, original, debug_only)])), {DEBUG})
        self.assertEqual(targets(select([Change(MARKETPLACE, b'{"plugins":[]}', original.replace(b'"qa"', b'"delivery"'))])), {DELIVERY, DEBUG})

    def test_catalog_projection_retains_plugin_root_and_pinned_source(self) -> None:
        before = (
            b'{"metadata":{"pluginRoot":"./plugins-omp"},"plugins":[{"name":"delivery",'
            b'"source":{"source":"github","repo":"AppVerk/delivery","ref":"v1","sha":"first"}}]}'
        )
        for field, value in ((b"./plugins-omp", b"./moved"), (b"v1", b"v2"), (b"first", b"second")):
            with self.subTest(field=field):
                after = before.replace(field, value)
                self.assertEqual(targets(select([Change(MARKETPLACE, before, after)])), {DELIVERY, DEBUG})

    def test_content_probe_boundary(self) -> None:
        for path in (PLAN_REVIEW, DELIVERY_EXTENSION, *MODEL_DOCS, MARKETPLACE, DELIVERY_PACKAGE, NATIVE_MANIFEST,
                     REVIEW_MANIFEST, *OVERVIEW_TEXTS):
            with self.subTest(path=path):
                self.assertTrue(has_probe(path))
        self.assertFalse(has_probe("README.md"))
        self.assertFalse(is_runtime_manifest(DELIVERY_EXTENSION))


class PolicyTests(unittest.TestCase):
    def test_every_tracked_path_has_a_rule(self) -> None:
        paths = git_bytes(REPO, "ls-files", "-z").decode().split("\0")
        self.assertEqual([path for path in paths if path and rule_for(path) is None], [])

    def test_rules_and_role_targets_reference_described_trials(self) -> None:
        for group in (*(rule.targets for rule in RULES), *ROLE_TARGETS.values()):
            for trial, _ in group:
                self.assertIn(trial, TRIALS)
        for name, trial in TRIALS.items():
            with self.subTest(trial=name):
                self.assertIn(trial.work_unit, WORK_KINDS)
                if not trial.blocking:
                    self.assertTrue(trial.why_open)

    def test_claude_eval_rules_are_current(self) -> None:
        self.assertEqual(
            CLAUDE_RULES_SHA256,
            claude_rules_sha256((REPO / "CLAUDE.md").read_text(encoding="utf-8")),
            "Review RULES before updating CLAUDE_RULES_SHA256.",
        )


if __name__ == "__main__":
    unittest.main()
