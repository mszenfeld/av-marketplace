"""Exercise the overview helper through its CLI in isolated Git repositories."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

PLUGIN = Path(__file__).resolve().parents[1]
SKILL = PLUGIN / "skills/overview-format"
SCRIPT = SKILL / "scripts/overview.py"
BASE_PR = """## Summary
Lock an account after five failed attempts.

## What must stay true
- **Changed:** Five failed attempts lock the account — guarded by `test_locks`; settings: `LOGIN_MAX_ATTEMPTS`.

## Risk
- **Medium:** The lock can be switched off — keep the default setting.

## Verification
- `tests` → passed; QA passed; no open review findings.

## How to revert
Revert the merge commit.
"""


class OverviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.repo = self.workspace / "repo"
        self.repo.mkdir()
        self.env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Overview Tests",
            "GIT_AUTHOR_EMAIL": "overview@example.invalid",
            "GIT_COMMITTER_NAME": "Overview Tests",
            "GIT_COMMITTER_EMAIL": "overview@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q", "-b", "main")
        self.put("seed.py", "# base\n")
        self.base = self.commit("Base")
        self.git("checkout", "-qb", "feature/x")
        self.html = self.workspace / "overview.html"
        self.pr = self.workspace / "pr.md"

    def git(self, *args: str) -> str:
        return self.run_command("git", *args, check=True).stdout.strip()

    def run_command(self, *args: str | Path, check: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(args), cwd=self.repo, env=self.env, check=check,
            capture_output=True, encoding="utf-8", timeout=10,
        )

    def cli(self, *args: str | Path, code: int = 0) -> str:
        result = self.run_command(sys.executable, SCRIPT, *args)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def put(self, name: str, text: str) -> Path:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, title: str, trailers: str = "") -> str:
        self.git("add", "--all")
        self.git("commit", "-qm", f"{title}\n\n{trailers}" if trailers else title)
        return self.git("rev-parse", "HEAD")

    def example(self) -> str:
        return (SKILL / "example.html").read_text(encoding="utf-8")

    def check(
        self, html: str | None = None, pr: str = BASE_PR, *,
        mode: str = "full", code: int = 0, final: bool = False,
    ) -> str:
        self.html.write_text(self.example() if html is None else html, encoding="utf-8")
        self.pr.write_text(pr, encoding="utf-8")
        args = ["--final"] if final else []
        return self.cli("check", "--base", self.base, "--mode", mode, *args, self.html, self.pr, code=code)

    def test_explicit_range_and_small_change_is_short(self) -> None:
        self.put("seed.py", "# base\nx = 1\ny = 2\nz = 3\n")
        self.commit("Add three lines")
        scope = json.loads(self.cli("scope", "--range", f"{self.base}..HEAD"))
        self.assertEqual((scope["base"], scope["base_source"], scope["mode"], scope["slug"]),
                         (self.base, "range", "short", "feature-x"))
        self.assertEqual(scope["totals"], {"files": 1, "added": 3, "deleted": 0})

    def test_mode_boundaries(self) -> None:
        for name, count in (("a.py", 48), ("b.py", 1), ("c.py", 1)):
            self.put(name, "x\n" * count)
        scope = json.loads(self.cli("scope"))
        self.assertEqual((scope["totals"]["files"], scope["totals"]["added"], scope["mode"]), (3, 50, "short"))
        self.put("a.py", "x\n" * 49)
        scope = json.loads(self.cli("scope"))
        self.assertEqual((scope["totals"]["added"], scope["mode"]), (51, "full"))
        self.put("a.py", "x\n")
        self.put("d.py", "x\n")
        scope = json.loads(self.cli("scope"))
        self.assertEqual((scope["totals"]["files"], scope["totals"]["added"], scope["mode"]), (4, 4, "full"))

    def test_default_base_is_merge_base_with_main(self) -> None:
        self.put("feature.py", "x = 1\n")
        self.commit("Feature commit")
        self.git("checkout", "-q", "main")
        self.put("main.py", "x = 2\n")
        self.commit("New main commit")
        self.git("checkout", "-q", "feature/x")
        scope = json.loads(self.cli("scope"))
        self.assertEqual((scope["base"], scope["base_source"]), (self.base, "main"))

    def test_review_artifacts_are_excluded_and_inputs_discovered(self) -> None:
        plan = "docs/plans/p.md"
        qa = "docs/testing/reports/r.md"
        review = "docs/reviews/2026-12-04-feature-x.md"
        self.put(plan, "# Plan title\n\n## Context\nFirst line.\nSecond line.\n\n### Task 1: Do it\n")
        self.put("feature.py", "x = 1\n")
        self.commit("Implement", f"Delivery-Plan: {plan}\nDelivery-Task: 1")
        self.put(qa, "## Summary\n- QA passed\n\n### [HIGH] QA-001: Broken\n**Status:** ✅ Fixed (2026-12-04)\n")
        self.commit("Record QA", f"Delivery-QA: {qa}")
        report = self.put(review, "### [LOW] SEC-001: Leak\n\n### Checks\n- Tests pass\n")
        feedback = self.put(review.replace(".md", "-feedback.md"), "# Feedback\n")
        os.utime(report, (10000, 10000))
        os.utime(feedback, (13600, 13600))
        scope = json.loads(self.cli("scope"))
        self.assertEqual([entry["path"] for entry in scope["files"]], ["feature.py"])
        self.assertEqual(scope["excluded_artifacts"], 4)
        inputs = scope["inputs"]
        self.assertEqual(inputs["plans"], [{"path": plan, "title": "Plan title",
                                           "intro": "First line. Second line.", "tasks": ["Task 1: Do it"]}])
        self.assertEqual(inputs["review"], {"path": review, "checks": ["- Tests pass"], "findings": [
            {"id": "SEC-001", "title": "Leak", "severity": "LOW", "status": "open"},
        ]})
        self.assertEqual(inputs["qa"]["path"], qa)
        self.assertEqual(inputs["qa"]["summary"], ["- QA passed"])
        self.assertEqual(inputs["qa"]["findings"][0]["status"], "✅ Fixed (2026-12-04)")
        self.assertEqual([(commit["plan"], commit["task"]) for commit in scope["commits"]],
                         [(plan, "1"), (None, None)])

    def test_none_disables_discovery_and_unsafe_paths_are_rejected(self) -> None:
        self.put("docs/reviews/2026-12-04-feature-x.md", "# Review\n")
        self.put("docs/testing/reports/r.md", "# QA\n")
        self.put("docs/plans/real.md", "# Plan\n")
        (self.repo / "docs/plans/link.md").symlink_to("real.md")
        scope = json.loads(self.cli("scope", "--review", "none", "--qa", "none",
                                    "--plan", "../x.md", "--plan", "docs/plans/link.md"))
        self.assertIsNone(scope["inputs"]["review"])
        self.assertIsNone(scope["inputs"]["qa"])
        self.assertEqual(scope["inputs"]["plans"], [])
        errors = scope["inputs"]["errors"]
        self.assertEqual(len(errors), 2)
        self.assertTrue(errors[0].startswith("plan ../x.md rejected: "))
        self.assertTrue(errors[1].startswith("plan docs/plans/link.md rejected: "))

    def test_uncommitted_changes_are_listed(self) -> None:
        self.put("seed.py", "# edited\n")
        self.put("fresh.py", "x = 1\n")
        self.put("docs/reviews/report.md", "# Review\n")
        scope = json.loads(self.cli("scope"))
        self.assertEqual(scope["uncommitted"], ["fresh.py", "seed.py"])

    def test_empty_scope_exits_3(self) -> None:
        self.assertEqual(json.loads(self.cli("scope", code=3)),
                         {"empty": True, "base": self.base, "base_short": self.base[:7]})

    def test_added_tests_are_named(self) -> None:
        self.put("tests/test_a.py", "def test_locks():\n    pass\n")
        self.put("web/a.test.ts", 'it("unlocks the account", () => {})\n')
        self.commit("Add Python and TypeScript tests")
        self.put("tests/UnlockTest.php", "<?php\npublic function testUnlock(): void {}\n")
        scope = json.loads(self.cli("scope"))
        self.assertEqual(scope["tests_added"], ["test_locks", "unlocks the account", "testUnlock"])

    def test_paths_create_a_self_ignoring_directory_and_avoid_collisions(self) -> None:
        args = ("paths", "--slug", "feature-x", "--date", "2026-12-04")
        paths = json.loads(self.cli(*args))
        self.assertEqual(paths["dir"], "docs/reviews/overviews")
        self.assertEqual((self.repo / paths["dir"] / ".gitignore").read_text(encoding="utf-8"),
                         "# Created by /code-review:overview: change overviews stay local and are never committed.\n*\n")
        for kind in ("html", "pr"):
            self.git("check-ignore", "-q", "--", paths[kind])
            self.assertEqual(Path(paths[f"{kind}_abs"]), Path(os.path.realpath(self.repo / paths[kind])))
            self.put(paths[kind], "Draft\n")
        for kind in ("template", "example"):
            self.assertTrue(Path(paths[kind]).is_file())
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")
        second = json.loads(self.cli(*args))
        self.assertEqual(Path(second["html"]).name, "2026-12-04-feature-x-2-overview.html")
        self.assertEqual(Path(second["pr"]).name, "2026-12-04-feature-x-2-pr.md")
        self.cli("paths", "--slug", "../x", code=2)

    def test_report_commands_still_pick_the_review_report(self) -> None:
        name = "docs/reviews/2026-12-04-feature-x.md"
        report = self.put(name, "# Review\n")
        html = self.put("docs/reviews/overviews/2026-12-04-feature-x-overview.html", "Overview\n")
        pr = self.put("docs/reviews/overviews/2026-12-04-feature-x-pr.md", "PR\n")
        os.utime(report, (10000, 10000))
        for artifact in (html, pr):
            os.utime(artifact, (13600, 13600))
        for command in ("fix-all.md", "fix-report.md", "fix.md"):
            with self.subTest(command=command):
                lines = (PLUGIN / "commands" / command).read_text(encoding="utf-8").splitlines()
                if command == "fix.md":
                    ls = next(line for line in lines if line.startswith('ls -t "$target_dir"/*.md'))
                    shell = f"target_dir=docs/reviews; {ls}"
                else:
                    line = next(line for line in lines if line.startswith("newest_review="))
                    shell = f'{line}; printf %s "$newest_review"'
                self.assertEqual(self.run_command("bash", "-c", shell, check=True).stdout.strip(), name)
        allocator = PLUGIN / "scripts/allocate-feedback-file.sh"
        self.assertEqual(self.run_command("bash", allocator, "feature-x", check=True).stdout.strip(), name)

    def test_check_blocks_a_secret_from_the_diff_and_never_prints_it(self) -> None:
        token, password = "ghp_" + "x" * 36, "s3cr3t-value-1"
        self.put("seed.py", f'API_TOKEN = "{token}"\n')
        self.put(".env", f"DB_PASSWORD={password}\n")
        html = self.example().replace("</footer>", f"<code>{token}</code></footer>")
        pr = BASE_PR + f"\nCheck `{password}`.\n"
        output = self.check(html, pr, code=1)
        self.assertEqual(sum(line.startswith("problem: ") for line in output.splitlines()), 2)
        self.assertIn("ghp_…[REDACTED]", output)
        self.assertIn("s3cr…[REDACTED]", output)
        self.assertNotIn(token, output)
        self.assertNotIn(password, output)
        self.assertIn("deleted: ", self.check(html, pr, code=1, final=True))
        self.assertFalse(self.html.exists())
        self.assertFalse(self.pr.exists())
        self.assertEqual(self.check(html.replace(token, "ghp_…[REDACTED]"),
                                    pr.replace(password, "s3cr…[REDACTED]")).strip(), "check: ok")

    def test_check_rejects_unsafe_or_incomplete_html(self) -> None:
        example = self.example()
        cases = {
            "script": ("why", example.replace('id="why">', 'id="why"><script></script>')),
            "stylesheet": ("why", example.replace('id="why">', 'id="why"><link rel=stylesheet href=https://example.invalid/x>')),
            "image": ("why", example.replace('id="why">', 'id="why"><img src="https://example.invalid/x">')),
            "SVG fill": ("what", example.replace('<rect class="lane"', '<rect fill="#ff0000" class="lane"', 1)),
            "SVG style": ("what", example.replace('<rect class="lane"', '<rect style="opacity:1" class="lane"', 1)),
            "placeholder": ("summary", example.replace("<h1>", "<h1>{{TITLE}}", 1)),
            "id": ("evidence", example.replace(' id="evidence"', "", 1)),
            "mode": ("mode", example.replace('data-overview-mode="full"', 'data-overview-mode="short"', 1)),
            "answer": ("rules", re.sub(r'(id="rules">.*?)<p class="answer">.*?</p>', r"\1", example, count=1, flags=re.S)),
            "rule status": ("rules", example.replace('<article class="rule card" data-status="changed"',
                                                     '<article class="rule card" data-status="maybe"', 1)),
            "diagram": ("what", re.sub(r"<svg\b.*?</svg>", "", example, count=1, flags=re.S)),
            "glossary": ("glossary", re.sub(r'(<dl class="glossary">).*?(</dl>)', r"\1\2", example, count=1, flags=re.S)),
            "policies": ("policies", re.sub(r'<table class="policy-matrix">.*?</table>', "", example, count=1, flags=re.S)),
            "facts": ("summary", re.sub(r'<div class="fact">.*?</div>', "", example, count=1, flags=re.S)),
        }
        for defect, (section, html) in cases.items():
            with self.subTest(defect=defect):
                self.assertNotEqual(html, example)
                self.assertRegex(self.check(html, code=1), rf"(?m)^problem: .*{section}")

    def test_check_pr_section_rules(self) -> None:
        cases = {
            "order": BASE_PR.replace("## Risk", "## Temporary").replace(
                "## Verification", "## Risk").replace("## Temporary", "## Verification"),
            "missing": BASE_PR.replace("## What must stay true\n", ""),
            "extra": BASE_PR + "\n## Notes\nOther text.\n",
            "HTML": BASE_PR + "\n<details>More</details>\n",
            "mermaid": BASE_PR + "\n```mermaid\nflowchart LR\n```\n",
            "table": BASE_PR + "\n| First | Second |\n",
            "checkbox": BASE_PR + "\n- [ ] Verify again\n",
            "image": BASE_PR + "\n![x](y)\n",
        }
        for defect, pr in cases.items():
            with self.subTest(defect=defect):
                self.assertIn("problem: ", self.check(pr=pr, code=1))
        self.assertEqual(self.check(pr=BASE_PR + "\nUse `<T>` for the type.\n").strip(), "check: ok")

    def test_readability_warnings_do_not_fail(self) -> None:
        example = self.example()
        long_sentence = " ".join(["word"] * 31) + "."
        for tag in ("p", "pre", "details"):
            with self.subTest(tag=tag):
                html = example.replace('id="why">', f'id="why"><{tag}>{long_sentence}</{tag}>', 1)
                output = self.check(html)
                self.assertEqual("warning: long sentence in #why" in output, tag == "p")
                self.assertEqual(output.splitlines()[-1], "check: ok")
        html = re.sub(r'(id="why">.*?<p class="answer">).*?</p>',
                      r"\1First. Second. Third.</p>", example, count=1, flags=re.S)
        self.assertIn("warning: ", self.check(html))

    def test_template_and_example_pass_check(self) -> None:
        template = (SKILL / "template.html").read_text(encoding="utf-8")
        full = re.sub(r"\{\{[A-Z0-9_]+\}\}", "x", template)
        self.assertEqual(self.check(full).strip(), "check: ok")
        short = re.sub(r"<!-- full only -->\s*<(nav|section)\b.*?</\1>", "", full, flags=re.S)
        short = short.replace('data-overview-mode="full"', 'data-overview-mode="short"').replace(" with-toc", "")
        self.assertEqual(self.check(short, mode="short").strip(), "check: ok")
        self.assertEqual(self.check().strip(), "check: ok")

    def test_text_gives_a_readable_outline(self) -> None:
        outline = self.cli("text", SKILL / "example.html")
        self.assertIn("# Lock an account after failed logins", outline)
        self.assertIn("## Which rules must always hold?", outline)
        self.assertRegex(outline, r"(?m)^LOGIN_MAX_ATTEMPTS = 5.* \| holds")
        self.assertRegex(outline, r"(?m)^\[diagram\]")
        self.assertNotIn("--panel", outline)
        self.assertNotIn("Count failures", outline)

    @unittest.skipUnless(hasattr(os, "fork"), "serve requires fork")
    def test_serve_serves_only_its_directory_and_detaches(self) -> None:
        contents = "<!doctype html>\n<h1>Local page</h1>\n"
        self.put("outside.txt", "Not served\n")
        directory = self.put("public/a.html", contents).parent
        server = json.loads(self.cli("serve", directory, "--ttl", "120"))
        self.addCleanup(os.kill, server["pid"], signal.SIGTERM)
        with urlopen(server["url"] + "a.html", timeout=5) as response:
            self.assertEqual((response.status, response.read()), (200, contents.encode("utf-8")))
        for path in ("../outside.txt", ""):
            with self.subTest(path=path):
                with self.assertRaises(HTTPError) as error:
                    urlopen(server["url"] + path, timeout=5).close()
                with error.exception:
                    self.assertEqual(error.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
