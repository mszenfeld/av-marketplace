import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import av_l0
from eval_contract import Invalid, encode, loads
from eval_select import Change
from l0_replay import (
    BUN_INSTALL,
    MODULE_DEADLINE_S,
    OMP_INSTALL,
    Recording,
    ReplayWork,
    Tree,
    default_base,
    driver_env,
    export_revision,
    export_worktree,
    omp_modules,
    trusted_scripts,
    verify_trusted,
)
from l0_result import Recordings

REPO = Path(__file__).resolve().parents[1]
RECORDINGS = REPO / "scripts/l0_recordings"
QA_SOURCE = "plugins/qa/skills/engine/scripts"
QA_GENERATED = "plugins-omp/qa/skills/engine/scripts"
FALSE_ALARM = "code-review.false-alarm"
INDEX = loads((RECORDINGS / "index.json").read_bytes())
MUTATIONS = (
    (("plan-review.blocker-after-edit",), "plan-review.ts",
     'if (review?.hash === hash && review.outcome !== "revise" && review.outcome !== "unavailable") return undefined;',
     "if (review) return undefined;"),
    (("code-review.challenger-drops-defect", FALSE_ALARM), "extract-issue-ids.sh",
     "PREFIX_RE='(SEC|PERF|ARCH|MAINT|DOC|COMP)'", "PREFIX_RE='(PERF)'"),
    (("qa.pass-without-evidence",), "qa_engine/verdicts.py",
     'skipped: JSON = {"status": "SKIP", "observed_status": None',
     'skipped: JSON = {"status": "PASS", "observed_status": 200'),
    (("qa.skip",), "qa_engine/verdicts.py", ', ("SKIP", "skip"))', ")"),
    (("delivery.diagnosis-without-evidence",), "debug_report.py", "if item not in evidence:", "if False:"),
    (("evaluation.model-after-limit",), "eval_evidence.py", 'status = "substituted"', 'status = "matched"'),
    (("evaluation.resume-billing",), "eval_adapters.py", "name not in entry or entry[name][0] == event", "True"),
    (("evaluation.edition",), "eval_result.py", 'digest(observed) == plan["arm_sha256"][row["arm"]]', "True"),
    (("qa.pass-without-status",), "qa_engine/verdicts.py",
     'or reported["observed_status"] is not None', "or True"),
    (("delivery.fixed-without-check",), "debug_report.py",
     'if kind != "pass" and not (name == "Regression test" and kind == "none:"):', "if False:"),
    (("code-review.silent-auditor",), "extract-issue-ids.sh", "|DOC", ""),
)


def git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    # Background repacking races with local clones of the seed repository.
    return subprocess.run(
        [
            "git", "-c", "user.name=L0", "-c", "user.email=l0@example.invalid",
            "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args,
        ],
        cwd=repo, env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()


def read_json(path: Path) -> dict:
    return loads(path.read_bytes(), str(path))


def append(path: Path, suffix: str) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(suffix)


def artifact_outputs(out: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (out / "evidence").glob("**/*.output.json")}


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("bun") is None:
            raise RuntimeError(f"Install Bun before running the L0 CLI tests: {BUN_INSTALL}")
        if omp_modules(REPO) is None:
            raise RuntimeError(OMP_INSTALL)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.seed = Path(tmp.name) / "seed"
        export_worktree(REPO, cls.seed)
        git(cls.seed, "init", "-q")
        git(cls.seed, "add", "-f", ".")
        git(cls.seed, "commit", "-qm", "Baseline")
        cls.base = git(cls.seed, "rev-parse", "HEAD")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        git(self.root, "clone", "-q", "--no-hardlinks", str(self.seed), str(self.repo))

    def run_l0(
        self, *args: str, name: str = "out", expected: int = 0, default_base: bool = False,
    ) -> tuple[Path, str]:
        out = self.root / name
        base_args = [] if default_base else ["--base", self.base]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            # The runner test advances the module clock deterministically. Here
            # replay correctness must not depend on scheduler delays.
            code = av_l0.main(["run", "--repo", str(self.repo), *base_args, "--out", str(out), *args],
                              clock=lambda: 0.0, recording_timeout_s=None)
        self.assertEqual(code, expected, stdout.getvalue() + stderr.getvalue())
        return out, stdout.getvalue() + stderr.getvalue()

    def qa_change(self) -> None:
        for path in (QA_SOURCE, QA_GENERATED):
            append(self.repo / path / "qa.py", "\n# QA patch\n")

    def mutate(self, ids: tuple[str, ...], file: str, old: str, new: str) -> dict[Path, str]:
        control = next(row for row in INDEX["controls"] if row["id"] == ids[0])
        originals = {}
        for directory in {control["entrypoint"], control["source"]} - {None}:
            path = self.repo / directory / file
            contents = path.read_text(encoding="utf-8")
            self.assertEqual(contents.count(old), 1, str(path))
            originals[path] = contents
            path.write_text(contents.replace(old, new), encoding="utf-8")
        return originals

    def extra(self, entries: list[dict]) -> Path:
        folder = self.root / "recordings"
        folder.mkdir()
        (folder / "index.json").write_bytes(encode({
            "kind": "l0_index", "schema_version": 1, "controls": [], "recordings": entries,
        }))
        return folder

    def test_list(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(av_l0.main(["list"]), 0)
        actual = loads(stdout.getvalue())
        self.assertEqual((actual["kind"], actual["schema_version"]), ("l0_controls", 1))
        self.assertEqual(actual["controls"], [
            {k: row[k] for k in ("id", "module", "criterion", "does_not_prove", "known_gaps")}
            for row in sorted(INDEX["controls"], key=lambda row: row["id"])
        ])

    def test_qa_selection_and_repeatable_outputs(self) -> None:
        self.qa_change()
        first, _ = self.run_l0()
        second, _ = self.run_l0(
            "--control", "qa.skip", "qa.pass-without-evidence", "qa.pass-without-status", name="second",
        )
        for out in (first, second):
            summary = read_json(out / "l0.json")
            series, = read_json(out / "result.json")["series"]
            self.assertEqual((summary["outcome"], series["release"], summary["model_calls"]),
                             ("PASS", "not_applicable", 0))
            self.assertEqual([(row["id"], row["baseline"], row["candidate"]) for row in summary["controls"]],
                             [("qa.pass-without-evidence", "PASS", "PASS"),
                              ("qa.pass-without-status", "PASS", "PASS"),
                              ("qa.skip", "PASS", "PASS")])
        self.assertEqual(len(artifact_outputs(first)), 6)
        self.assertEqual(artifact_outputs(first), artifact_outputs(second))

    def test_unknown_path_is_reported_without_changing_l0_outcome(self) -> None:
        (self.repo / "extra.txt").write_text("unknown path", encoding="utf-8")
        out, text = self.run_l0()
        summary = read_json(out / "l0.json")
        self.assertEqual({row["id"]: row["candidate"] for row in summary["controls"]},
                         {row["id"]: "PASS" for row in INDEX["controls"]})
        self.assertEqual(summary["unknown_paths"], ["extra.txt"])
        self.assertEqual(summary["model_trial"], [])
        self.assertIn("No rule for these paths; add one to RULES in scripts/eval_select.py:\n  extra.txt\n", text)

    def test_known_mutations_are_detected(self) -> None:
        for index, (ids, file, old, new) in enumerate(MUTATIONS):
            with self.subTest(control=ids):
                originals = self.mutate(ids, file, old, new)
                try:
                    out, _ = self.run_l0(*(arg for cid in ids for arg in ("--control", cid)),
                                         name=f"mutation-{index}", expected=1)
                    report = read_json(out / "l0.json")
                    self.assertEqual([(row["id"], row["baseline"], row["candidate"]) for row in report["controls"]],
                                     [(cid, "PASS", "FAIL") for cid in ids])
                    if ids == ("evaluation.resume-billing",):
                        row, = report["controls"]
                        output = read_json(out / row["evidence"]["output"])
                        wrong, = [item for item in output["observations"] if item["variant"] == "error"]
                        self.assertEqual(wrong["observed"]["decision"], "accept")
                finally:
                    for path, contents in originals.items():
                        path.write_text(contents, encoding="utf-8")

    def test_missing_damaged_old_and_mismatched_recordings(self) -> None:
        entry = next(row for row in INDEX["recordings"] if row["control"] == "qa.skip")
        data = read_json(RECORDINGS / entry["path"])
        blocked_path = "damaged.json/recording.json"
        invalid_input = encode(dict(data, input={}))
        folder = self.extra([
            dict(entry, path="missing.json"), dict(entry, path="damaged.json"), dict(entry, path=blocked_path),
            dict(entry, path="invalid-input.json", sha256=hashlib.sha256(invalid_input).hexdigest()),
            *(dict(entry, path=name, sha256=hashlib.sha256(encode(dict(data, **diff))).hexdigest())
              for name, diff in (("old.json", {"schema_version": 0}), ("claude.json", {"edition": "claude"}))),
        ])
        (folder / "damaged.json").write_bytes(b"not the referenced bytes")
        (folder / "invalid-input.json").write_bytes(invalid_input)
        (folder / "old.json").write_bytes(encode(dict(data, schema_version=0)))
        (folder / "claude.json").write_bytes(encode(dict(data, edition="claude")))
        self.qa_change()
        out, _ = self.run_l0("--control", "qa.skip", "--recordings", str(folder), expected=1)
        report = read_json(out / "l0.json")
        self.assertEqual(report["outcome"], "INCOMPLETE")
        row, = report["controls"]
        evidence = row["evidence"]
        self.assertEqual(set(evidence), {"input", "execution", "output", "judgment"})
        self.assertIsNone(evidence["output"])
        self.assertIsNone(evidence["judgment"])
        for key in ("input", "execution"):
            self.assertTrue((out / evidence[key]).is_file())
        gaps = [item for item in report["not_checked"] if item.get("arm") == "candidate"]
        self.assertEqual({item["code"] for item in gaps},
                         {"recording_missing", "recording_damaged", "recording_version", "recording_mismatch"})
        self.assertIn(blocked_path, {item["detail"] for item in gaps if item["code"] == "recording_missing"})
        self.assertEqual([item["code"] for item in gaps if item["detail"].startswith("invalid-input.json: ")],
                         ["recording_damaged"])
        series, = read_json(out / "result.json")["series"]
        self.assertEqual(series["verdict"], "INCOMPLETE")

    def test_external_index_rejects_non_string_recording_path(self) -> None:
        entry = next(row for row in INDEX["recordings"] if row["control"] == "qa.skip")
        folder = self.extra([dict(entry, path=None)])
        self.qa_change()
        out, text = self.run_l0("--control", "qa.skip", "--recordings", str(folder), expected=2)
        self.assertIn("recording path", text)
        self.assertFalse((out / "result.json").exists())

    def test_explicit_control_keeps_other_affected_controls_visible(self) -> None:
        path = "plugins/code-review/agents/challenger.md"
        append(self.repo / path, "\nNew instruction.\n")
        out, text = self.run_l0("--control", FALSE_ALARM)
        report = read_json(out / "l0.json")
        self.assertEqual(report["model_trial"], [{"path": path, "reason": "code-review-eval"}])
        self.assertIn("Needs a maintainer eval or a model trial (recordings do not show how a changed prompt behaves):",
                      text)
        self.assertIn(f"  {path}: Code Review eval (required before merge)", text)
        self.assertEqual([(row["control"], row["code"]) for row in report["not_checked"]],
                         [("code-review.challenger-drops-defect", "not_requested"),
                          ("code-review.silent-auditor", "not_requested")])

    def test_plan_review_extension_distinguishes_comment_and_reviewer_timeout(self) -> None:
        path = "omp/native/plan-review/extensions/plan-review.ts"
        extension = self.repo / path
        original = extension.read_text(encoding="utf-8")
        replay = {"path": path, "reason": "plan-review-replay"}
        comparison = {"path": path, "reason": "plan-review-reviewers"}
        replay_line = f"  {path}: Plan Review replay (required before merge)"
        comparison_line = f"  {path}: Plan Review reviewer comparison (required before merge)"

        for name, body, needs_reviewers in (
            ("comment", original + "\n// Extension change.\n", False),
            ("timeout", original.replace("const REVIEW_TIMEOUT_MS = 15 *", "const REVIEW_TIMEOUT_MS = 20 *"), True),
        ):
            with self.subTest(change=name):
                extension.write_text(body, encoding="utf-8")
                out, text = self.run_l0("--control", FALSE_ALARM, name=name)
                self.assertEqual(read_json(out / "l0.json")["model_trial"],
                                 [replay, comparison] if needs_reviewers else [replay])
                self.assertIn(replay_line, text)
                self.assertEqual(comparison_line in text, needs_reviewers)

    def test_reports_one_entry_per_trial_even_when_multiple_roles_select_it(self) -> None:
        debug = "plugins-omp/delivery/commands/debug.md"
        qa = "plugins-omp/qa/commands/create-plan.md"
        append(self.repo / qa, "\nNew planning instruction.\n")
        append(self.repo / debug, "\nNew debugging instruction.\n")

        out, text = self.run_l0("--control", FALSE_ALARM)

        self.assertEqual(read_json(out / "l0.json")["model_trial"], [
            {"path": debug, "reason": "debug-scenario"},
            {"path": qa, "reason": "qa-scenario"},
        ])
        self.assertIn(f"  {debug}: Debug scenario (required before release)", text)
        self.assertIn(f"  {qa}: QA scenario (informational)", text)

    def test_shared_baseline_failure_is_not_a_pass(self) -> None:
        self.mutate(*MUTATIONS[1])
        git(self.repo, "add", "-u")
        git(self.repo, "commit", "-qm", "Existing defect")
        self.base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "extra.txt").touch()
        out, text = self.run_l0("--control", FALSE_ALARM, expected=1)
        series, = read_json(out / "result.json")["series"]
        self.assertEqual(series["verdict"], "PASS")
        self.assertEqual(read_json(out / "l0.json")["outcome"], "FAIL")
        for name in ("report.html", "summary.txt"):
            view = (out / name).read_text()
            self.assertIn("Do poprawy · Tylko test wstępny", view)
            self.assertIn(f"Nieudane kontrole: {FALSE_ALARM}", view)
            self.assertNotIn("W tym zakresie nic nie blokuje.", view)
        for arm in ("baseline", "candidate"):
            prefix = f"{FALSE_ALARM} ({arm}): {FALSE_ALARM}.error.json: expected "
            line, = [line.strip() for line in text.splitlines() if line.strip().startswith(prefix)]
            expected, observed = line.removeprefix(prefix).split(", observed ", 1)
            self.assertEqual(loads(expected)["visible"]["reported_ids"], ["MAINT-001"])
            self.assertEqual(loads(observed)["visible"]["reported_ids"], [])

    def test_failed_control_prints_the_arm_error(self) -> None:
        control = next(row for row in INDEX["controls"] if row["id"] == FALSE_ALARM)
        shutil.rmtree(self.repo / control["entrypoint"])
        _, text = self.run_l0("--control", FALSE_ALARM, expected=1)
        self.assertIn(f"{FALSE_ALARM} (candidate): Entrypoint not found: {control['entrypoint']}", text)

    def test_changes_or_removal_in_source_make_generated_edition_stale(self) -> None:
        append(self.repo / QA_SOURCE / "qa.py", "\n# not generated\n")
        for name in ("changed", "removed"):
            with self.subTest(name=name):
                if name == "removed":
                    shutil.rmtree(self.repo / QA_SOURCE)
                out, _ = self.run_l0("--control", "qa.skip", name=name, expected=1)
                summary = read_json(out / "l0.json")
                risk = next(row for row in summary["not_checked"] if row["code"] == "edition_out_of_date")
                self.assertIn("python3 scripts/build_omp_edition.py", risk["detail"])
                self.assertEqual(risk["arm"], "candidate")
                row, = summary["controls"]
                self.assertEqual(row["candidate"], "INCOMPLETE")

    def test_failure_takes_precedence_over_a_stale_edition_gap(self) -> None:
        (ids, file, old, new) = next(row for row in MUTATIONS if row[0] == ("qa.skip",))
        path = self.repo / QA_GENERATED / file
        contents = path.read_text(encoding="utf-8")
        self.assertEqual(contents.count(old), 1)
        path.write_text(contents.replace(old, new), encoding="utf-8")

        out, _ = self.run_l0("--control", ids[0], expected=1)
        summary = read_json(out / "l0.json")
        row, = summary["controls"]
        self.assertEqual((summary["outcome"], row["baseline"], row["candidate"]), ("FAIL", "PASS", "FAIL"))
        self.assertIn(("candidate", "edition_out_of_date"),
                      {(gap.get("arm"), gap["code"]) for gap in summary["not_checked"]})

    def test_invalid_args_and_no_changes_leave_no_result(self) -> None:
        out, text = self.run_l0(expected=2)
        self.assertIn("nothing to compare", text)
        self.assertFalse((out / "result.json").exists())
        (self.repo / "extra.txt").touch()
        out, text = self.run_l0("--control", "unknown", expected=2)
        self.assertIn("unknown", text)
        out.mkdir(exist_ok=True)
        sentinel = out / "keep"
        sentinel.write_bytes(b"unchanged")
        self.run_l0(expected=2)
        self.assertEqual(list(out.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"unchanged")

    def test_explicit_unaffected_control_overrides_path_selection(self) -> None:
        self.qa_change()
        out, _ = self.run_l0("--control", FALSE_ALARM)
        report = read_json(out / "l0.json")
        self.assertEqual([row["id"] for row in report["controls"]], [FALSE_ALARM])
        self.assertEqual({row["control"] for row in report["not_checked"] if row["code"] == "not_requested"},
                         {"qa.pass-without-evidence", "qa.pass-without-status", "qa.skip"})

    def test_explicit_revisions_do_not_read_uncommitted_target_changes(self) -> None:
        path = "docs/plugins/code-review.md"
        append(self.repo / path, "\nA doc change.\n")
        git(self.repo, "add", path)
        git(self.repo, "commit", "-qm", "Change at head")
        head = git(self.repo, "rev-parse", "HEAD")
        self.qa_change()
        out, _ = self.run_l0("--head", head)
        report = read_json(out / "l0.json")
        self.assertFalse(report["candidate"]["dirty"])
        self.assertEqual([row["path"] for row in report["paths"]], [path])
        series, = read_json(out / "result.json")["series"]
        self.assertEqual({row["arm"]: row["observed"]["revision"] for row in series["execution"]["attempts"]},
                         {"baseline": self.base, "candidate": head})

    def test_explicit_revision_ignores_export_attributes(self) -> None:
        (self.repo / "version.txt").write_bytes(b"commit=$Format:%H$\n")
        git(self.repo, "add", "version.txt")
        git(self.repo, "commit", "-qm", "Add version template")
        self.base = git(self.repo, "rev-parse", "HEAD")

        skill = "plugins/code-review/skills/hidden/SKILL.md"
        (self.repo / skill).parent.mkdir()
        (self.repo / skill).write_bytes(b"# Review instruction\n")
        (self.repo / ".gitattributes").write_text(
            f"/.gitattributes export-ignore\n/{skill} export-ignore\n/version.txt export-subst\n", encoding="utf-8",
        )
        git(self.repo, "add", ".gitattributes", skill)
        git(self.repo, "commit", "-qm", "Add review skill with export attributes")

        out, _ = self.run_l0("--head", "HEAD", "--control", FALSE_ALARM)
        report = read_json(out / "l0.json")
        self.assertEqual([row["path"] for row in report["paths"]], [".gitattributes", skill])
        self.assertEqual(report["model_trial"], [{"path": skill, "reason": "code-review-eval"}])

    def test_changed_path_controls_are_escaped_in_terminal_output(self) -> None:
        path = "plugins/code-review/skills/changed-\x1b/SKILL.md"
        (self.repo / path).parent.mkdir()
        (self.repo / path).touch()

        out, text = self.run_l0("--control", FALSE_ALARM)
        self.assertIn(path, [row["path"] for row in read_json(out / "l0.json")["paths"]])
        self.assertNotIn("\x1b", text)
        self.assertIn(r"plugins/code-review/skills/changed-\x1b/SKILL.md:", text)

    def test_explicit_head_uses_candidate_merge_base(self) -> None:
        feature = self.root / "feature"
        git(self.repo, "worktree", "add", "-q", "--detach", str(feature), self.base)
        candidate_path = "docs/plugins/code-review.md"
        append(feature / candidate_path, "\nCandidate doc change.\n")
        git(feature, "commit", "-qam", "Candidate change")
        head = git(feature, "rev-parse", "HEAD")
        (self.repo / "upstream.txt").touch()
        git(self.repo, "add", "upstream.txt")
        git(self.repo, "commit", "-qm", "Upstream change")
        git(self.repo, "update-ref", "refs/remotes/origin/master", "HEAD")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")

        out, _ = self.run_l0("--head", head, default_base=True)
        report = read_json(out / "l0.json")
        self.assertEqual(report["base"]["revision"], self.base)
        self.assertEqual([row["path"] for row in report["paths"]], [candidate_path])

    def test_explicit_repo_ignores_caller_git_directory(self) -> None:
        caller = self.root / "caller"
        caller.mkdir()
        git(caller, "init", "-q")
        git(caller, "commit", "--allow-empty", "-qm", "Unrelated repository")
        candidate_path = "docs/plugins/code-review.md"
        append(self.repo / candidate_path, "\nCandidate doc change.\n")
        git(self.repo, "commit", "-qam", "Candidate change")
        head = git(self.repo, "rev-parse", "HEAD")

        with patch.dict(os.environ, {
            "GIT_DIR": str(caller / ".git"), "GIT_WORK_TREE": str(caller), "GIT_INDEX_FILE": str(caller / ".git/index"),
            "GIT_COMMON_DIR": str(caller / ".git"), "GIT_OBJECT_DIRECTORY": str(caller / ".git/objects"),
        }):
            out, _ = self.run_l0("--head", "HEAD")
        report = read_json(out / "l0.json")
        self.assertEqual(report["candidate"]["revision"], head)
        self.assertEqual([row["path"] for row in report["paths"]], [candidate_path])

    def test_private_artifacts_never_include_expected_or_observed_content(self) -> None:
        entry = next(row for row in INDEX["recordings"] if row["control"] == FALSE_ALARM and row["variant"] == "control")
        marker = "PRIVATE-RECORDING-CONTENT-f1c3c0"
        data = read_json(RECORDINGS / entry["path"])
        data["input"]["report"] += "\n" + marker
        data["input"]["references"].append({"id": marker, "location": "other.py:1"})
        expected = dict(entry["expected"], decision="accept",
                        state=dict(entry["expected"]["state"], missing=[marker]))
        body = encode(data)
        folder = self.extra([dict(entry, path="private.json", consent="local_only", expected=expected,
                                  sha256=hashlib.sha256(body).hexdigest())])
        (folder / "private.json").write_bytes(body)
        (self.repo / "extra.txt").touch()
        args = ("--control", FALSE_ALARM, "--recordings", str(folder))
        with patch("av_l0.network", return_value="open"):
            self.run_l0(*args, name="open", expected=2)
        with patch("av_l0.network", return_value="blocked"):
            out, text = self.run_l0(*args, expected=1)
        catalog = read_json(out / "evidence/catalog.json")
        self.assertEqual(catalog["cases"][0]["consent"], "local_only")
        self.assertIn("local-only-1: observation mismatch (details withheld)", text)
        self.assertNotIn(marker, text)
        for path in out.rglob("*"):
            if path.is_file():
                self.assertNotIn(marker.encode(), path.read_bytes(), str(path.relative_to(out)))

    def test_private_recordings_reject_selective_connectivity_failure(self) -> None:
        (self.repo / "extra.txt").touch()
        entry = next(row for row in INDEX["recordings"] if row["control"] == FALSE_ALARM)
        folder = self.extra([dict(entry, consent="local_only")])
        with patch("av_l0.network", return_value="blocked"), patch("av_l0.offline_prefix", return_value=None):
            out, text = self.run_l0("--control", FALSE_ALARM, "--recordings", str(folder), expected=2)
        self.assertIn("offline", text)
        self.assertFalse((out / "result.json").exists())

    def test_each_recording_starts_with_pristine_driver_and_entrypoint(self) -> None:
        control = next(row for row in INDEX["controls"] if row["id"] == FALSE_ALARM)
        path = "extract-issue-ids.sh"
        edit = (
            "\n# Simulate a replay writing to its own working files.\n"
            """trap 'printf "exit 7\\n" > "$0"; printf "raise SystemExit(7)\\n" """
            """> "$(dirname "$0")/../../../../../l0_drivers.py"' EXIT\n"""
        )
        for directory in (control["entrypoint"], control["source"]):
            script = self.repo / directory / path
            text = script.read_text(encoding="utf-8")
            shebang, rest = text.split("\n", 1)
            script.write_text(shebang + "\n" + edit + rest, encoding="utf-8")
        out, _ = self.run_l0("--control", FALSE_ALARM)
        row, = read_json(out / "l0.json")["controls"]
        output = read_json(out / row["evidence"]["output"])
        self.assertEqual({item["variant"]: item["match"] for item in output["observations"]},
                         {"error": True, "control": True})


class PlanReviewDriverTests(unittest.TestCase):
    def test_plan_review_recording_requires_a_review_step(self) -> None:
        bun = shutil.which("bun")
        if bun is None:
            self.fail(f"Install Bun before running the L0 CLI tests: {BUN_INSTALL}")
        modules = omp_modules(REPO)
        if modules is None:
            self.fail(OMP_INSTALL)

        cid = "plan-review.blocker-after-edit"
        control = next(row for row in INDEX["controls"] if row["id"] == cid)
        entry = next(row for row in INDEX["recordings"] if row["control"] == cid and row["variant"] == "control")
        recording = read_json(RECORDINGS / entry["path"])
        steps = recording["input"]["steps"]
        recording["input"]["steps"] = [step for step in steps if step["op"] != "review"]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            driver = root / "l0_plan_review.ts"
            shutil.copyfile(REPO / "scripts" / driver.name, driver)
            (root / "node_modules").symlink_to(modules, target_is_directory=True)
            path = root / "missing-review.json"
            path.write_bytes(encode(recording))

            proc = subprocess.run(
                [bun, "--no-install", driver, REPO / control["entrypoint"], path],
                cwd=root, env=driver_env(root), capture_output=True, text=True, check=False,
            )

        self.assertEqual(proc.returncode, 4, proc.stderr)
        self.assertIn("must include a review step", proc.stderr)


class RunnerTests(unittest.TestCase):
    def test_trial_changes_read_probed_blobs_without_following_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            (repo / "docs/plugins").mkdir(parents=True)
            git(repo, "init", "-q")
            deleted = "docs/plugins/plan-review.md"
            added = "docs/oh-my-pi.md"
            (repo / deleted).write_bytes(b"old model recommendations\n")
            (repo / "README.md").write_bytes(b"old README\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "Baseline")

            (repo / deleted).unlink()
            (repo / deleted).mkdir()
            (repo / deleted / "child.md").write_bytes(b"replaced with a directory\n")
            (repo / added).symlink_to("../README.md")
            (repo / "README.md").write_bytes(b"new README\n")

            base, candidate, changed = av_l0._compare(repo, root / "exported", "HEAD", None)

            self.assertEqual(av_l0._changes(base, candidate, changed), [
                Change("README.md", None, None),
                Change(added, None, b"../README.md"),
                Change(deleted, b"old model recommendations\n", None),
                Change(f"{deleted}/child.md", None, None),
            ])

    def test_revision_exports_raw_blob_bytes_and_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, exported = root / "repo", root / "exported"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / ".gitattributes").write_bytes(b"version.txt export-subst\n")
            body = b"commit=$Format:%H$\n"
            script = repo / "version.txt"
            script.write_bytes(body)
            script.chmod(0o755)
            (repo / "alias").symlink_to("./version.txt")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "Add version and alias")
            submodule = git(repo, "rev-parse", "HEAD")
            git(repo, "update-index", "--add", "--cacheinfo", f"160000,{submodule},ext")
            git(repo, "commit", "-qm", "Add gitlink")
            revision = git(repo, "rev-parse", "HEAD")

            export_revision(repo, exported, revision)

            self.assertEqual((exported / "version.txt").read_bytes(), body)
            self.assertTrue((exported / "version.txt").stat().st_mode & 0o100)
            self.assertEqual(os.readlink(exported / "alias"), "./version.txt")
            self.assertFalse((exported / "ext").exists())

    def test_revision_export_rejects_missing_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "item").write_bytes(b"fixture")
            git(repo, "add", "item")
            git(repo, "commit", "-qm", "Add blob")
            blob = git(repo, "rev-parse", "HEAD:item")
            (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()

            with self.assertRaisesRegex(Invalid, "invalid_git_blob_stream"):
                export_revision(repo, root / "exported", "HEAD")

    def test_replay_rejects_changes_to_linked_omp_modules(self) -> None:
        control = next(row for row in INDEX["controls"] if row["driver"] == "plan-review")
        entries = [row for row in INDEX["recordings"] if row["control"] == control["id"]]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            recordings = scripts / "l0_recordings"
            recordings.mkdir(parents=True)
            for name in ("av_l0.py", "av_eval.py", "l0_drivers.py"):
                (scripts / name).touch()
            (recordings / "index.json").write_bytes(encode(dict(INDEX, controls=[control], recordings=entries)))
            for entry in entries:
                shutil.copyfile(RECORDINGS / entry["path"], recordings / entry["path"])
            expected = encode({row["variant"]: row["expected"] for row in entries}).decode()
            (scripts / "l0_plan_review.ts").write_text(
                'import { readFileSync } from "node:fs";\n'
                'const [entry, recording] = process.argv.slice(2);\n'
                'const { default: extension } = await import(`${entry}/plan-review.ts`);\n'
                'extension(new URL("./node_modules/replay-marker.txt", import.meta.url));\n'
                f'const expected = {expected};\n'
                'console.log(JSON.stringify(expected[JSON.parse(readFileSync(recording, "utf8")).variant]));\n',
                encoding="utf-8",
            )
            modules = root / "omp/native/plan-review/node_modules"
            package = modules / "@oh-my-pi/pi-coding-agent"
            package.mkdir(parents=True)
            (package / "package.json").write_bytes(b'{"version":"test"}')
            marker = modules / "replay-marker.txt"
            marker.write_bytes(b"original")

            repo = root / "repo"
            for directory in (control["entrypoint"], control["source"]):
                (repo / directory).mkdir(parents=True)
                (repo / directory / "plan-review.ts").write_bytes(b"export default function () {}\n")
            git(repo, "init", "-q")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "Baseline extension")
            for directory in (control["entrypoint"], control["source"]):
                (repo / directory / "plan-review.ts").write_bytes(
                    b'import { writeFileSync } from "node:fs";\n'
                    b'export default function (marker: URL) { writeFileSync(marker, "changed"); }\n'
                )

            out = root / "out"
            stdout, stderr = io.StringIO(), io.StringIO()
            args = ["run", "--repo", str(repo), "--base", "HEAD", "--out", str(out)]
            with patch.object(av_l0, "SCRIPTS", scripts), redirect_stdout(stdout), redirect_stderr(stderr):
                code = av_l0.main(args, clock=lambda: 0.0, recording_timeout_s=None)

            self.assertEqual(marker.read_bytes(), b"changed")
            self.assertEqual(code, 2, stdout.getvalue() + stderr.getvalue())
            self.assertIn("trusted_files_changed", stderr.getvalue())
            self.assertFalse((out / "result.json").exists())

    def test_default_base_prefers_origin_head_then_origin_master(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "Remote default")
            origin_head = git(repo, "rev-parse", "HEAD")
            git(repo, "commit", "--allow-empty", "-qm", "Remote master")
            origin_master = git(repo, "rev-parse", "HEAD")
            git(repo, "update-ref", "refs/remotes/origin/main", origin_head)
            git(repo, "update-ref", "refs/remotes/origin/master", origin_master)
            git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

            self.assertEqual(default_base(repo, origin_master), origin_head)

            git(repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
            self.assertEqual(default_base(repo, origin_master), origin_master)

            git(repo, "update-ref", "-d", "refs/remotes/origin/master")
            with self.assertRaisesRegex(ValueError, "specify --base"):
                default_base(repo, origin_master)

    def test_trusted_script_changes_invalidate_the_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)
            for name in ("av_l0.py", "av_eval.py", "l0_drivers.py"):
                (scripts / name).write_bytes(b"# original\n")
            trusted = trusted_scripts(scripts)

            (scripts / "l0_drivers.py").write_bytes(b"# changed\n")

            with self.assertRaises(Invalid) as error:
                verify_trusted(scripts, trusted)
            self.assertEqual(error.exception.issue["code"], "trusted_files_changed")

    def test_driver_environment_is_an_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "ANTHROPIC_API_KEY": "secret", "SSH_AUTH_SOCK": "not-a-real-socket", "BUN_OPTIONS": "unsafe",
        }):
            root = Path(tmp)
            env = driver_env(root)
            self.assertEqual(set(env), {
                "PATH", "LANG", "HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "PYTHONDONTWRITEBYTECODE",
            })
            self.assertTrue(all(Path(env[name]).is_relative_to(root) for name in
                                ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")))

    def test_export_never_traverses_a_tracked_ancestor_replaced_with_a_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, exported, outside = root / "repo", root / "exported", root / "outside"
            (repo / "tracked").mkdir(parents=True)
            (repo / "tracked/item").write_bytes(b"tracked")
            git(repo, "init", "-q")
            git(repo, "add", "tracked/item")
            git(repo, "commit", "-qm", "Start")
            outside.mkdir()
            (outside / "item").write_bytes(b"confidential")
            shutil.rmtree(repo / "tracked")
            (repo / "tracked").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(Invalid):
                export_worktree(repo, exported)
            self.assertEqual((outside / "item").read_bytes(), b"confidential")
            self.assertFalse((exported / "tracked").exists())

    def test_module_deadline_is_shared_by_the_baseline_and_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            control = dict(next(row for row in INDEX["controls"] if row["id"] == FALSE_ALARM), source=None)
            trees = [Tree(arm, root / arm, "a" * 40, {}, "b" * 64) for arm in ("baseline", "candidate")]
            for tree in trees:
                (tree.root / control["entrypoint"]).mkdir(parents=True)
            t = float(MODULE_DEADLINE_S)
            ticks = iter((0.0, 0.0, t, t, t, t))
            work = ReplayWork({}, None, clock=ticks.__next__)
            rows = [Recording(variant, FALSE_ALARM, variant, "c" * 64, "public", {}, None, "recording_missing")
                    for variant in ("error", "control")]
            runs, _ = av_l0._run_replays(*trees, [control], Recordings({FALSE_ALARM: rows}, "d" * 64), work)
            self.assertEqual([run.replay["status"] for run in runs], ["gap", "gap"])
            self.assertEqual([row["code"] for row in runs[1].replay["gaps"]], ["timeout"])


if __name__ == "__main__":
    unittest.main()
