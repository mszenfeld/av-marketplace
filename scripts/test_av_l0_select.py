import unittest

from l0_select import model_trial, model_trial_reason, rules_changed, scope, select


class SelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.all_modules = ["code-review", "delivery", "evaluation", "plan-review", "qa"]
        self.controls = [
            {"module": module, "id": f"{module}.{name}"}
            for module in reversed(self.all_modules)
            for name in ("second", "first")
        ]

    def test_selects_only_controls_for_the_changed_plugin(self) -> None:
        path = "plugins/qa/skills/engine/scripts/qa.py"

        self.assertEqual(
            select([path], self.controls),
            ([{"path": path, "modules": ["qa"], "why": "module"}], ["qa.first", "qa.second"]),
        )

    def test_maps_source_generated_overlay_documentation_and_evaluation_paths(self) -> None:
        for path, module in (
            ("plugins-omp/qa/scripts/qa.py", "qa"),
            ("omp/native/plan-review/extensions/plan-review.ts", "plan-review"),
            ("omp/overlay/code-review.json", "code-review"),
            ("docs/plugins/delivery.md", "delivery"),
            ("docs/plugins/qa/desktop.md", "qa"),
            ("scripts/eval_result.py", "evaluation"),
            ("scripts/av_eval.py", "evaluation"),
            ("scripts/test_av_eval_result.py", "evaluation"),
            ("docs/evaluations.md", "evaluation"),
        ):
            with self.subTest(path=path):
                self.assertEqual(scope(path), ([module], "module"))

    def test_shared_config_takes_precedence_over_the_plugin_prefix(self) -> None:
        path = "plugins/qa/skills/engine/scripts/av_config/loader.py"

        self.assertEqual(
            select([path], self.controls),
            (
                [{"path": path, "modules": self.all_modules, "why": "shared"}],
                sorted(control["id"] for control in self.controls),
            ),
        )

    def test_unknown_paths_include_readme_and_workflows_and_select_all_controls(self) -> None:
        for path in ("other/tool.py", "README.md", ".github/workflows/l0-replay.yml"):
            with self.subTest(path=path):
                self.assertEqual(
                    select([path], self.controls),
                    (
                        [{"path": path, "modules": self.all_modules, "why": "unknown"}],
                        sorted(control["id"] for control in self.controls),
                    ),
                )

    def test_selects_union_with_sorted_paths_and_no_repeated_control(self) -> None:
        qa = "plugins/qa/skills/engine/scripts/qa.py"
        review = "plugins/code-review/agents/challenger.md"
        generated_qa = "plugins-omp/qa/skills/engine/scripts/qa.py"

        self.assertEqual(
            select([qa, review, generated_qa], self.controls),
            (
                [
                    {"path": generated_qa, "modules": ["qa"], "why": "module"},
                    {"path": review, "modules": ["code-review"], "why": "module"},
                    {"path": qa, "modules": ["qa"], "why": "module"},
                ],
                ["code-review.first", "code-review.second", "qa.first", "qa.second"],
            ),
        )

    def test_no_changes_selects_nothing(self) -> None:
        self.assertEqual(select([], self.controls), ([], []))

    def test_replay_rules_and_grader_are_reported_but_other_shared_files_are_not(self) -> None:
        rule_paths = ["scripts/av_l0.py", "scripts/l0_recordings/index.json"]
        other_shared = [
            ".claude-plugin/marketplace.json",
            ".omp-plugin/marketplace.json",
            "omp/preamble.md",
            "scripts/build_omp_edition.py",
        ]

        for path in rule_paths + other_shared:
            with self.subTest(path=path):
                self.assertEqual(scope(path), (self.all_modules, "shared"))
        grader = ["scripts/av_eval.py", "scripts/eval_result.py"]
        self.assertEqual(
            rules_changed([*reversed(rule_paths), *other_shared, *grader, "scripts/test_av_eval_result.py"]),
            sorted([*rule_paths, *grader]),
        )


class ModelTrialTests(unittest.TestCase):
    def test_maintainer_eval_covers_all_claude_code_review_sources_except_tests(self) -> None:
        mandatory = [
            "plugins/code-review/.claude-plugin/plugin.json",
            "plugins/code-review/agents/challenger.md",
            "plugins/code-review/scripts/extract-issue-ids.sh",
        ]
        excluded = [
            "plugins/code-review/tests/test_overview.py",
            "plugins/code-review/tests/fixtures/review.md",
            "plugins-omp/code-review/agents/challenger.md",
            "scripts/build_omp_edition.py",
        ]

        self.assertEqual(model_trial([*reversed(mandatory), *excluded]), mandatory)
        for path in mandatory:
            with self.subTest(path=path):
                self.assertEqual(model_trial_reason(path), "code-review-eval-required")
        for path in excluded:
            with self.subTest(path=path):
                self.assertIsNone(model_trial_reason(path))

    def test_maintainer_replay_covers_all_plan_review_sources_except_tests(self) -> None:
        mandatory = [
            "omp/native/plan-review/.omp-plugin/plugin.json",
            "omp/native/plan-review/extensions/nested/helper.ts",
            "omp/native/plan-review/extensions/plan-review.ts",
            "omp/native/plan-review/package.json",
        ]
        excluded = ["omp/native/plan-review/tests/plan-review.test.ts", "plugins-omp/plan-review/package.json"]

        self.assertEqual(model_trial([*reversed(mandatory), *excluded]), mandatory)
        for path in mandatory:
            with self.subTest(path=path):
                self.assertEqual(model_trial_reason(path), "plan-review-eval-required")

    def test_prompt_paths_are_flagged_without_implying_a_maintainer_eval(self) -> None:
        advisory = [
            "docs/oh-my-pi.md",
            "docs/plugins/plan-review.md",
            "omp/native/delivery/commands/ship.md",
            "omp/native/delivery/extensions/delivery.ts",
            "omp/overlay/code-review.json",
            "omp/preamble.md",
            "plugins/qa/skills/engine/SKILL.md",
        ]
        unflagged = [
            "docs/oh-my-pi.md.bak",
            "omp/native/delivery/extensions/nested/helper.ts",
            "plugins-omp/code-review/agents/challenger.md",
            "plugins/qa/skills/engine/scripts/qa.py",
        ]

        self.assertEqual(model_trial([*reversed(advisory), *unflagged]), advisory)
        for path in advisory:
            with self.subTest(path=path):
                self.assertEqual(model_trial_reason(path), "model-trial-recommended")
