"""Run the overview JSON conformance suite against the validator CLI."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPT = PLUGIN / "skills/overview-format/scripts/overview_json.py"
sys.path.insert(0, str(SCRIPT.parent))

import overview
from overview_json import text_line_count

SUITE = PLUGIN / "tests/fixtures/overview-v1"
DIAGNOSTIC = re.compile(r'^(problem|warning): ([a-z]+(?:-[a-z]+)*) ("(?:[^"\\]|\\.)*"): .+$')


class OverviewV1ConstantsTests(unittest.TestCase):
    def test_v1_scope_constants_are_frozen(self) -> None:
        self.assertEqual(
            overview.ARTIFACT_DIRS,
            ("docs/plans/", "docs/reviews/", "docs/testing/", "docs/superpowers/"),
        )
        self.assertEqual(overview.MAX_FILE_BYTES, 5 * 1024 * 1024)
        self.assertEqual((overview.SHORT_MAX_FILES, overview.SHORT_MAX_LINES), (3, 50))

    def test_v1_nul_detection_checks_only_the_first_8192_bytes(self) -> None:
        prefix = b"x" * 8191
        self.assertIsNone(text_line_count(prefix + b"\0\n"))
        self.assertEqual(text_line_count(prefix + b"x\0\n"), 1)


def fixture_env(parent: Path, author: dict[str, str]) -> dict[str, str]:
    home, xdg = parent / "home", parent / "xdg"
    home.mkdir(exist_ok=True)
    xdg.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        HOME=str(home), XDG_CONFIG_HOME=str(xdg), GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1",
        GIT_AUTHOR_NAME=author["name"], GIT_COMMITTER_NAME=author["name"],
        GIT_AUTHOR_EMAIL=author["email"], GIT_COMMITTER_EMAIL=author["email"],
    )
    return env


def git(repo: Path, env: dict[str, str], *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, timeout=20,
    )
    return result.stdout.decode("utf-8").rstrip("\n")


def apply_worktree(repo: Path, edits: dict) -> None:
    for path in edits["delete"]:
        (repo / path).unlink()
    for path, contents in edits["write"].items():
        destination = repo / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(contents.encode("utf-8"))


def dated_env(env: dict[str, str], date: str) -> dict[str, str]:
    return dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)


def commit_worktree(repo: Path, env: dict[str, str], commit: dict) -> str:
    git(repo, env, "add", "--all")
    git(repo, dated_env(env, commit["date"]), "commit", "-q", "-m", commit["message"])
    return git(repo, env, "rev-parse", "HEAD")


def build_fixture(target: Path, spec: dict) -> list[str]:
    """Rebuild the fixture with no inherited Git settings or user attributes."""
    target = target.resolve()
    target.mkdir()
    env = fixture_env(target.parent, spec["author"])
    git(target, env, "init", "-q", "-b", spec["branch"], f"--object-format={spec['objectFormat']}", str(target))
    git(target, env, "remote", "add", "origin", spec["origin"])
    if Path(git(target, env, "rev-parse", "--show-toplevel")).resolve() != target:
        raise AssertionError("Git fixture root is not the build directory")

    shas = []
    for commit in spec["commits"]:
        apply_worktree(target, commit)
        shas.append(commit_worktree(target, env, commit))
    return shas


def apply_patch(document: dict, operations: list[dict]) -> dict:
    for operation in operations:
        op, pointer = operation["op"], operation["path"]
        if op not in ("add", "remove", "replace") or not pointer.startswith("/"):
            raise AssertionError(f"Unsupported conformance patch: {operation}")

        parts = [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]
        parent = document
        for part in parts[:-1]:
            parent = parent[int(part) if isinstance(parent, list) else part]
        field = parts[-1]

        if isinstance(parent, list) and op == "add":
            index = len(parent) if field == "-" else int(field)
            if not 0 <= index <= len(parent):
                raise AssertionError(f"Patch index out of bounds: {pointer}")
            parent.insert(index, operation["value"])
        else:
            key = int(field) if isinstance(parent, list) else field
            if op == "remove":
                del parent[key]
            else:
                if op == "replace" and isinstance(parent, dict) and key not in parent:
                    raise AssertionError(f"Cannot replace a missing field: {pointer}")
                parent[key] = operation["value"]

    return document


def document_bytes(case: dict) -> bytes:
    if "nestedArrays" in case:
        depth = case["nestedArrays"]
        data = b"[" * depth + b"]" * depth
    else:
        data = (SUITE / case["document"]).read_bytes()
        if "patch" in case:
            patched = apply_patch(json.loads(data), case["patch"])
            data = json.dumps(patched, ensure_ascii=False, indent=2).encode("utf-8")

    if "padTo" in case:
        if len(data) >= case["padTo"]:
            raise AssertionError("padTo must increase the document size")
        data = data.ljust(case["padTo"], b" ")
    return data


class OverviewJSONTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name)
        cls.spec = json.loads((SUITE / "repo.json").read_bytes())
        cls.template = cls.workspace / "template"
        cls.shas = build_fixture(cls.template, cls.spec)
        cls.env = fixture_env(cls.workspace, cls.spec["author"])

    def validate(self, repo: Path, document: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, SCRIPT, "validate", "--repo", repo, document],
            cwd=repo, env=self.env, capture_output=True, encoding="utf-8", timeout=20,
        )

    def test_fixture_commits_are_reproducible(self) -> None:
        self.assertEqual(self.shas, [commit["sha"] for commit in self.spec["commits"]])

    def test_conformance_cases(self) -> None:
        cases = json.loads((SUITE / "cases.json").read_bytes())["cases"]
        for case in cases:
            with self.subTest(case["name"]), tempfile.TemporaryDirectory(dir=self.workspace) as directory:
                parent = Path(directory)
                repo = parent / "repo"
                shutil.copytree(self.template, repo, symlinks=True)
                for key, value in case.get("gitConfig", {}).items():
                    git(repo, self.env, "config", key, value)
                if "worktree" in case:
                    apply_worktree(repo, case["worktree"])
                if "gitCommit" in case:
                    commit = case["gitCommit"]
                    self.assertEqual(commit_worktree(repo, self.env, commit), commit["sha"])
                if "gitTag" in case:
                    tag = case["gitTag"]
                    git(repo, dated_env(self.env, tag["date"]), "tag", "-a", "-m", tag["message"], tag["name"])
                    self.assertEqual(git(repo, self.env, "rev-parse", tag["name"]), tag["sha"])

                document = parent / "input.json"
                document.write_bytes(document_bytes(case))
                result = self.validate(repo, document)
                expected = case["expect"]
                self.assertEqual(result.returncode, 0 if expected["valid"] else 1, (result.stdout, result.stderr))
                for value in expected.get("absentFromOutput", ()):
                    self.assertNotIn(value, result.stdout)
                    self.assertNotIn(value, result.stderr)

                lines = result.stdout.splitlines()
                success = bool(lines) and lines[-1] == "validate: ok"
                self.assertEqual(success, expected["valid"], result.stdout)
                actual = {"problem": set(), "warning": set()}
                for line in (lines[:-1] if success else lines):
                    match = DIAGNOSTIC.fullmatch(line)
                    if match is None:
                        self.fail(f"Unexpected diagnostic: {line!r}")
                    level, code, pointer = match.groups()
                    actual[level].add((code, json.loads(pointer)))
                for level, values in actual.items():
                    self.assertEqual(values, {(item["code"], item["pointer"]) for item in expected[level + "s"]})

    def test_problems_follow_document_order_within_each_stage(self) -> None:
        document = json.loads((SUITE / "documents/full.json").read_bytes())
        document["topics"][0]["ruleIds"][0] = "R9"
        document["risks"][1]["id"] = document["risks"][0]["id"]
        document["mode"] = "short"
        document["sources"]["commits"][0]["sha"] = document["revision"]["base"]
        path = self.workspace / "problem-order.json"
        path.write_text(json.dumps(document), encoding="utf-8")

        result = self.validate(self.template, path)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertEqual(
            [": ".join(line.split(": ", 2)[:2]) for line in result.stdout.splitlines()],
            [
                'problem: unknown-id "/topics/0/ruleIds/0"',
                'problem: duplicate-id "/risks/1/id"',
                'problem: mode-mismatch "/mode"',
                'problem: foreign-sha "/sources/commits/0/sha"',
            ],
        )

    def test_secret_screen_uses_the_cited_commit_not_checkout(self) -> None:
        added, later = "fixture-committed-password", "fixture-later-password"
        with tempfile.TemporaryDirectory(dir=self.workspace) as directory:
            parent = Path(directory)
            repo = parent / "repo"
            shutil.copytree(self.template, repo)
            credentials = repo / "shop/credentials.py"
            # Git treats a bare CR as part of the added line, not as a separator.
            credentials.write_bytes(f'note = "fixture"\rpassword = "{added}"\n'.encode("utf-8"))
            head = commit_worktree(
                repo, self.env, {"date": "2026-01-04T10:00:00+00:00", "message": "Add fixture credentials"},
            )
            credentials.write_text(f'password = "{later}"\n', encoding="utf-8")
            commit_worktree(
                repo, self.env, {"date": "2026-01-05T10:00:00+00:00", "message": "Change fixture credentials"},
            )
            document = json.loads((SUITE / "documents/full.json").read_bytes())
            document["revision"]["head"] = head
            document["rules"][0]["evidence"] = f"The cited value is {added}."
            document["changes"][0]["description"] = f"The later value is {later}."
            path = parent / "input.json"
            path.write_text(json.dumps(document), encoding="utf-8")

            result = self.validate(repo, path)
            self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
            problems = [line for line in result.stdout.splitlines() if line.startswith("problem: ")]
            self.assertEqual(len(problems), 1, result.stdout)
            self.assertTrue(problems[0].startswith('problem: secret "/rules/0/evidence": '), result.stdout)
            self.assertNotIn(added, result.stdout + result.stderr)

    def test_unreadable_document_is_an_error(self) -> None:
        result = self.validate(self.template, self.workspace / "missing.json")
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertTrue(result.stdout.startswith("error: "), result.stdout)

    def test_git_failure_names_subcommand_after_config_options(self) -> None:
        with self.assertRaisesRegex(overview.OverviewError, r"^git diff failed \(exit \d+\)$"):
            overview.git(
                self.template, "-c", "core.quotePath=false", "-c", "diff.noprefix=false",
                "diff", "HEAD", "fixture-missing-revision", "--",
            )


if __name__ == "__main__":
    unittest.main()
