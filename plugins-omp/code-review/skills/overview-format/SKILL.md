---
name: "code-review:overview-format"
description: "Use when /code-review:overview writes a change overview: one Overview JSON v1 document in plain language for a reader without context (rules and settings, the code map, figures, the English PR layer), the helper that renders the HTML and the PR section from it, the outside reader and the render check."
---

# Overview Format

## Purpose

Write one Overview JSON v1 document and one file per illustration. `render` makes the self-contained HTML overview and the Markdown PR section without another model call. Never write or edit the HTML or PR section yourself.

The reader knows only the task title and a short description of the feature. Answer three questions: What changes for people? Which rules must always hold, and how does the change affect them? Which settings alter those rules?

Ask no questions and commit nothing. Write only to paths allocated by `paths` under the git-ignored `docs/reviews/overviews/` directory.

## Evidence

Base every claim on the diff, the plan, the review report, the QA report, the lines supplied by Delivery, or command output observed in this run. Do not invent counts, rules, risks or safeguards. Say what is unknown. The command does not run project tests or builds. A test found in the diff is evidence of what it checks, not that it passed.

## Modes

Set `mode` to `scope.mode` without overriding it. `short` means at most 3 files and at most 50 added and deleted lines combined; otherwise the mode is `full`. Only scoped files count, not the excluded review artifacts.

| Mode | HTML IDs rendered in document order |
|---|---|
| `full` | `summary`, `toc`, `why`, `what`, `rules`, `policies`, `changes`, `evidence`, `risks`, `undo`, `before-merge`, `sources` |
| `short` | `summary`, `rules`, `policies`, `changes`, `evidence`, `risks`, `undo`, `sources` |

Both modes explain terms inline. Figures are allowed but not required in `short`.

## Rules and settings

A **rule** (invariant) must be true regardless of input and settings. Examples: “A password never appears in logs” and “`/fix-all` always selects a review report from `docs/reviews/`.” A **setting** (policy) is something a person can change without changing code: a config key, environment variable, feature flag, command-line flag, role or permission, or a default. Named code constants that set a limit, duration or threshold also count as settings.

Find rules as follows:

1. Gather candidates from the plan and docs (`never`, `always`, `only`, `must`, `at most`, `at least`, or their equivalents in the prose language); new and changed tests (`scope.tests_added` and test names in the diff); guards in touched code (validation, `raise`/`throw`/`abort`, early `return`, permission checks, assertions); and rules in `CLAUDE.md` or `AGENTS.md` that apply to changed files.
2. Keep rules the diff adds or changes, and rules it could break. Read callers of changed functions to establish that last group. Write each `rules[].text` in at most 25 words.
3. Assign one `status` per rule: `new` (introduced), `changed` (the rule itself changed), `weakened` (holds in fewer cases), `removed` (no longer applies) or `kept` (unchanged, but its code was touched). Use `before` to explain the old rule when it changed, weakened or was removed, or what touched an unchanged rule.
4. Assign the first `verdict` that fits, in this order:
   - `violated`: evidence shows the rule fails after the change. Use only a failing test or relevant QA failure, an open review or QA finding marked `[verified]` in the report's finding heading, or a concrete counterexample from the code. Give the input, expected result and actual behavior for a counterexample; cite the code in `locations`.
   - `at-risk`: nothing guards the rule, the diff removes or loosens its guard, or a default or repository-configured setting turns the rule `off` or `unknown`. Use it for an unverified open finding, or if the rule is weakened or removed without the plan stating that intent.
   - `unverified`: a guard exists, but no output from it is available in the evidence.
   - `holds`: a guard exists and you cite its passing output: a Delivery `Verification:` or `QA:` line, a QA report PASS, or a test result line.

   For `violated`, set `origin` to `change` if the diff added or changed the failing behavior, `pre-existing` if the behavior and failing lines are unchanged since the base, or `unknown` if the evidence does not say.
5. In `evidence`, explain why the verdict fits and cite the supporting result when there is one. Put relevant review or QA finding IDs in `findingIds` both on the rule and on the check that covers it. In `guard`, name the code that enforces the rule and the test that checks it, or say “nothing” and add a separate risk. In `depends`, name the settings or say “no setting”. Use structured `locations` for code evidence.
6. Sort rules by `verdict` in the order above, then by `status` (`removed`, `weakened`, `changed`, `new`, `kept`). Assign `id` values `R1`, `R2`, and so on in that order. `render` requires both the order and numbering. Aim for 2–8 rules in `full` and 1–3 in `short` when the evidence supports them. If none are touched, use `rules: []` and a sentence in `rulesNone` explaining why. Never invent a rule to fill a card.

Find settings by checking changed code and its callers for config reads (`os.environ`, `getenv`, `settings.`, `config[`, `process.env`, `import.meta.env`, `$_ENV`, `%env(`, Symfony parameters and `.av/config.toml`), feature flags, arguments (`argparse`, `commander`), role and permission checks (including `allowed-tools`), and named limit constants.

Write one `policies[]` entry per `key` and `value` that changes a rule's outcome, with the default first. Write `value` as a string, `where` as the place to set it, and `isDefault` as a boolean. Each `effects[]` entry names a `ruleId` and one `effect`:

| Effect | Meaning |
|---|---|
| `holds` | The rule still holds. |
| `weaker` | The rule holds in fewer cases or offers less protection. |
| `off` | The rule stops applying. |
| `changes` | The rule behaves differently. |
| `unknown` | The code does not establish the effect; add a separate risk. |

Use a `note` for `weaker`, `off`, `changes` or `unknown`. If a value has no bearing on a rule, omit that effect; the rendered matrix supplies a dash. Base effects on code you read and cite evidence in the relevant rule or topic's `locations`. If no setting changes a rule, use `policies: []` and explain why in `policiesNone`.

## Writing for a reader without context

The reader does not know the code, the plan or the project's internal names.

1. The renderer gives each content section a question heading and a direct answer. Write one or two sentences each for `summary.goal`, `summary.impact`, `verification.summary` and `rollback.summary` when those fields are used. The renderer derives the other answers from the data.
2. Use at most 25 words per sentence. The helper warns about prose sentences longer than 30 words.
3. Put the effect on people first: customers, administrators, operators or PR authors. Explain the mechanism afterwards. Name functions, files, keys and commands only where needed, using their literal names. Put plain text in each string; do not add Markdown, HTML, backticks or links as formatting. Literal identifiers and quoted results can contain punctuation; the renderer escapes it.
4. Explain technical terms the reader needs through [Inline terms](#inline-terms). There is no separate glossary section.
5. Put technical details in `topics`, `tests` and `verification.checks`, not in the lead or section answers.
6. Avoid generalities. Give each claim a source in the diff, plan, report or command output. State what is unknown.
7. Use the same names throughout. For example, rule R2 stays R2 and a setting always has the same key.

Poor answer: “Refactors `LoginGuard` to use a sliding-window counter backed by Redis.”

Better answer: “An account now locks for 15 minutes after 5 wrong passwords in a row.”

## Language

Set `language` (`^[a-z]{2,3}(-[A-Z]{2})?$`) from the plan's prose, otherwise from the user's language in this session, otherwise `en`. The renderer supplies English and Polish HTML labels. Other languages keep their prose and use English labels, with a warning.

For a language whose primary tag is not `en`, supply an English `pullRequest` layer. Write `summary`, one `rules[]` entry per rule (`ruleId`, `text`, `evidence`, `guard`, `depends`), one `risks[]` entry per risk (`riskId`, `title`, `action`), and `rollback` with the same number of steps as `rollback.steps`. Include `rulesNone` and `notChecked` when the corresponding notes appear in the document. Do not duplicate counts, statuses, paths, IDs outside these references, or any verification checks. Quote `verification.checks[].check` and `.result` literally after masking credentials; preserve significant whitespace and leave them untranslated, including in the PR output. Use `miodkuj` for Polish prose when available.

## Credential literals are never written

Before writing any JSON string or SVG, replace each credential value with its first four characters followed by `…[REDACTED]`. Use fewer than four characters if that prefix would expose the whole value. For example, write `API_TOKEN = "ghp_…[REDACTED]"`. This includes Delivery lines and all quoted evidence. Do not copy a screenshot that shows a credential: binary images are not scanned. JSON validation finds candidates in the scoped diff. The HTML, PR Markdown and SVG checks and renderer diagnostics also use candidates from changes to plans and reports and from nonignored untracked text files. Nothing in `docs/reviews/overviews/` supplies candidates. These checks do not replace masking before the first write.

## Role of the change

Set `summary.role` to `feature` for a new feature, `fix` for a complete fix, `part-of-fix` for one part, `enabler` for preparation, `follow-up` for follow-up or cleanup, or `maintenance` for unrelated maintenance. Use the plan, commit subjects and trailers, and the branch name. A `fix:` prefix is not enough by itself. If the evidence does not settle the role, use `not-established` and explain why in `summary.roleNote`. Do not ask the user.

## The document

Use `example.json` and its SVGs for tone, length and shape, not as evidence. Follow the schema returned by `paths`. JSON, including whitespace, must be at most 1 MiB.

| Fields | Source and content | HTML section |
|---|---|---|
| `schemaVersion`, `language`, `mode` | `1`, the prose language, and `scope.mode`. | Document metadata and layout; `toc` only in `full`. |
| `task`, `repository`, `revision`, `date` | Copy `scope.task`, `scope.repository` and `scope.date`. Use full `scope.base` and `scope.head`. Copy `scope.uncommitted` to `revision.uncommitted`; `revision.state` is `local` if and only if that list is nonempty, `committed` otherwise. Include `revision.branch` from `scope.branch` only when nonempty and at most 255 characters. | `summary` shows task, date and revision context. |
| `title`, `summary` | A plain title; `lead` at most 60 words covering the problem, change and outcome; `role` and any `roleNote` from the evidence; `risk` equal to the highest listed level or `none`. In `full`, add `goal` (why) and `impact` (what people experience). | `summary`, `why`, `what` |
| `beforeAfter` | In `full`, one to six rows with `situation`, `before` and `after`. Show real inputs and outcomes from the evidence, not invented examples. | `what` |
| `topics` | The code map: use `id`, `title`, optional `question`, `ruleIds` and `locations` to answer a reader's question or locate a behavior. | `changes` |
| `rules`, `rulesNone` | Rules and evidence as above. | `rules` and its counts in `summary` |
| `policies`, `policiesNone` | Settings and their effects as above. | `policies` |
| `changes` | One entry per changed behavior, not per file: `id` (`C1`, …), `title`, `description` of what changed, `audience`, `topicIds` and `paths` from `scope.files` (old or new where appropriate). The renderer supplies the file statistics. | `changes` |
| `tests` | Use `scope.tests_added` and the tests in the diff. Give each `id` (`T1`, …), literal `name`, `ruleIds` and evidence `locations`. | `evidence` |
| `verification.summary`, `verification.qa` | Say what was verified. From the QA report's `## Summary`, copy its path to `report`, Total to `total`, Pass to `passed` and Fail to `failed`; Skip and Need info count toward `noResult`. Without a report, use `report: null` and zero counts. Missing QA is not a pass. | `evidence` and the Checked tile in `summary` |
| `verification.checks`, `verification.notChecked` | Checks `E1`, … name what ran or was inspected in `check`, what it `proves`, its `ruleIds`, literal `result` and a `status` of `pass`, `fail`, `partial` or `no-result`. Use Delivery lines, review finding counts by status and actual test results. Use `no-result` for a test without an observed outcome. Link `testIds`, `findingIds` and `locations` where relevant. Use `notChecked` for gaps the reader needs to know. | `evidence` |
| `risks` | Use `id` (`risk-1`, …), `level`, `title`, `description`, `action` and `ruleIds`. Every `violated` rule needs a `high` risk citing its ID; every `at-risk` rule needs a risk of any level citing its ID. Consider uncommitted review fixes, rejected inputs in `scope.inputs.errors`, missing guards, `off` or `unknown` effects, and open findings that concern no rule. Give a concrete action. | `risks` and the highest level in `summary` |
| `beforeMerge`, `rollback` | In `full`, list evidence-backed actions in `beforeMerge`. In both modes give concrete `rollback.steps`, with an optional `summary`. Cover data or settings that need restoring as well as code. Do not execute the steps. | `before-merge`, `undo` |
| `sources` | `plans`: up to 10 paths from `scope.inputs.plans[].path`; `review` and `qaReport`: accepted report paths or `null`; optional `qaPlan`: the plan path cited in QA. Build `commits` from `scope.commits` (`sha` from `full_sha`, and `subject`) and copy `scope.commits_truncated` to `commitsTruncated`. | `sources` |
| `figures`, `terms`, `pullRequest` | Illustration records, definitions and English PR prose as described in this skill. | Figures in `what` or `changes`; terms inline; `pullRequest` only in Markdown. |

For every location, use `path`, `side`, inclusive one-based `start` and `end`, `role` (`implementation`, `test`, `config`, `docs` or `caller`) and a brief `label`. Match the old or new path in `scope.files` and overlap a range in `scope.files[].hunks[side]`. `old` is the base tree; `new` is HEAD or, for a local document, the working tree. Do not calculate your own hunk ranges or cite a line outside the file.

Use the diagnostic code and JSON pointer to decide what to fix:

| Validator code | Correction |
|---|---|
| `too-large`, `invalid-json`, `unsupported-version` | Stay within 1 MiB, use UTF-8 JSON with unique keys, and set integer `schemaVersion: 1`. |
| `schema`, `unknown-field` (warning) | Match the named field's type, limit or condition in the schema; remove misspelled or unrecognized keys. |
| `duplicate-id`, `unknown-id` | Make IDs unique and point each reference to an existing entry of the right kind. |
| `inconsistent` | Reconcile QA totals, rule-linked risks and the highest risk, or supply matching `pullRequest` coverage. |
| `foreign-sha` | Use the full `base`, `head` and scoped commit SHAs from `scope`. |
| `local-as-committed`, `stale-local`, `mode-mismatch` | Take a fresh scope and update the document and its evidence. Do not hide local changes or override the mode. |
| `path-not-in-diff`, `wrong-side`, `bad-lines` | Use a scoped path and the correct side; use ranges within the file that overlap a hunk. |
| `secret` | Mask the credential in the source files of the overview, then render again. |

### Inline terms

Use one `terms[]` entry per concept: `term` exactly as used, optional `forms` for other spellings or inflections, and `definition` in one plain-language sentence of at most 20 words, with no nested definitions. The renderer marks the first use in eligible prose in each section, including `summary`. Do not mark the term yourself. Definitions appear on hover or focus; in print they follow the term in parentheses.

## Look and figures

The renderer uses the Tern light and dark styling and Content Security Policy in `template.html`. It embeds illustrations so the HTML needs no scripts or external resources.

Describe each figure in `figures[]`: `id` (`F1`, `F2`, …), `kind` (`diagram`, `mockup` or `screenshot`), `section` (`what` or `changes`), `caption`, `alt` and optional `topicIds`. `what` is `full` only and may have at most one figure. A figure in `changes` appears with the first change sharing a topic, or before the change cards when there is no match.

### Choosing the figure

A figure shows what a person sees or goes through. Pick it from what `summary.impact` says changes. Do not draw boxes and arrows just to fill space.

| What changes for people | Figure |
|---|---|
| A label, message, button or layout appears, moves or disappears and its appearance matters | A screenshot from the evidence, otherwise a mockup |
| A step, decision or destination changes for people or data | A before-and-after flow |
| Only the result of the same steps changes, such as a limit, link, text or status code | None; use `beforeAfter` with real inputs |
| Nothing a person notices, but parts of the system change | A map of the changed parts with a new/changed/unchanged legend |

A new internal step that only changes a value is not a new step for people. When the answer names two kinds of change, draw the one it leads with in `what`; another figure in `changes` is useful only if it explains a different part.

### Flows and maps

Use `kind: diagram`. Show before and after in two labeled lanes, with at most seven boxes per lane and new or changed steps highlighted. Keep labels in plain language; use `.t-mono` for secondary code captions.

- Use `.lane` and `.lane-label` for lanes, `.box` for an unchanged step, and `.box.new`, `.box.changed`, `.box.removed` or `.box.ext` for the other states. Use `.group` for a group outline. In a legend, draw each swatch with the classes of its state. In captions and labels, name the state, not its color.
- Use `.edge` and `.arrow-head` for ordinary connections and add `.hot` for emphasis. Give every marker a unique document-wide `id`.
- Use `.t-title` for the main label, `.t-sub` for context and `.t-label` for edge labels.

### Mockups

Use `kind: mockup` and call it a mockup in the caption. Draw before and after side by side, each about 360 units wide, or draw only after for a new screen. Use `.lane-label` for headings, `.screen` for the frame and `.blk` for content the reader need not read. Give the changed element its real text and mark it with `.box.new`, `.box.changed` or `.box.removed`. Take positions, wording and sizes from the code, task or QA. Omit details the evidence does not establish.

### Screenshots

Use `kind: screenshot` only when the evidence already has an image of the relevant state, such as an image cited in the QA report. Do not run the project to take one. A failed-check screenshot is evidence of the failure, not of a successful outcome. Describe the image in `alt` and say where to look in `caption`. Import the image through `figure`; the helper checks the destination and stores a copy so the renderer does not depend on the source image remaining in place.

### SVG technique

For a diagram or mockup, write `<figures>F<n>.svg`. Immediately before writing or replacing it, run `git check-ignore -q -- '<actual SVG path>'`. Stop without writing if Git does not ignore that path.

Use exactly one well-formed `<svg>` root and nothing else. No XML declarations, comments, processing instructions, CDATA, `<style>`, `<foreignObject>`, scripts or event handlers. Do not use literal `{{` in SVG; the overview reserves it for template placeholders. The renderer checks an SVG element and attribute allowlist before embedding the file. Use classes for style and only `none`, `currentColor`, `url(#…)` or `var(--…)` for paint colors. Marker references must stay in the document. Use UTF-8 and at most 1 MiB per SVG.

Use a 760-unit-wide `viewBox` and `width="100%"`. At 12px, allow about 6.6 units per character (7.2 for mono); at 13px and weight 600, allow 7.6. A box fits roughly `(width − 24) / character width` characters per line. Break longer labels across lines and leave a gap for arrow labels.

## PR section

The renderer writes `-pr.md` in English using `pullRequest` when present, otherwise the English document. It escapes prose for Markdown. Do not edit the file. It has exactly these five headings:

- `## Summary`: role label and `pullRequest.summary` or `summary.lead`.
- `## What must stay true`: all four counts in `**<a> violated · <b> at risk · <c> unverified · <d> hold**`, including zeros, and one line per rule in document order: `- **<Verdict> · <Status>:** <rule> — <evidence>; guarded by <guard>; settings: <depends>`. Finding IDs appear with the evidence. A pre-existing violation adds ` (already broken before this change)` after the rule text. When the list is empty, the explanation replaces the counts and bullets.
- `## Risk`: `- **High|Medium|Low:** <title> (<rule IDs>) — <action>` for each risk, with IDs when present. An empty list gets a sentence saying no risk is listed.
- `## Verification`: a QA count and status row (or `- QA → no QA report (no result)`), then bullets of the form ``- `<check>` → <result> (<status>)``. Names and results always come from `verification.checks` without translation. A not-checked note appears when supplied.
- `## How to revert`: numbered steps from the English prose source.

## The helper scripts

In Claude Code run `python3 ${CLAUDE_PLUGIN_ROOT}/skills/overview-format/scripts/<script> <subcommand> …`, without quotes around the script path. In OMP, run `realpath skill://code-review:overview-format/scripts/<script>` with Bash, then `python3 '<resolved path>' <subcommand> …`. Run from the repository root; `--repo` defaults to the top-level directory found from the current directory. The helpers use Python 3.9+ and the standard library.

### `overview.py scope [--repo DIR] [--range WORD] [--plan PATH]... [--review PATH|none] [--qa PATH|none]`

- **Base and inputs.** An explicit `<rev>..HEAD` resolves `<rev>`; `<rev>...HEAD` uses its merge base with HEAD. An invalid or unresolved range sets `range_note` and uses the default merge base (`origin/HEAD`, then `main`, then `master`). Explicit accepted inputs take precedence over discovery from commit trailers and artifact paths. `inputs.plans` supplies `path`, `title`, `intro`, `tasks`; `inputs.review` supplies `path`, `findings`, `checks`; `inputs.qa` supplies `path`, `summary`, `findings`. `inputs.errors` lists rejected inputs, such as a path outside the repository or through a symlink.
- **Files and tests.** The helper uses the same pinned diff options as `overview_json.py`: `-M`, Myers, the indent heuristic, zero inter-hunk context, no external diff or text conversion, and rename limit 1,000. It uses three lines of hunk context for the patch. It adds supported untracked text as additions and excludes entries whose paths are all under `docs/plans/`, `docs/reviews/`, `docs/testing/` or `docs/superpowers/`. `files[]` has `path`, `old_path`, `status`, `added`, `deleted`, `area` and `hunks: {"old": [[start, end], …], "new": [[start, end], …]}`. A nonempty supported untracked file has one `new` range covering its lines. `tests_added` lists up to 100 unique test names from additions under the same pinned patch options and from untracked test files.
- **Result.** Exit 0 supplies full `base` and `head`, `base_short`, `head_short`, `base_source`, `range_note`, `branch`, `slug`, `date`, `repository`, `task`, `files`, `totals`, `areas`, `excluded_artifacts`, `uncommitted`, `mode`, `inputs`, `commits`, `commits_truncated`, `tests_added` and `json_unavailable`. The `uncommitted` list is sorted and deduplicated and includes both paths of a rename, excluding artifact paths. `commits` gives up to 200 scoped commits with `full_sha`, `sha` (first seven characters), `subject`, and first plan and task trailers as `plan` and `task`. The slug uses up to 60 lowercase ASCII letters, digits and hyphens. `repository` is the normalized `origin` owner/name or the `local/` fallback. `task` is a ticket ID from the plan title or branch, or `null`.
- **Unavailable documents.** An empty diff before filtering gives exit 3 with `empty`, `base` and `base_short`; an invocation error gives exit 2 with `error`. On exit 0, `json_unavailable` is `null` or one of these reasons. Stop for any non-null reason:
  - `only review artifacts changed`
  - `more than 1000 uncommitted paths`
  - `an uncommitted path breaks the Overview JSON v1 path rules`
  - `no changed path satisfies the Overview JSON v1 path rules`
  - `the repository identifier breaks the Overview JSON v1 rules`

### `overview.py paths [--repo DIR] --slug SLUG [--date YYYY-MM-DD]`

`SLUG` must match `^[a-z0-9][a-z0-9-]{0,59}$`. The helper creates `docs/reviews/overviews/` and its `.gitignore` if missing. An existing `.gitignore` must match the generated catch-all byte for byte, including the final newline:

```gitignore
# Created by /code-review:overview: change overviews stay local and are never committed.
*
```

The helper chooses `<YYYY-MM-DD>-<slug>`, adding `-2`, `-3`, … if a JSON reservation, HTML, PR or matching `<stem>-F*.*` already exists. It checks Git ignores the destinations, then atomically reserves the stem by creating an empty `<stem>-overview.json`. It does not create HTML, PR or figure files. It returns `dir`, `json`, `html`, `pr`, and `figures` (relative `<stem>-` prefix), the corresponding `json_abs`, `html_abs`, `pr_abs`, `figures_abs`, and absolute `schema` and `example` paths. On error it returns exit 2 with `{"error": "…"}` and does not reserve a stem.

### `overview_render.py figure [--repo DIR] JSON ID SOURCE`

Copies an existing repository-relative source image (PNG, JPEG, GIF or WebP, up to 5 MiB) into the set as `<figures><ID>.<ext>`. The helper rejects unsafe source paths and checks the actual destination is Git-ignored before replacing anything. On success it prints `figure: <relative path>`. For shell use, pass `SOURCE` only when it matches `^[A-Za-z0-9._/-]+$`. Never copy a screenshot directly.

### `overview_render.py render [--repo DIR] JSON`

Accepts a set allocated by `paths`. Existing members must be regular files, not symlinks, and all member paths must be Git-ignored. After those checks, it removes old HTML and PR outputs, validates the JSON and reads the set's figures. It uses the diff from that validation for the render, without looking up the working-tree diff again. If successful, it writes both outputs, prints `rendered: <html> <pr>` and exits 0. Figure, JSON or render-rule problems exit 1 without writing new outputs. Invocation and read errors exit 2 with `error:`.

### `overview_render.py check [--repo DIR] [--final] JSON`

Validates the current JSON and figures again and compares the HTML and PR to a fresh render byte for byte. It also checks the rendered content:

- **HTML.** Requires the template CSP first in `<head>`, the declared language and mode, the expected section IDs in order, and a lead with four fact tiles. The content sections need answers; `full` needs the comparison table. Rules need verdicts, origin for violations, IDs and evidence; risks must name the applicable rules. Figures need captions and an SVG or an image with alt text as appropriate. Inline terms need one definition each, not a glossary. Unresolved placeholders, scripts, event handlers and external resources are rejected.
- **PR.** Requires five nonempty sections in order and the verdict and status at the start of each rule bullet. The verdict totals must agree across JSON, HTML and PR. HTML, images, tables, task lists, Mermaid blocks and unresolved placeholders are rejected. Placeholder-shaped text inside inline code is literal.
- **Credentials.** The validator screens decoded JSON values for known token formats, credential-like assignments and passwords in URLs. Candidates come from added lines of the cited committed diff or, for `local`, the working-tree diff and supported untracked text. The check looks for those same candidates and private-key markers in HTML, PR and all SVG set members. Diagnostics mask candidate values.

`problem:` lines mean exit 1. No problems means exit 0 with `check: ok`, even when `warning:` lines are present. Warnings cover unsupported HTML label languages, unknown JSON fields and readability: prose sentences over 30 words, answers over two sentences, leads over 60 words, rule text over 25 words or definitions over 20 words. The prose checks skip code, details, SVGs and sources.

With `--final`, the same ownership checks as `render` apply before any member is read or changed. If there are problems, the helper removes the JSON, HTML, PR and all figure members of that stem and prints `deleted: …`. Exit 2 with `error:` means there is no check result. Always use a fresh render and check after source edits. These checks do not prove facts, catch all secrets or establish visual readability.

### `overview_json.py validate [--repo DIR] JSON`

Checks file size, JSON syntax, version, schema, IDs and references, consistency, Git evidence and credentials. `render` and `check` use the same validator. Exit 0 means valid (warnings may remain), exit 1 means invalid, and exit 2 means validation could not complete.

### `text HTML`

Prints the outline for the outside reader. It omits `style` and `svg` contents and replaces each `figure.diagram`, `figure.mockup` and `figure.shot` with `[diagram]`, `[mockup]` or `[screenshot]` followed by its figcaption text. Headings `h1`, `h2` and `h3` become `# `, `## ` and `### `; list items become `- `; table cells are separated by ` | `; definition pairs become `<dt>: <dd>`; an inline term becomes `<term> [<definition>]`, so the reader sees each definition where a person would hover. A `<details>` summary begins `▸ ` and is followed by the contents. Whitespace is collapsed and paragraphs are separated by blank lines. Exit 0 on success; `error: …` and exit 2 on read error.

### `serve [--repo DIR] [--ttl SECONDS]`

The helper serves only the selected Git repository's existing `docs/reviews/overviews/` directory. No part of that path below the repository root may be a symlink. The TTL defaults to 600 seconds and must be 1–3600. The helper binds `ThreadingHTTPServer` to `127.0.0.1:0` with no request logs and a 404 instead of directory listings. It forks a child that starts a session, redirects descriptors 0, 1 and 2 to `/dev/null`, signals readiness with one byte and serves until the TTL expires. The parent waits for that byte, prints `{"url": "http://127.0.0.1:<port>/", "pid": <child pid>, "browser_output": {"dir": ".playwright-mcp", "ignored": <bool>}}` and exits 0. If the server cannot start, including on systems without `os.fork`, it prints `{"error": "..."}` and exits 2.

Requests must send exactly one `Host` header set to `127.0.0.1:<port>` or `localhost:<port>`, using the actual preview port. Other requests receive a 404 before the server looks up an artifact.

Before it starts the server, the helper keeps Playwright MCP's output out of git. Playwright MCP saves screenshots and page snapshots in `.playwright-mcp/` of its working directory. When git does not already ignore that directory, the helper creates it if needed and writes a `.gitignore` with `*` into it, as `paths` does for `docs/reviews/overviews/`. Files git already tracks there stay tracked. It never writes into a `.playwright-mcp/` that already has a `.gitignore` or is a symlink. `browser_output.ignored` reports whether git ignores files written there.

## The outside reader

Use the Claude Code Task tool with `subagent_type: "code-review:overview-reader"` in the foreground. In OMP, call `task` with `agent: "code-review:overview-reader"` and use its result before you continue to rendering. Dispatch a fresh reader. Send only this prompt, without the diff, plan, report contents, or your interpretation of the change:

```text
Task title: <title>
Feature description: <description, at most 1200 characters>
--- artifact text ---
<overview.py text output>
--- end of artifact text ---
```

Use `inputs.plans[0].title` for the title if available. Otherwise use the first user description line after removing the range word and lines starting with `Plan:`, `Review report:`, `QA report:`, `QA:`, `Verification:` or `Review fixes:`. If there is no such title, use the branch name. For the feature description, use `inputs.plans[0].intro`, otherwise the remainder of the user description, otherwise the first scoped commit subject. Limit it to 1200 characters. Use the outline from `text '<html>'` without silently dropping sections. The reader reads no files and runs no tools. Expect this exact response format:

```text
## Retelling
<3–5 sentences: what changes and why, in your own words>
## Rules
- <rule in your own words> — <new|changed|weakened|removed|kept>; <violated|at risk|unverified|holds>
## Settings
- <setting = value> — <what it does to which rule>
## Unclear
- "<exact quote, at most 20 words>" — <unknown term | ambiguous | contradicts <quote> | missing step>
## Verdict
Reader verdict: clear | unclear (<n>)
```

If there are no unclear passages, `## Unclear` has only `- none`, and the verdict is `clear`. Otherwise the verdict is `unclear (<n>)`, where `<n>` counts its bullets. The reader gives advisory feedback on comprehensibility; it has no independent way to check facts. Compare its `Retelling`, `Rules` and `Settings` with the scope, diff and reports. Also compare the reader's rule verdicts with the cards. A discrepancy means the passage needs rewriting. For each bullet in `Unclear`, rewrite the passage in the JSON or define the term in `terms`. Make one round of reader-driven edits, then run `render` and `check` using the command's check rules; do not send the edited overview back for another reading.

If the outline cannot be read, the subagent tool is unavailable (for example, the command is itself running in a subagent), or the agent errors, use `Reader: not run (<reason>)`. If the agent replies with no `## Verdict` block, make one retry of the original request, adding exactly `Your reply had no ## Verdict section. Answer in the exact format.` If the retry still has no verdict, use `Reader: not run (no verdict)`.

## Render check

Only open the generated HTML after a successful `check`. Use the browser's layout values, screenshots and console errors to judge rendering. These observations cover the chosen viewport and themes, not other viewports or the project's behavior.

**Claude Code:** Run `serve` from the repository root and use the returned `url`. Leave `filename` unset in `browser_take_screenshot`: Playwright MCP then saves into `.playwright-mcp/`, which `serve` keeps out of git, and refuses paths outside the repository. If `browser_output.ignored` is `false`, say in the report that the render check's files in `.playwright-mcp/` are not ignored by git. Call `browser_resize(width: 1280, height: 800)` and `browser_navigate(url: <url><html filename>)`. Call `browser_emulate_media(colorScheme: "light")`, `browser_evaluate(function: LAYOUT_CHECK)` and `browser_take_screenshot()`. Repeat with `browser_emulate_media(colorScheme: "dark")`, then take a screenshot of each `figure` using `browser_take_screenshot(target: <selector>)` with a distinct selector for each, such as `#what figure`. Call `browser_console_messages(level: "error")`. At the end, reset `browser_emulate_media(colorScheme: null)` if available. The server stops on its own after the TTL.

**OMP:** Use a JavaScript cell in `eval`. Open `const tab = await browser.open({ name: "overview", url: "file://" + encodeURI("<html_abs>"), app: "own", viewport: { width: 1280, height: 800 } })`, inserting `paths.html_abs` as string data. Run `await tab.emulate({ colorScheme: "light" })`, `await tab.evaluate(LAYOUT_CHECK)` and `await tab.screenshot()`. Repeat with `await tab.emulate({ colorScheme: "dark" })`, then capture each `figure` using `await tab.screenshot({ selector: <selector> })` with a distinct selector for each, such as `"#what figure"`. Inspect `(await tab.errors()).entries`. Use `await tab.close()` when done.

Use the following function as `LAYOUT_CHECK`:

```js
() => {
  window.scrollTo(0, 0);
  const labels = [];
  document.querySelectorAll("svg").forEach((s, i) => {
    const shapes = [...s.querySelectorAll("rect, polygon")].filter(r => !r.classList.contains("group") && !r.classList.contains("lane")).map(r => r.getBBox());
    s.querySelectorAll("text").forEach(t => {
      const b = t.getBBox(), cx = b.x + 2, cy = b.y + b.height / 2;
      const box = shapes.filter(r => cx >= r.x && cx <= r.x + r.width && cy >= r.y && cy <= r.y + r.height)
                        .sort((a, c) => a.width * a.height - c.width * c.height)[0];
      if (box && (b.x + b.width > box.x + box.width - 4 || b.x < box.x + 2)) labels.push(`figure ${i + 1}: ${t.textContent}`);
    });
  });
  const summary = document.getElementById("summary");
  return {
    labels,
    summaryFits: !!summary && summary.getBoundingClientRect().bottom <= window.innerHeight,
    horizontalOverflow: document.documentElement.scrollWidth > window.innerWidth,
  };
}
```

Look for labels crossing an edge, illegible text and elements that disappear in either theme. For every screenshot figure, verify that the embedded image loaded with nonzero natural width and height. Fix issues in the JSON or figure files, including console errors, labels returned by `LAYOUT_CHECK`, `summaryFits: false` and `horizontalOverflow: true`. Never edit the generated HTML. Run `render` and `check` again using the command's check rules. Reload the same page and repeat the render check once. If `check` rejects the artifacts after correction, use the command's failure result rather than reporting them as created.

- `Render: checked (light and dark)` if both themes were checked and no issue remains.
- `Render: partially checked (<reason>)` if anything remains or could not be checked. For example, use `Render: partially checked (light only: no color-scheme emulation)` when only light can be checked because the browser lacks color-scheme emulation.
- `Render: not checked (<reason>)` if the browser or server was unavailable or navigation failed.

An unavailable browser never stops the command. Do not say that an unchecked theme passed.
