import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_contract import digest, encode, freeze
from test_av_eval_baseline import FE_TARGET, registered_comparison
from test_av_eval_calibration import TARGET
from test_av_eval_contract import STAMP, inputs
from test_av_eval_evidence import save
from test_av_l0_cli import QA_GENERATED, QA_SOURCE, append, git


SCRIPTS = Path(__file__).resolve().parent
CLI = SCRIPTS / "av_eval_ready.py"
CODE_REVIEW = "code-review-eval:code-review"
REPLAY = "plan-review-replay:plan-review"
DEBUG = "debug-scenario:debug"


class ReadinessCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "candidate's checkout"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.base = self.commit("README.md")
        self.out = self.root / "readiness.json"

    def commit(self, *files: str) -> str:
        for name in files:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Change\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Change for readiness")
        return git(self.repo, "rev-parse", "HEAD")

    def cli(self, command: str, *args: str | Path, code: int = 0, script: Path = CLI, repo: Path | None = None) -> str:
        proc = subprocess.run(
            [sys.executable, script, command, "--repo", self.repo if repo is None else repo, *args],
            capture_output=True, text=True, cwd=self.root, check=False,
        )
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return proc.stdout

    def check_range(self, head: str, *args: str | Path, code: int = 0) -> str:
        return self.cli("check", "--base", self.base, "--head", head,
                        "--stage", "pr", "--out", self.out, *args, code=code)

    def write_json(self, name: str, doc: dict) -> Path:
        path = self.root / name
        path.write_bytes(encode(doc))
        return path

    def index(self, head: str, *cases: tuple[str, str, str, list[str]]) -> Path:
        proof = self.write_json("proof.json", {"complete": True})
        entries = [
            {
                "id": f"evidence-{target}", "target": target, "edition": edition,
                "candidate_sha": head, "baseline_id": "approved", "completed_at": "2026-12-28T00:00:00Z",
                "scope": {"complete": True, "detail": "Complete fixture cohort"},
                "configuration": {"roles": {}, "models": [], "harness": []},
                "verdict": verdict, "blocking_failed": False, "regressions": regressions, "reasons": [],
                "acceptance": {"required": 2, "passed": 2} if target == DEBUG else None,
                "files": [{"root": "eval", "path": proof.name, "sha256": hashlib.sha256(proof.read_bytes()).hexdigest()}],
            }
            for target, edition, verdict, regressions in cases
        ]
        return self.write_json("index.json", {
            "kind": "evidence_index", "schema_version": 1, "entries": entries, "runners": [],
        })

    def package(self, head: str, *commits: str, waivers: dict[str, str] | None = None) -> Path:
        return self.write_json("package.json", {
            "kind": "package", "schema_version": 1, "name": "fixture", "version": "1.0.0",
            "upstream_base": self.base, "fork_head": head, "base": self.base, "head": head,
            "pull_requests": [{
                "number": 61, "title": "Name | `description` \x1b[31m", "waivers": waivers or {},
                "picks": [{"source_sha": sha, "applied_sha": sha, "adapted": None} for sha in commits],
            }],
            "requirements": [{"name": "CI", "state": "met", "detail": "All applicable checks passed"}],
        })

    def test_select_and_check_agree_on_diverged_range_and_check_is_repeatable(self) -> None:
        head = self.commit("plugins/code-review/commands/review.md")
        fork_point = self.base
        git(self.repo, "checkout", "-q", "--detach", fork_point)
        self.base = self.commit("docs/upstream.md")
        selected = self.root / "selection.json"
        markdown = self.cli("select", "--base", self.base, "--head", head, "--out", selected)
        selection = json.loads(selected.read_bytes())
        self.assertEqual((selection["kind"], selection["schema_version"]), ("selection", 1))
        self.assertEqual((selection["base"], selection["merge_base"], selection["head"]), (self.base, fork_point, head))
        self.assertIn("plugins/code-review/commands/review.md", markdown)
        self.assertIn("cost_per_unit", markdown)
        self.assertIn("Not needed", markdown)

        index = self.index(head, (CODE_REVIEW, "claude", "PASS", []))
        args = ("--index", index, "--root", f"eval={self.root}")
        report = self.check_range(head, *args, code=1)
        first = self.out.read_bytes()
        readiness = json.loads(first)
        rows = {row["id"]: row for row in readiness["units"][0]["requirements"]}
        self.assertEqual(set(rows), {"l0:rules", CODE_REVIEW})
        rule_files = ("eval_baseline.py", "eval_contract.py", "eval_experiment.py", "eval_select.py",
                      "eval_ready.py", "l0_select.py", "l0_recordings/index.json")
        expected_fingerprint = digest({name: hashlib.sha256((SCRIPTS / name).read_bytes()).hexdigest() for name in rule_files})
        self.assertEqual(selection["rules_sha256"], expected_fingerprint)
        self.assertEqual(readiness["rules_sha256"], expected_fingerprint)
        self.assertEqual(readiness["outcome"], "INCOMPLETE")
        for requirement in selection["requirements"]:
            self.assertEqual({key: rows[requirement["id"]][key] for key in requirement}, requirement)
        self.assertIn(f"evidence-{CODE_REVIEW}", report)
        self.assertIn("no_history", report)
        command = rows["l0:rules"]["next"]["command"]
        self.assertIn(command, report)
        self.assertIn(f"--base {fork_point} --head {head}", command)
        argv = shlex.split(command)
        self.assertIn("--repo", argv)
        self.assertEqual(argv[argv.index("--repo") + 1], str(self.repo.resolve()))
        self.assertEqual(self.check_range(head, *args, code=1), report)
        self.assertEqual(self.out.read_bytes(), first)

    def test_repo_subdirectory_selects_the_same_range_as_the_root(self) -> None:
        head = self.commit("plugins/code-review/commands/review.md")
        subdir = self.repo / "scripts"
        subdir.mkdir()
        for command, code, extra in (("select", 0, ()), ("check", 1, ("--stage", "pr"))):
            with self.subTest(command=command):
                out = self.root / f"{command}.json"
                args = ("--base", self.base, "--head", head, "--out", out, *extra)
                report = self.cli(command, *args, code=code)
                original = out.read_bytes()
                self.assertEqual(self.cli(command, *args, code=code, repo=subdir), report)
                self.assertEqual(out.read_bytes(), original)

    def test_select_publishes_all_sections_even_with_unknown_paths(self) -> None:
        path = "plugins/code-review/commands/change|`name\x1b.md"
        head = self.commit(path, "unexpected.file", "plugins-omp/code-review/commands/overview.md")
        selected = self.root / "selection.json"
        markdown = self.cli("select", "--base", self.base, "--head", head, "--out", selected, code=1)
        self.assertEqual(json.loads(selected.read_bytes())["unknown"], ["unexpected.file"])
        for section in ("Not needed", "No evaluator", "No rule"):
            self.assertIn(section, markdown)
        self.assertIn("unexpected.file", markdown)
        self.assertIn("plugins-omp/code-review/commands/overview.md", markdown)
        row = next(line for line in markdown.splitlines() if "commands/change" in line)
        self.assertNotIn("\x1b", row)
        self.assertIn(r"\x1b", row)
        self.assertIsNone(re.search(r"(?<!\\)`", row))
        self.assertEqual(len(re.split(r"(?<!\\)\|", row)), 8)

    def test_readiness_exit_codes_include_not_required_pass_and_failure(self) -> None:
        docs = self.commit("docs/guide.md")
        self.assertIn("NOT_REQUIRED", self.check_range(docs))
        self.assertEqual(json.loads(self.out.read_bytes())["outcome"], "NOT_REQUIRED")

        head = self.commit("plugins-omp/delivery/commands/debug.md")
        for verdict, code in (("PASS", 0), ("FAIL", 1)):
            with self.subTest(verdict=verdict):
                index = self.index(head, (DEBUG, "omp", verdict, []))
                report = self.cli("check", "--base", docs, "--head", head, "--stage", "release",
                                  "--out", self.out, "--index", index, "--root", f"eval={self.root}", code=code)
                self.assertIn(verdict, report)
                self.assertEqual(json.loads(self.out.read_bytes())["outcome"], verdict)

    def test_pr_summary_distinguishes_nonblocking_trials_from_required_approval(self) -> None:
        head = self.commit("plugins-omp/delivery/scripts/route_task.py")
        target = "delivery-scenario:delivery"
        index = self.write_json("index.json", {
            "kind": "evidence_index", "schema_version": 1, "entries": [],
            "runners": [{
                "target": target, "command": "delivery-trial {head}", "maximum_usd": 42,
                "excludes": [], "approval_ref": None, "duration_reason": "no_history",
                "configuration": {"roles": {"executor": "provider/model"}, "models": [], "harness": []},
            }],
        })

        report = self.check_range(head, "--index", index, code=1)
        self.assertIn("| Requirement | State | Blocks | Reason |", report)
        delivery = next(line for line in report.splitlines() if line.startswith(f"| {target} |"))
        self.assertIn("| missing | no | no_evidence; Required before release. |", delivery)
        self.assertIn("| 42 USD | no_history | required |", delivery)
        self.assertIn(f"delivery-trial {head}", report)
        self.assertIn("| full-flow:flow | missing | no | "
                      "no_evidence; No tool runs this trial on a candidate revision yet. |", report)

    def test_readiness_blocks_when_a_failed_run_loses_its_proof(self) -> None:
        head = self.commit("plugins-omp/delivery/commands/debug.md")
        index = self.index(head, (DEBUG, "omp", "PASS", []))
        doc = json.loads(index.read_bytes())
        passing = doc["entries"][0]
        proof = save(self.root, "failed.json", {"complete": True})
        failed = dict(passing, id="failed-run", verdict="FAIL", blocking_failed=True, files=[proof])
        unknown = dict(failed, id="unknown-run", candidate_sha="0" * 40)
        stale = dict(failed, id="stale-run", candidate_sha=self.base)
        doc["entries"].extend((failed, unknown, stale))
        self.write_json(index.name, doc)
        args = ("--base", self.base, "--head", head, "--stage", "release",
                "--out", self.out, "--index", index, "--root", f"eval={self.root}", "--root", f"r={self.root}")

        self.assertIn("## Readiness: FAIL", self.cli("check", *args, code=1))
        (self.root / proof["path"]).unlink()

        report = self.cli("check", *args, code=1)
        result = json.loads(self.out.read_bytes())
        self.assertEqual(result["outcome"], "INCOMPLETE")
        row = next(row for row in result["units"][0]["requirements"] if row["id"] == DEBUG)
        self.assertEqual((row["state"], row["reason"], row["basis"]["id"]), ("error", "evidence_missing", "failed-run"))
        self.assertIn("## Readiness: INCOMPLETE", report)
        self.assertIn(f"| {DEBUG} | error | yes | evidence_missing | failed-run", report)
        self.assertIn(f"| {DEBUG} | unknown-run | error | unknown_revision |", report)
        self.assertEqual({item["id"] for item in row["rejected"]}, {passing["id"], "unknown-run", "stale-run"})
        self.assertNotIn("stale-run", report)
        self.assertNotIn(passing["id"], report)

    def test_range_waiver_accepts_and_explains_a_metric_regression(self) -> None:
        head = self.commit("plugins/code-review/commands/review.md")
        index = self.index(head, (CODE_REVIEW, "claude", "FAIL", ["latency"]))
        args = ("--index", index, "--root", f"eval={self.root}")
        self.check_range(head, *args, code=1)
        self.assertEqual(json.loads(self.out.read_bytes())["outcome"], "FAIL")

        reason = "Known latency tradeoff"
        report = self.check_range(head, *args, "--waiver", f"latency={reason}", code=1)
        doc = json.loads(self.out.read_bytes())
        row = next(row for row in doc["units"][0]["requirements"] if row["id"] == CODE_REVIEW)
        self.assertEqual(doc["outcome"], "INCOMPLETE")  # L0 is still missing.
        self.assertTrue(row["waived"])
        self.assertIn(f"waived: latency: {reason}", report)

    def test_range_waiver_cannot_hide_a_nonmetric_failure_reason(self) -> None:
        head = self.commit("plugins/code-review/commands/review.md")
        index = self.index(head, (CODE_REVIEW, "claude", "FAIL", ["latency"]))
        doc = json.loads(index.read_bytes())
        reasons = ["latency", "missing_judgment"]
        doc["entries"][0]["reasons"] = reasons
        self.write_json(index.name, doc)

        report = self.check_range(head, "--index", index, "--root", f"eval={self.root}",
                                  "--waiver", "latency=Known latency tradeoff", code=1)

        result = json.loads(self.out.read_bytes())
        row = next(row for row in result["units"][0]["requirements"] if row["id"] == CODE_REVIEW)
        self.assertEqual(result["outcome"], "FAIL")
        self.assertEqual((row["reason"], row["waived"]), ("other_reasons", False))
        self.assertEqual(row["basis"]["reasons"], reasons)
        self.assertIn("missing_judgment", report)

    def test_runner_quote_and_literal_command_are_printed(self) -> None:
        head = self.commit("plugins/code-review/commands/review.md")
        merge_base = self.base
        git(self.repo, "checkout", "-q", "--detach", merge_base)
        self.base = self.commit("docs/upstream.md")
        command = ("./eval.py batch <case> --arm {head} --base {base} --merge-base {merge_base}"
                   " && ./eval.py judge --label 'example````&#39;' > out")
        expected = command.format(head=head, base=self.base, merge_base=merge_base)
        for duration, label in (
            ({"duration_s": {"low": 10, "expected": 20, "high": 30}}, "20 s (10–30 s)"),
            ({"duration_reason": "no_comparable_runs"}, "no_comparable_runs"),
        ):
            with self.subTest(duration=duration):
                index = self.write_json("index.json", {
                    "kind": "evidence_index", "schema_version": 1, "entries": [],
                    "runners": [{"target": CODE_REVIEW, "command": command, "maximum_usd": 460,
                                 "excludes": [], "approval_ref": "approved quote", **duration}],
                })
                report = self.check_range(head, "--index", index, code=1)
                row = next(line for line in report.splitlines() if line.startswith(f"| {CODE_REVIEW} |"))
                self.assertIn(f"| 460 USD | {label} | approved |", row)
                self.assertRegex(report, rf"(?m)^(?P<fence>`{{5,}})\n{re.escape(expected)}\n(?P=fence)$")

    def test_summary_quotes_each_missing_variant_and_rejects_other_baselines(self) -> None:
        head = self.commit("plugins-omp/qa/agents/be-tester.md")
        registry, _, _, _ = registered_comparison(variant="manual", head=head)
        registry, _, _, _ = registered_comparison(registry, variant="automated", head=head)
        registry_path = self.write_json("baselines.json", registry)
        index = self.index(head, (TARGET, "omp", "FAIL", []))
        doc = json.loads(index.read_bytes())
        doc["entries"][0]["acceptance"] = {"required": 2, "passed": 2}
        quotes = (
            ("manual", 5, {"low": 10, "expected": 20, "high": 30}, None, "20 s (10–30 s)", "required"),
            ("automated", 70, {"low": 40, "expected": 50, "high": 60}, "ticket #1", "50 s (40–60 s)", "approved"),
        )
        doc["runners"] = [{
            "target": TARGET, "variant": mode, "command": "qa-" + mode + " {head}",
            "maximum_usd": price, "duration_s": duration, "excludes": [], "approval_ref": approval_ref,
        } for mode, price, duration, approval_ref, _, _ in quotes]
        self.write_json(index.name, doc)

        report = self.check_range(head, "--baselines", registry_path, "--index", index, "--root", f"eval={self.root}")

        self.assertIn(f"- OMP quality: {TARGET}: unconfirmed", report)
        self.assertIn("manual: missing, automated: missing", report)
        self.assertIn(f"| {TARGET} | evidence-{TARGET} | stale | other_baseline |", report)
        for mode, price, _, _, duration_label, approval in quotes:
            with self.subTest(mode=mode):
                label = f"{TARGET} ({mode})"
                row = next((line for line in report.splitlines() if line.startswith(f"| {label} |")), "")
                self.assertIn(f"| {price} USD | {duration_label} | {approval} |", row)
                self.assertIn(f"{label}:\n\n```\nqa-{mode} {head}\n```", report)

    def test_summary_retains_diagnostics_from_the_other_variant(self) -> None:
        head = self.commit("plugins-omp/qa/agents/be-tester.md")
        registry, _, _, manual = registered_comparison(variant="manual", head=head)
        registry, _, _, automated = registered_comparison(registry, variant="automated", head=head)
        registry_path = self.write_json("baselines.json", registry)
        index = self.index(head, (TARGET, "omp", "PASS", []))
        doc = json.loads(index.read_bytes())
        passing = dict(doc["entries"][0], id="automated-pass", baseline_id=automated["quality_baseline_id"],
                       acceptance={"required": 2, "passed": 2})
        failed = dict(passing, id="manual-fail", baseline_id=manual["quality_baseline_id"],
                      acceptance={"required": 2, "passed": 1})
        unverified = dict(passing, id="automated-unverified", files=[dict(passing["files"][0], sha256="0" * 64)])
        incomplete = dict(passing, id="automated-partial", verdict="INCOMPLETE")
        args = ("--baselines", registry_path, "--index", index, "--root", f"eval={self.root}")

        doc["entries"] = [failed, unverified]
        self.write_json(index.name, doc)
        report = self.check_range(head, *args)
        row, = json.loads(self.out.read_bytes())["units"][0]["requirements"]
        self.assertEqual(row["variant_reasons"], {"manual": "acceptance_failed", "automated": "evidence_mismatch"})
        self.assertIn(f"| {TARGET} (automated) | error | — | evidence_mismatch |", report)

        doc["entries"] = [passing, incomplete]
        self.write_json(index.name, doc)
        report = self.check_range(head, *args)
        row, = json.loads(self.out.read_bytes())["units"][0]["requirements"]
        self.assertEqual(row["variants"], {"manual": "missing", "automated": "checked"})
        self.assertEqual(row["rejected"], [{"id": "automated-partial", "state": "incomplete", "reason": "verdict_incomplete"}])
        self.assertIn(f"| {TARGET} | automated-partial | incomplete | verdict_incomplete |", report)

    def test_bundle_rejection_is_printed_and_registry_distinguishes_roles(self) -> None:
        head = self.commit("plugins-omp/qa/agents/be-tester.md", "plugins-omp/qa/agents/fe-tester.md")
        catalog, profile, plan = inputs()
        series_id = "run | `holdout` \x1b[31m"
        plan.update(series_id=series_id, git_base_sha=self.base, candidate_sha=head, metric_profile_id=TARGET)
        plan["candidate"]["revision"] = profile["baseline"]["revision"] = head
        plan["rules"][0]["source"]["metric_profile_id"] = TARGET
        profile["metric_profiles"][TARGET] = profile["metric_profiles"].pop("quality")
        frozen = save(self.root, "plan.lock.json", freeze(catalog, profile, plan, STAMP))
        bundle = self.write_json("bundle.json", {
            "kind": "bundle", "schema_version": 1,
            "series": [{"series_id": series_id, "git_base_sha": self.base, "candidate_sha": head, "started_at": STAMP,
                        "frozen_plan": frozen, "sources": []}],
        })
        registry, _, _, _ = registered_comparison(target=FE_TARGET, head=head)
        registry_path = self.write_json("baselines.json", registry)
        self.check_range(head)
        self.assertEqual(json.loads(self.out.read_bytes())["units"][0]["omp_quality"]["state"], "missing")

        report = self.check_range(head, "--bundle", bundle, "--baselines", registry_path, "--root", f"r={self.root}")
        doc = json.loads(self.out.read_bytes())
        self.assertEqual(doc["units"][0]["omp_quality"]["state"], "missing")
        self.assertEqual(doc["units"][0]["omp_quality"]["targets"], {TARGET: "missing", FE_TARGET: "unconfirmed"})
        self.assertEqual(doc["ignored"], [{"id": series_id, "target": TARGET, "reason": "no_trial_contract"}])
        self.assertIn("### Ignored evidence", report)
        self.assertNotIn("\x1b", report)
        self.assertIn(rf"- run &#124; &#96;holdout&#96; \x1b[31m ({TARGET}): no_trial_contract", report)

        self.check_range(head, "--baselines", self.write_json("invalid.json", {}), code=2)

    def test_invalid_index_is_not_readiness_evidence_and_creates_no_output(self) -> None:
        head = self.commit("docs/guide.md")
        for name, body in (("index.json", '{"kind":"evidence_index","schema_version":1,"entries":[],"runners":{}}'),
                           ("COMPARE-looks-like-PASS.md", "# Result: PASS\n")):
            with self.subTest(name=name):
                index = self.root / name
                index.write_text(body, encoding="utf-8")
                self.check_range(head, "--index", index, code=2)
                self.assertFalse(self.out.exists())

    def test_bad_revision_and_missing_waiver_reason_create_no_output(self) -> None:
        head = self.commit("docs/guide.md")
        self.cli("select", "--base", self.base, "--head", "missing-revision", "--out", self.out, code=2)
        self.assertFalse(self.out.exists())
        for waiver in ("metric", "metric=", "metric=  "):
            with self.subTest(waiver=waiver):
                self.check_range(head, "--waiver", waiver, code=2)
                self.assertFalse(self.out.exists())

    def test_package_exit_one_writes_scope_and_preserves_reused_evidence_and_waiver(self) -> None:
        changed = self.commit("plugins/code-review/commands/review.md", "omp/native/plan-review/notes.md")
        head = self.commit("docs/guide.md")
        reason = "Known latency tradeoff"
        package = self.package(head, changed, head, waivers={"latency": reason})
        index = self.index(changed, (REPLAY, "none", "PASS", []), (CODE_REVIEW, "claude", "FAIL", ["latency"]))
        scope = self.root / "scope.json"
        report = self.cli("check", "--package", package, "--stage", "release", "--index", index,
                          "--root", f"eval={self.root}", "--out", self.out, "--scope-out", scope, code=1)
        self.assertNotIn("\x1b", report)
        self.assertIn(r"\x1b[31m", report)
        doc = json.loads(self.out.read_bytes())
        self.assertEqual(doc["outcome"], "INCOMPLETE")  # The L0 evidence is still missing.
        for unit in doc["units"]:
            rows = {row["id"]: row for row in unit["requirements"]}
            self.assertEqual(rows[REPLAY]["state"], "reused")
            self.assertTrue(rows[CODE_REVIEW]["waived"])
        scope_doc = json.loads(scope.read_bytes())
        self.assertEqual(scope_doc["kind"], "scope")
        self.assertEqual(scope_doc["pull_requests"][0]["title"], "Name | `description` \x1b[31m")
        self.assertIn({"name": CODE_REVIEW, "state": "met", "detail": f"latency: {reason}"}, scope_doc["requirements"])

    def test_bad_package_output_arguments_leave_both_outputs_untouched(self) -> None:
        head = self.commit("docs/guide.md")
        package = self.package(head, head)
        occupied = self.root / "occupied.json"
        occupied.write_text("unrelated", encoding="utf-8")
        for scope in (occupied, self.out, self.root / "missing" / "scope.json"):
            with self.subTest(scope=scope):
                self.cli("check", "--package", package, "--stage", "release", "--out", self.out,
                         "--scope-out", scope, code=2)
                self.assertFalse(self.out.exists())
                self.assertFalse((self.root / "missing").exists())
                self.assertEqual(occupied.read_text(encoding="utf-8"), "unrelated")
        self.cli("check", "--package", package, "--base", self.base, "--stage", "pr", "--out", self.out, code=2)
        self.assertFalse(self.out.exists())

    def test_trusted_scripts_can_verify_l0_outside_a_checkout(self) -> None:
        for location in (QA_SOURCE, QA_GENERATED):
            shutil.copytree(SCRIPTS.parent / location, self.repo / location, ignore=shutil.ignore_patterns("__pycache__"))
        self.base = self.commit()
        for location in (QA_SOURCE, QA_GENERATED):
            append(self.repo / location / "qa.py", "\n# Candidate change\n")
        head = self.commit()
        l0 = self.root / "l0"
        self.cli("run", "--base", self.base, "--head", head, "--out", l0, script=SCRIPTS / "av_l0.py")

        external = self.root / "trusted" / "scripts"
        shutil.copytree(SCRIPTS, external, ignore=shutil.ignore_patterns("test_*", "__pycache__"))
        for command, extra in (("select", ()), ("check", ("--stage", "pr", "--l0", l0))):
            with self.subTest(command=command):
                out = self.root / f"{command}.json"
                args = ("--base", self.base, "--head", head, "--out", out, *extra)
                self.cli(command, *args)
                original = out.read_bytes()
                self.cli(command, *args, script=external / CLI.name)
                self.assertEqual(out.read_bytes(), original)
                if command == "check":
                    doc = json.loads(original)
                    row = next(row for row in doc["units"][0]["requirements"] if row["id"] == "l0:rules")
                    self.assertEqual((row["state"], doc["outcome"]), ("checked", "PASS"))


if __name__ == "__main__":
    unittest.main()
