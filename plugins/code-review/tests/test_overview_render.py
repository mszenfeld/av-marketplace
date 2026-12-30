"""Exercise deterministic rendering against the shared overview v1 fixture."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from collections import Counter
from pathlib import Path

import test_overview_json as conformance

import overview
import overview_json
import overview_render

ASSETS = conformance.SCRIPT.parents[1]
RENDERER = conformance.SCRIPT.with_name("overview_render.py")
HELPER = RENDERER.with_name("overview.py")
PATH_ARGS = ("paths", "--slug", "feature-checkout", "--date", "2026-01-03")
SVG = ('<svg viewBox="0 0 760 80" width="100%" role="img" aria-label="Checkout flow">'
       '<rect class="box" x="10" y="10" width="220" height="50" rx="8"/>'
       '<text class="t-title" x="24" y="40">Checkout</text></svg>')
CASES = {case["name"]: case for case in json.loads((conformance.SUITE / "cases.json").read_bytes())["cases"]}
POLISH_RULE = "Kod importujący shop.prices nadal działa."


def fixture_document(mode: str) -> dict:
    return json.loads((conformance.SUITE / "documents" / f"{mode}.json").read_bytes())


def polish_document() -> dict:
    document = conformance.apply_patch(fixture_document("full"), CASES["pull-request-valid"]["patch"])
    document.update(language="pl", title="Rozliczanie zamówień")
    document["summary"]["lead"] = "Pusty koszyk nie może stać się zamówieniem."
    document["rules"][0]["text"] = POLISH_RULE
    return document


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


# A complete 1×1 RGB PNG (including the filter byte, compressed row and chunk CRCs).
PNG = b"\x89PNG\r\n\x1a\n" + (
    png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    + png_chunk(b"IDAT", zlib.compress(b"\0\x24\x48\xc4"))
    + png_chunk(b"IEND", b"")
)


class OverviewRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.workspace = Path(workspace.name).resolve()
        spec = json.loads((conformance.SUITE / "repo.json").read_bytes())
        cls.fixture = cls.workspace / "fixture"
        conformance.build_fixture(cls.fixture, spec)
        cls.env = conformance.fixture_env(cls.workspace, spec["author"])

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(dir=self.workspace)
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / "repo"
        shutil.copytree(self.fixture, self.repo, symlinks=True)
        self.paths = json.loads(self.run_cli(HELPER, *PATH_ARGS))
        self.document = self.repo / self.paths["json"]
        self.html = self.repo / self.paths["html"]
        self.pr = self.repo / self.paths["pr"]
        self.svg = self.repo / f'{self.paths["figures"]}F1.svg'

    def run_cli(self, script: Path, *args: str | Path, code: int = 0) -> str:
        result = subprocess.run(
            [sys.executable, script, *args], cwd=self.repo, env=self.env,
            capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, code, (result.args, result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        return result.stdout

    def write_document(self, document: dict, *, diagram: bool = True) -> None:
        self.document.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        if document["mode"] == "full" and diagram:
            self.svg.write_text(SVG, encoding="utf-8")

    def render(self, code: int = 0) -> str:
        return self.run_cli(RENDERER, "render", self.paths["json"], code=code)

    def check(self, *args: str, code: int = 0) -> str:
        return self.run_cli(RENDERER, "check", *args, self.paths["json"], code=code)

    def test_short_document_without_qa_renders_matching_files(self) -> None:
        self.write_document(fixture_document("short"))
        self.assertIn(f'rendered: {self.paths["html"]} {self.paths["pr"]}', self.render())
        self.assertIn("check: ok", self.check())
        html, pr = self.html.read_text(encoding="utf-8"), self.pr.read_text(encoding="utf-8")
        self.assertIn('data-overview-mode="short"', html)
        self.assertIn('lang="en"', html)
        self.assertNotIn('id="why"', html)
        root = overview.parse_html(html)
        rows = list(next(root.elements("table", "evidence")).elements("tr"))
        qa = next(rows[1].elements("span", "chip"))
        self.assertEqual(qa.text(), "No QA")
        self.assertTrue(qa.has_class("muted"))
        checked = list(root.elements("div", "fact"))[-1]
        self.assertEqual(next(checked.elements(css_class="fact-label")).text(), "Checked")
        dot = next(checked.elements(css_class="dot"))
        self.assertTrue(dot.has_class("warn"))
        self.assertFalse(dot.has_class("ok"))
        self.assertIn("**0 violated · 0 at risk · 0 unverified · 1 hold**", pr)
        self.assertIn("- QA → no QA report (no result)", pr)
        sha = hashlib.sha256(self.document.read_bytes()).hexdigest()
        self.assertIn(f'<meta name="overview-json-sha256" content="{sha}">', html)

    def test_full_polish_document_keeps_its_language_and_an_english_pr(self) -> None:
        self.write_document(polish_document())
        self.render()
        html, pr = self.html.read_text(encoding="utf-8"), self.pr.read_text(encoding="utf-8")
        self.assertIn('lang="pl"', html)
        self.assertIn("<h2>Jakie reguły muszą zawsze obowiązywać?</h2>", html)
        self.assertIn(POLISH_RULE, html)
        self.assertEqual(re.findall(r"^## (.+)$", pr, re.M), list(overview.PR_HEADINGS))
        self.assertIn("Code that imports shop.prices keeps working", pr)
        self.assertNotIn(POLISH_RULE, pr)
        self.assertIn("check: ok", self.check())

    def test_three_formats_agree(self) -> None:
        for document in (fixture_document("short"), polish_document()):
            with self.subTest(mode=document["mode"]):
                self.write_document(document)
                self.render()
                root = overview.parse_html(self.html.read_text(encoding="utf-8"))
                pr = self.pr.read_text(encoding="utf-8")
                pr_problems, pr_counts = overview.check_pr(pr)
                self.assertEqual(pr_problems, [])
                self.assertEqual(pr_counts, Counter(rule["verdict"] for rule in document["rules"]))
                self.assertEqual(overview.rule_verdicts(root), pr_counts)
                risks = [risk["level"] for risk in document["risks"]]
                levels = {"bad": "high", "warn": "medium", "muted": "low"}
                self.assertEqual([
                    levels[next(card.elements("span", "chip")).attrs["class"].split()[1]]
                    for card in root.elements("article", "risk")
                ], risks)
                pr_risks = pr.split("## Risk\n", 1)[1].split("\n## Verification", 1)[0]
                self.assertEqual([level.lower() for level in re.findall(r"^- \*\*(\w+):\*\*", pr_risks, re.M)], risks)
                qa_row, *check_rows = list(next(root.elements("table", "evidence")).elements("tr"))[1:]
                qa_line, *pr_check_lines = pr.split("## Verification\n", 1)[1].split("\n\n## How to revert", 1)[0].splitlines()
                qa_counts = document["verification"]["qa"]
                if qa_counts["report"] is None:
                    self.assertIn("No QA report", qa_row.text())
                    self.assertEqual(qa_line, "- QA → no QA report (no result)")
                else:
                    self.assertIn(
                        "zaliczone: {passed}, niezaliczone: {failed}, bez wyniku: {noResult}".format(**qa_counts),
                        qa_row.text(),
                    )
                    self.assertEqual(qa_line, "- QA → 2 passed, 0 failed, 1 without a result (partial)")
                statuses = {"ok": "pass", "bad": "fail", "warn": "partial", "muted": "no-result"}
                html_checks = []
                for row in check_rows:
                    name, _, result = row.elements("td")
                    chip = next(result.elements("span", "chip"))
                    html_checks.append((name.text(), result.text().removeprefix(chip.text() + " "),
                                        statuses[chip.attrs["class"].split()[1]]))
                pr_checks = []
                for line in pr_check_lines:
                    if not line.startswith("- `"):
                        continue
                    match = re.fullmatch(r"- `([^`]+)` → (.+) \((pass|fail|partial|no result)\)", line)
                    if match is None:
                        self.fail(f"Invalid check bullet: {line!r}")
                    name, result, status = match.groups()
                    pr_checks.append((name, result, status.replace(" ", "-")))
                expected = [(c["check"], c["result"], c["status"]) for c in document["verification"]["checks"]]
                self.assertEqual(html_checks, expected)
                self.assertEqual(pr_checks, expected)

    def test_local_document_warns_and_goes_stale(self) -> None:
        case = CASES["local-valid"]
        conformance.apply_worktree(self.repo, case["worktree"])
        self.write_document(conformance.apply_patch(fixture_document("full"), case["patch"]))
        self.render()
        self.assertIn("check: ok", self.check())
        self.assertIn('class="callout warn"', self.html.read_text(encoding="utf-8"))
        (self.repo / "shop/extra.py").write_text("extra = 1\n", encoding="utf-8")
        self.assertIn('problem: json stale-local "/revision/uncommitted"', self.check(code=1))

    def test_damaged_map_is_refused_and_leaves_no_render(self) -> None:
        document = fixture_document("full")
        self.write_document(document)
        self.render()
        self.write_document(conformance.apply_patch(document, CASES["lines-outside-hunk"]["patch"]))
        self.assertIn("problem: json bad-lines", self.render(code=1))
        self.assertFalse(self.html.exists())
        self.assertFalse(self.pr.exists())

    def test_another_commit_keeps_the_set_and_paths_start_a_new_one(self) -> None:
        self.write_document(fixture_document("full"))
        self.render()
        (self.repo / "README.md").write_text("Another change\n", encoding="utf-8")
        conformance.commit_worktree(
            self.repo, self.env, {"date": "2026-01-04T10:00:00+00:00", "message": "Update README"},
        )
        self.assertIn("check: ok", self.check())
        self.assertTrue(json.loads(self.run_cli(HELPER, *PATH_ARGS))["json"].endswith(
            "2026-01-03-feature-checkout-2-overview.json",
        ))

    def test_editing_the_json_after_render_is_detected(self) -> None:
        document = fixture_document("short")
        self.write_document(document)
        self.render()
        document["summary"]["lead"] = "Discounts lower the cart total."
        self.write_document(document)
        self.assertIn("does not match a render of", self.check(code=1))

    def test_final_check_deletes_only_the_set(self) -> None:
        self.write_document(fixture_document("full"))
        self.render()
        self.html.write_bytes(b"x")
        neighbors = [self.html.with_name(name) for name in (
            "2026-01-03-feature-checkout-notes.svg", "2026-01-03-other-F1.svg",
        )]
        for path in neighbors:
            path.write_bytes(b"keep")
        output = self.check("--final", code=1)
        deleted = next(line for line in output.splitlines() if line.startswith("deleted: "))
        members = (self.document, self.html, self.pr, self.svg)
        self.assertEqual(set(deleted.split()[1:]), {path.relative_to(self.repo).as_posix() for path in members})
        self.assertFalse(any(path.exists() for path in members))
        self.assertEqual([path.read_bytes() for path in neighbors], [b"keep", b"keep"])

    def test_unsafe_set_members_stop_render_and_final_check(self) -> None:
        self.write_document(fixture_document("full"))
        self.render()
        extra = self.svg.with_name(f'{Path(self.paths["figures"]).name}F2.svg')
        outside = self.repo.parent / "outside.svg"
        outside.write_bytes(b"outside")
        extra.symlink_to(outside)
        for kind, error in (("symlink", "is not a regular git-ignored artifact"), ("tracked", "is not ignored by git")):
            with self.subTest(kind=kind):
                if kind == "tracked":
                    extra.unlink()
                    extra.write_bytes(b"tracked")
                    conformance.git(self.repo, self.env, "add", "-f", str(extra))
                files = (self.document, self.html, self.pr, self.svg, extra, outside)
                before = [file.read_bytes() for file in files]
                self.assertIn(error, self.render(code=2))
                self.assertIn(error, self.check("--final", code=2))
                self.assertEqual([file.read_bytes() for file in files], before)
                self.assertEqual(extra.is_symlink(), kind == "symlink")

    def test_artifact_paths_must_come_from_paths(self) -> None:
        outside = self.repo / self.document.name
        foreign = self.document.with_name("unallocated-overview.json")
        for file in (outside, foreign):
            file.write_bytes(b"\xff")
        self.document.unlink()
        self.document.symlink_to(outside)
        for file in (outside, foreign, self.document):
            with self.subTest(file=file):
                for args, label in ((["render"], "render"), (["check", "--final"], "--final")):
                    self.assertIn(f"{label} accepts only artifacts allocated by paths",
                                  self.run_cli(RENDERER, *args, file, code=2))
                self.assertEqual(file.read_bytes(), b"\xff")
        self.assertTrue(self.document.is_symlink())

    def test_render_requires_pull_request_for_other_languages(self) -> None:
        self.write_document(dict(fixture_document("short"), language="pl"))
        self.assertIn("problem: render pullRequest is required when language is not English", self.render(code=1))
        self.assertFalse(self.html.exists())
        self.assertFalse(self.pr.exists())

    def test_render_requires_figure_files(self) -> None:
        self.write_document(fixture_document("full"), diagram=False)
        self.assertIn(f"problem: render figure F1: missing {self.svg.relative_to(self.repo)}", self.render(code=1))

    def test_render_refuses_documents_it_cannot_render(self) -> None:
        full = fixture_document("full")
        first_figure = full["figures"][0]
        first_rule, second_rule, *other_rules = full["rules"]
        swapped = dict(full, rules=[second_rule, first_rule, *other_rules])
        short = dict(fixture_document("short"), figures=[dict(first_figure, topicIds=[])])
        two_figures = dict(full, figures=[first_figure, dict(first_figure, id="F2")])
        screenshot = dict(full, figures=[dict(first_figure, kind="screenshot")])

        svg = SVG.encode("utf-8")
        gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==")
        png_path = self.svg.with_suffix(".png")
        cases = (
            ("swapped rules", swapped, {self.svg: svg}, (
                "problem: render rules must be sorted by verdict, then status",
                "problem: render rule IDs must be R1 to R<n> in order",
            )),
            ("short with a what figure", short, {self.svg: svg}, (
                'problem: render figure F1: section "what" exists only in full mode',
            )),
            ("two what figures", two_figures, {self.svg: svg, self.svg.with_name(
                f'{Path(self.paths["figures"]).name}F2.svg',
            ): svg}, (
                'problem: render only one figure may use section "what"',
            )),
            ("GIF named PNG", screenshot, {png_path: gif}, (
                f"problem: render figure F1: {png_path.relative_to(self.repo)} is not a PNG image",
            )),
            ("duplicate screenshot", screenshot, {png_path: PNG, png_path.with_suffix(".gif"): gif}, (
                "problem: render figure F1: more than one screenshot; run figure",
            )),
        )

        for name, document, assets, problems in cases:
            with self.subTest(case=name):
                self.write_document(document, diagram=False)
                for path, data in assets.items():
                    path.write_bytes(data)
                lines = self.render(code=1).splitlines()
                self.assertCountEqual([line for line in lines if line.startswith("problem: ")], problems)
                self.assertFalse(self.html.exists())
                self.assertFalse(self.pr.exists())

            for path in assets:
                path.unlink(missing_ok=True)

    def test_render_warns_when_using_english_labels_as_fallback(self) -> None:
        self.write_document(dict(polish_document(), language="de"))
        self.assertIn(
            'warning: render no labels for language "de"; the HTML uses English labels',
            self.render().splitlines(),
        )
        self.assertIn("<h2>Which rules must always hold?</h2>", self.html.read_text(encoding="utf-8"))

    def test_check_reports_missing_pr(self) -> None:
        self.write_document(fixture_document("short"))
        self.render()
        self.pr.unlink()
        self.assertIn(f'problem: {self.paths["pr"]} is missing; run render', self.check(code=1).splitlines())

    def test_render_rejects_unsafe_svg(self) -> None:
        self.write_document(fixture_document("full"), diagram=False)
        for text in (
            SVG + SVG, "<p>x</p>" + SVG, "<svg><script></script></svg>",
            "<svg><foreignObject><p>x</p></foreignObject></svg>", "<svg><style>rect{}</style></svg>",
            '<svg><rect fill="#f00"/></svg>', "<svg><g></svg>", "<svg></svg></svg>",
            "<svg><p>x</p></svg>", '<svg><path unexpected="attribute"/></svg>',
            "<svg><!-- diagram notes --><rect/></svg>",
            '<svg><path marker-end="url(https://example.invalid/a.svg#a)"/></svg>',
            '<svg><g xmlns="http://www.w3.org/1999/xhtml"><rect/></g></svg>',
            SVG.replace(">Checkout</text>", ">{{TITLE}}</text>"),
        ):
            with self.subTest(svg=text):
                self.svg.write_text(text, encoding="utf-8")
                self.assertIn("problem: render figure F1:", self.render(code=1))
                self.assertFalse(self.html.exists())

    def test_screenshot_is_copied_into_the_set(self) -> None:
        source = self.repo / "docs/testing/shots/login.png"
        source.parent.mkdir(parents=True)
        source.write_bytes(PNG)
        document = fixture_document("full")
        document["figures"][0] = {
            "id": "F1", "kind": "screenshot", "section": "what", "caption": "Login form", "alt": "The login form",
        }
        self.write_document(document, diagram=False)
        result = self.run_cli(RENDERER, "figure", self.paths["json"], "F1", source.relative_to(self.repo))
        self.assertIn(f'figure: {self.paths["figures"]}F1.png', result)
        self.render()
        html = self.html.read_text(encoding="utf-8")
        self.assertIn('<figure class="shot" id="F1">', html)
        source.unlink()
        self.assertIn("check: ok", self.check())
        img = next(overview.parse_html(html).elements("img"))
        mime, encoded = img.attrs["src"].split(",", 1)
        self.assertEqual(mime, "data:image/png;base64")
        self.assertEqual(base64.b64decode(encoded, validate=True), PNG)

    def test_figure_refuses_bad_sources_without_creating_a_member(self) -> None:
        self.write_document(fixture_document("full"))
        text, big = self.repo / "short.txt", self.repo / "big.png"
        text.write_text("Not a screenshot", encoding="utf-8")
        with big.open("wb") as stream:
            stream.truncate(overview.MAX_FILE_BYTES + 1)
        for identifier, source, error in (
            ("F1", "../x.png", "image ../x.png rejected: parent path segment"),
            ("F1", text.name, "is not a PNG, JPEG, GIF or WebP image"),
            ("F1", big.name, "is larger than 5 MiB"),
            ("X1", text.name, "figure ID must match F<n>"),
        ):
            with self.subTest(source=source, identifier=identifier):
                self.assertIn(error, self.run_cli(RENDERER, "figure", self.paths["json"], identifier, source, code=2))
                self.assertEqual(list(self.svg.parent.glob(f'{Path(self.paths["figures"]).name}F*')), [self.svg])

    def test_figure_refuses_an_unignored_destination_before_writing(self) -> None:
        source = self.repo / "login.png"
        source.write_bytes(PNG)
        existing = self.svg.with_suffix(".gif")
        existing.write_bytes(b"GIF89a")
        self.svg.with_name(".gitignore").write_text(overview.IGNORE_TEXT + "!*-F1.png\n", encoding="utf-8")
        output = self.run_cli(RENDERER, "figure", self.paths["json"], "F1", source.name, code=2)
        self.assertIn("is not ignored by git", output)
        self.assertFalse(self.svg.with_suffix(".png").exists())
        self.assertEqual(existing.read_bytes(), b"GIF89a")

    def test_check_finds_a_secret_from_the_cited_commit_in_a_figure(self) -> None:
        old, later = "fixture-figure-password", "fixture-later-password"
        source = self.repo / "shop/credentials.py"
        source.write_text(f'password = "{old}"\n', encoding="utf-8")
        head = conformance.commit_worktree(
            self.repo, self.env, {"date": "2026-01-04T10:00:00+00:00", "message": "Add fixture credentials"},
        )
        source.write_text(f'password = "{later}"\n', encoding="utf-8")
        env = conformance.dated_env(self.env, "2026-01-05T10:00:00+00:00")
        conformance.git(self.repo, env, "commit", "-qam", "Change fixture credentials")
        document = fixture_document("full")
        document["revision"]["head"] = head
        self.write_document(document, diagram=False)
        self.svg.write_text(f"<svg><text>{old} {later}</text></svg>", encoding="utf-8")
        self.render()
        output = self.check(code=1)
        found = [line for line in output.splitlines() if line.startswith("problem: secret")]
        self.assertCountEqual(found, [
            f"problem: secret from shop/credentials.py appears in {path.relative_to(self.repo)}: fixt…[REDACTED]"
            for path in (self.svg, self.html)
        ])
        self.assertNotIn(old, output)
        self.assertNotIn(later, output)

    def test_final_check_rejects_credentials_quoted_from_qa_reports(self) -> None:
        tracked, untracked = "fixture-cited-qa-value", "fixture-untracked-qa-value"
        cited_report = Path("docs/testing/reports/cited-qa.md")
        local_report = Path("docs/testing/reports/local-qa.md")
        (self.repo / cited_report).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / cited_report).write_text(f'password = "{tracked}"\n', encoding="utf-8")
        head = conformance.commit_worktree(
            self.repo, self.env, {"date": "2026-01-04T10:00:00+00:00", "message": "Add cited QA report"},
        )
        (self.repo / local_report).write_text(f'password = "{untracked}"\n', encoding="utf-8")

        document = fixture_document("full")
        document["revision"]["head"] = head
        document["verification"]["checks"][0]["result"] = (
            f"QA recorded {tracked} and {untracked} while checking that checkout preserves the original "
            "cart state when the customer leaves and then returns to the checkout page to confirm "
            "the order before submitting it"
        )
        self.write_document(document)
        self.render()

        output = self.check("--final", code=1)
        for report in (cited_report, local_report):
            with self.subTest(report=report):
                self.assertIn(f'problem: secret from {report} appears in {self.paths["pr"]}: fixt…[REDACTED]', output)
        self.assertIn('warning: long sentence in #evidence: "Pass QA recorded fixt…[REDACTED]', output)
        self.assertNotIn(tracked, output)
        self.assertNotIn(untracked, output)
        for path in (self.document, self.html, self.pr, self.svg):
            self.assertFalse(path.exists())

    def test_pr_escapes_markup_from_strings(self) -> None:
        document = fixture_document("short")
        document["rules"][0]["text"] = "<b>x</b> | {{TITLE}} - [ ] keeps working"
        self.write_document(document)
        self.render()
        self.assertIn("check: ok", self.check())
        self.assertIn(r"&lt;b\>x&lt;/b\>", self.pr.read_text(encoding="utf-8"))
        self.assertIn("&lt;b&gt;x", self.html.read_text(encoding="utf-8"))

    def test_literal_path_command_and_result_survive_rendering(self) -> None:
        document = fixture_document("full")
        path = "shop/two  words.py"
        command = "echo '{{TITLE}}  as written'"
        result = "printed two  spaces"
        (self.repo / path).write_text("value = 1\n", encoding="utf-8")
        document["revision"].update(state="local", uncommitted=[path])
        document["changes"][0]["paths"].append(path)
        document["verification"]["checks"][0].update(check=command, result=result)
        self.write_document(document)
        self.render()
        self.assertIn("check: ok", self.check())
        pr = self.pr.read_text(encoding="utf-8")
        self.assertIn(f"- `{command}` → {result} (pass)", pr)
        root = overview.parse_html(self.html.read_text(encoding="utf-8"))
        self.assertIn(path, [el.text() for el in next(root.elements("table", "files")).elements("code")])
        checks = next(root.elements("table", "evidence"))
        self.assertIn(command, checks.text())
        self.assertIn(result, checks.text())

    def test_scope_and_validator_share_the_diff(self) -> None:
        for key, value in (("diff.renameLimit", "1"), ("diff.algorithm", "patience"), ("diff.context", "0")):
            conformance.git(self.repo, self.env, "config", key, value)
        document = fixture_document("full")
        scope = json.loads(self.run_cli(HELPER, "scope", "--range", document["revision"]["base"] + "..HEAD"))
        self.assertEqual(scope["mode"], "full")
        self.assertEqual({(f["path"], f["old_path"], f["status"][0]) for f in scope["files"]}, {
            (f.path, f.old_path, f.status[0]) for f in overview_json.scoped_diff(self.repo, document).files
        })
        pricing = next(f for f in scope["files"] if f["path"] == "shop/pricing.py")
        self.assertEqual(pricing["old_path"], "shop/prices.py")
        self.assertEqual(pricing["hunks"], {"old": [[1, 4]], "new": [[1, 4]]})
        self.write_document(document)
        self.render()


class OverviewRenderingTests(unittest.TestCase):
    def context(self, document: dict, figures: dict[str, str] | None = None) -> overview_render.RenderContext:
        paths = dict.fromkeys(path for change in document["changes"] for path in change["paths"])
        files = [overview.ChangedFile(path, None, "M", 5, 1, overview.classify_area(path)) for path in paths]
        labels, _ = overview_render.labels_for(document["language"])
        return overview_render.RenderContext(files, 0, figures or {}, "example.json", "1" * 64, labels)

    def test_pr_renders_user_and_team_mentions_as_literal_text(self) -> None:
        document = fixture_document("short")
        document["summary"]["lead"] = "Review @someone and @org/team."
        document["verification"]["checks"][0].update(
            check="compare @someone", result="@someone  copied @org/team and wrote to dev@example.org",
        )

        pr = overview_render.render_pr(document)

        self.assertIn("Review `@`someone and `@`org/team.", pr)
        self.assertIn("- `compare @someone` → `@`someone  copied `@`org/team and wrote to dev`@`example.org (pass)", pr)

    def test_terms_are_marked_once_per_section(self) -> None:
        document = fixture_document("short")
        document["terms"] = [{"term": "cart", "definition": "The list of items a customer buys."}]
        html = overview_render.render_html(document, self.context(document))
        self.assertEqual(html.count('class="term"'), 5)
        root = overview.parse_html(html)
        self.assertEqual([
            node.attrs["id"] for node in root.elements() if "id" in node.attrs and node.has(css_class="term")
        ], ["summary", "rules", "changes", "evidence", "risks"])
        for node in root.elements():
            if node.tag in ("details", "h1", "h2", "h3"):
                self.assertFalse(node.has(css_class="term"), node.text())

    def test_every_paint_reference_resolves_to_one_element(self) -> None:
        document = fixture_document("full")
        diagram = SVG.replace('class="box"', 'class="box changed"')
        html = overview_render.render_html(document, self.context(document, {"F1": diagram}))
        references = set(re.findall(r"url\(#([^)]+)\)", html))
        self.assertTrue(references)
        for identifier in references:
            self.assertEqual(html.count(f'id="{identifier}"'), 1, identifier)

    def test_example_document_is_valid_and_renders_cleanly(self) -> None:
        document = json.loads((ASSETS / "example.json").read_bytes())
        schema = json.loads(overview_json.SCHEMA_PATH.read_bytes())
        issues = [*overview_json.Schema(schema).diagnose(document, schema, ()), *overview_json.identifier_issues(document),
                  *overview_json.consistency_issues(document)]
        self.assertEqual(issues, [])
        figures = {identifier: (ASSETS / f"example-{identifier}.svg").read_text(encoding="utf-8")
                   for identifier in ("F1", "F2")}
        html = overview_render.render_html(document, self.context(document, figures))
        pr = overview_render.render_pr(document)
        problems, _, _ = overview.artifact_problems(html, pr, document["mode"])
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
