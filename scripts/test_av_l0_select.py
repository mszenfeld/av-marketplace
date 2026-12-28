import unittest

from l0_select import rules_changed, scope, select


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
