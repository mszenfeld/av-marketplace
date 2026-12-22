# Overview JSON v1

## Status and files

Overview JSON is the exchange format for tools that read a change overview, such as Pantheon and PR integrations. This document defines `schemaVersion` 1. `/code-review:overview` writes `<stem>-overview.json` and renders the HTML and Markdown PR section from it.

- [JSON Schema](../../../plugins/code-review/skills/overview-format/overview-v1.schema.json) — document shape, field types and limits.
- [Reference validator](../../../plugins/code-review/skills/overview-format/scripts/overview_json.py) — checks a document against the schema and the repository diff.
- [Renderer](../../../plugins/code-review/skills/overview-format/scripts/overview_render.py) — copies screenshots into the set, renders HTML and PR Markdown, and checks both outputs against the document.
- [Conformance suite](../../../plugins/code-review/tests/fixtures/overview-v1/) — a reproducible repository, sample documents and expected diagnostics.

## Which code a document describes

- **Repository.** Remove the trailing `.git` from the `origin` remote URL, then take its last two path segments, yielding `<owner>/<name>`. If the second-to-last segment is `_git`, take the segment before `_git` instead: `https://dev.azure.com/<org>/<project>/_git/<repo>` yields `<project>/<repo>`. Percent-decode each selected segment, then replace each run of characters outside `[A-Za-z0-9_.-]` with `-` (for example, `My%20Repo` becomes `My-Repo`). Without `origin`, use `local/<name>`: take the checkout's root directory name, replace each run of characters outside `[A-Za-z0-9_.-]` with `-`, then keep at most 194 characters. The `local/` prefix brings the total limit to 200 characters. The validator checks the field's format; it does not derive or compare repository identities.
- **Task.** Look for a ticket ID (`[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*`) at the start of the plan title, followed by a colon, whitespace or the end of the title. Otherwise, look immediately after the branch's `type/` prefix, followed by a hyphen and a word character or the end of the branch name. Uppercase the match, or use `null` if there is no match or it exceeds 64 characters.
- **Revision.** `revision.base` is the full SHA of the commit the diff starts from. It comes from the merge base or an explicit range. `revision.head` is the full SHA of `HEAD` when the document was produced. Use lowercase hexadecimal: 40 or 64 characters. An explicit `<rev>..HEAD` compares two trees, so `base` need not be an ancestor of `head`.
- **Local work.** Set `revision.state` to `local` if and only if there are uncommitted changes in scope, and to `committed` otherwise. `revision.uncommitted` lists the sorted, deduplicated paths from `git status --porcelain=v1 -z --untracked-files=all`, including both paths of a rename. Exclude paths under `docs/plans/`, `docs/reviews/`, `docs/testing/` and `docs/superpowers/`. A `committed` document has an empty list.

A local scope has no v1 document if its complete `revision.uncommitted` list exceeds 1,000 entries or contains a path that fails the v1 path rules (for example, a name with a tab or backslash). A scope with only review artifacts, no changed path that meets the v1 path rules, or a repository identifier that fails the schema also cannot produce a v1 document. In these cases `/code-review:overview` reports `Overview: not created (<reason>)` and creates no overview. Do not omit or rewrite uncommitted paths or label local work `committed`.

For a PR with head H and base B (the merge base of the target branch and H), apply the first matching rule:

| Condition | Display |
|---|---|
| `repository` differs, ignoring case | This document is for another repository. Do not display it. |
| `revision.state` is `local` | Do not attach it to the PR as a description of its committed head. A local tool may display it with a local-work label and no PR code links. |
| `head` is H and `base` is B | Display the current overview with code links. |
| `head` is H and `base` differs from B | Display the content with the base it describes. Disable code links: it describes a different diff. |
| `head` is an ancestor of H | Display it with an older-revision label and no code links. |
| None of the above | This document is for another revision. Do not display it. |

## Document fields

Every string value is untrusted plain text. Consumers must display it as literal text, even after validation succeeds. Escape it for the output context, or use a text-only rendering API. Do not interpret strings as Markdown or HTML, turn URL-like text into links, or use string values to load resources. The reference renderer collapses whitespace in prose but preserves significant whitespace in literals such as paths, identifiers, `verification.checks[].check` and `verification.checks[].result`.

Where the PR display rules permit code links, build them from the consumer's trusted repository URL and the structured revision and location fields. Percent-encode each repository-relative path segment separately, leaving `/` as the separator. For example, `src/report #1.py` becomes `src/report%20%231.py`.

Requirements for an object's fields apply when that object is present. `full` fields are optional in `short`. A required nullable field still needs a key; use `null` when the value is absent. See [Limits](#limits) for lengths and counts.

| Object | Always required | Required in `full` | Conditional | Optional |
|---|---|---|---|---|
| Root | `schemaVersion` (integer `1`), `language` (`^[a-z]{2,3}(-[A-Z]{2})?$`), `mode` (`short`, `full`), `task` (ticket ID or `null`), `repository` (`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`), `revision`, `date` (`YYYY-MM-DD`), `title`, `summary`, `topics`, `rules`, `policies`, `changes`, `verification`, `risks`, `rollback`, `sources` | `beforeAfter`, `beforeMerge` | `rulesNone` if `rules` is empty; `policiesNone` if `policies` is empty | `tests`, `figures`, `terms`, `pullRequest`, `generator` |
| `revision` | `base`, `head`, `state` (`committed`, `local`), `uncommitted` | — | `uncommitted` is empty for `committed`, nonempty for `local` | `branch` |
| `summary` | `role` (`feature`, `fix`, `part-of-fix`, `enabler`, `follow-up`, `maintenance`, `not-established`), `lead`, `risk` (`high`, `medium`, `low`, `none`) | `goal`, `impact` | `roleNote` if `role` is `not-established` | — |
| `beforeAfter[]` | `situation`, `before`, `after` | — | — | — |
| `topics[]` | `id`, `title`, `ruleIds`, `locations` | — | — | `question` |
| `rules[]` | `id`, `status` (`new`, `changed`, `weakened`, `removed`, `kept`), `verdict` (`violated`, `at-risk`, `unverified`, `holds`), `text`, `evidence`, `guard`, `depends` | — | `origin` (`change`, `pre-existing`, `unknown`) if `verdict` is `violated` | `before`, `findingIds`, `locations` |
| `policies[]` | `key`, `value` (string, even for numeric settings), `where`, `isDefault` (boolean), `effects` | — | — | — |
| `policies[].effects[]` | `ruleId`, `effect` (`holds`, `weaker`, `off`, `changes`, `unknown`) | — | `note` if `effect` is `weaker`, `off`, `changes` or `unknown` | — |
| `changes[]` | `id`, `title`, `description`, `audience`, `topicIds`, `paths` | — | — | — |
| `tests[]` | `id`, `name`, `ruleIds`, `locations` | — | — | — |
| `verification` | `summary`, `qa`, `checks` | — | — | `notChecked` |
| `verification.qa` | `report` (path or `null`), `total`, `passed`, `failed`, `noResult` | — | — | — |
| `verification.checks[]` | `id`, `check`, `proves`, `ruleIds`, `result`, `status` (`pass`, `fail`, `partial`, `no-result`) | — | — | `testIds`, `findingIds`, `locations` |
| `risks[]` | `id`, `level` (`high`, `medium`, `low`), `title`, `description`, `action`, `ruleIds` | — | — | — |
| `rollback` | `steps` | — | — | `summary` |
| `sources` | `plans`, `review` (path or `null`), `qaReport` (path or `null`), `commits` | — | — | `qaPlan` (path or `null`), `commitsTruncated` (boolean) |
| `sources.commits[]` | `sha` (full commit SHA), `subject` | — | — | — |
| `figures[]` | `id`, `kind` (`diagram`, `mockup`, `screenshot`), `section` (`what`, `changes`), `caption`, `alt` | — | — | `topicIds` |
| `terms[]` | `term`, `definition` | — | — | `forms` (array of spellings or inflections) |
| `pullRequest` | `summary`, `rules`, `risks`, `rollback` (array of steps, same length as `rollback.steps`) | — | `rulesNone` if `rules` at the root is empty; `notChecked` if `verification.notChecked` is present | — |
| `pullRequest.rules[]` | `ruleId`, `text`, `evidence`, `guard`, `depends` | — | — | — |
| `pullRequest.risks[]` | `riskId`, `title`, `action` | — | — | — |
| `generator` | `name`, `version` | — | — | — |
| `locations[]` | `path`, `side` (`old`, `new`), `start`, `end`, `role` (`implementation`, `test`, `config`, `docs`, `caller`), `label` | — | — | — |

Conditional fields may also appear when their condition does not hold. Paths are relative to the repository root and use `/` separators. They have no empty, `.` or `..` segments, backslashes, ASCII control characters or trailing slash.

`terms` defines text used in the overview. The reference HTML renders the first use of a defined term (or one of its `forms`) in each section's eligible prose with an inline definition. `pullRequest` supplies English prose only. It has no layer for checks: the PR repeats the shared `verification.checks[].check` and `.result` literally, so a translation cannot change the command or its outcome.

| HTML section | JSON fields |
|---|---|
| `summary` | `title`, `task`, `date`, `revision`, `summary.lead`, `summary.role`, `summary.roleNote`, `summary.risk`, rule and verification totals |
| `toc` | `mode` (`full` only) |
| `why` | `summary.goal` |
| `what` | `summary.impact`, `beforeAfter`, figures for `what` |
| `rules` | `rules`, `rulesNone` |
| `policies` | `policies`, `policiesNone` |
| `changes` | `changes`, `topics`, figures for `changes`, scoped diff statistics |
| `evidence` | `verification`, `tests` |
| `risks` | `risks` |
| `undo` | `rollback` |
| `before-merge` | `beforeMerge` |
| `sources` | `sources`, JSON filename |

## The diff map

A topic links a reader's question or a behavior to one or more locations in the diff. Each location names a `path`, its `side`, an inclusive 1-based line range (`start`–`end`), a `role` and a short `label`. Roles tell the reader what to expect at the location: `implementation`, `test`, `config`, `docs` or `caller`. A file can appear in several topics; a document need not give every changed file a topic.

`old` means the tree at `base`. `new` means the tree at `head` for `committed`, or the working tree for `local`. A deleted file has only an `old` side and an added file only a `new` side. For a rename, use the old path on `old` and the new path on `new`. An unignored untracked file in a `local` scope is an addition; for supported text, its whole `new` side is one hunk.

A location must fit within its file and overlap at least one hunk on its own side, including context lines. Partial overlap is enough. To reproduce the reference hunk boundaries, run the same command with the same options. The bracketed `<head>` is supplied only for `committed`:

```text
git -c core.quotePath=false -c diff.noprefix=false -c diff.mnemonicPrefix=false diff --no-color -U3 -M --src-prefix=a/ --dst-prefix=b/ --diff-algorithm=myers --indent-heuristic --inter-hunk-context=0 --no-ext-diff --no-textconv -l1000 <base> [<head>] --
```

The `---` and `+++` headers give the old and new paths, after decoding Git-quoted names and stripping `a/` and `b/` respectively. `/dev/null` means that side is absent. For a header `@@ -a,b +c,d @@`, the ranges are `a` through `a+b-1` on `old` and `c` through `c+d-1` on `new`. An omitted count means 1; a count of 0 contributes no range.

`DIFF_OPTIONS` is `--diff-algorithm=myers --indent-heuristic --inter-hunk-context=0 --no-ext-diff --no-textconv -l1000`. Use it for `--numstat` and `--name-status` as well as for hunks. The stats and status commands are `git -c core.quotePath=false diff -z <DIFF_OPTIONS> --numstat -M <base> [<head>] --` and the same command with `--name-status` in place of `--numstat`. `-l1000` pins the inexact rename search limit so a local `diff.renameLimit` cannot change those results.

For `local`, add the untracked files from `git ls-files -z --others --exclude-standard` to the file list. Exclude a diff entry only if all its paths are in the review artifact directories listed above. Compute `mode` from these filtered stats: at most 3 files and at most 50 added and deleted lines combined means `short`; otherwise use `full`. Each untracked text file contributes its line count as additions. A file with unavailable line counts adds to the file total but not the line total. A producer that calculates the mode from a different diff can get `mode-mismatch`.

`changes[].paths` lists files for a change, without line numbers. Each path must match an old or new path in the scoped diff, including the lone old path of a deletion. A scope with no files after filtering review artifacts has no v1 document: `changes` must contain at least one entry with at least one scoped path.

## Identifiers and references

All `id` fields share one namespace. If an ID repeats, the first is the occurrence in `topics`, `rules`, `changes`, `tests`, `verification.checks`, `risks` or `figures`, in that order and then in array order. Each later occurrence is a duplicate.

| Entry | ID pattern |
|---|---|
| Topic | `^[a-z][a-z0-9]*(-[a-z0-9]+)*$` |
| Rule | `^R[1-9][0-9]*$` |
| Change | `^C[1-9][0-9]*$` |
| Test | `^T[1-9][0-9]*$` |
| Verification check | `^E[1-9][0-9]*$` |
| Risk | `^risk-[1-9][0-9]*$` |
| Figure | `^F[1-9][0-9]*$` |
| Task (not in the ID namespace) | `^[A-Z][A-Z0-9]*-[1-9][0-9]*$` |
| External finding (not in the ID namespace) | `^[A-Z]+-[0-9]{3}$` |

- `topics[].ruleIds`, `tests[].ruleIds`, `verification.checks[].ruleIds`, `risks[].ruleIds` and `policies[].effects[].ruleId` refer to rules.
- `changes[].topicIds` and `figures[].topicIds` refer to topics.
- `verification.checks[].testIds` refers to tests.
- `pullRequest.rules[].ruleId` refers to a rule; `pullRequest.risks[].riskId` refers to a risk. Each can have only one translation entry per ID.
- `rules[].findingIds` and `verification.checks[].findingIds` cite external review or QA findings. The validator checks their format, not whether the findings exist.

A reference must resolve to an ID of the right kind. Each list of internal references can name an ID only once. The effects of one policy can likewise name a rule only once.

## No result

Display missing evidence separately from success and failure. A check with `status: "no-result"` has no outcome; `verification.qa.noResult` counts QA scenarios without outcomes. `verification.qa.total` equals `passed + failed + noResult`. A rule with verdict `unverified` has a guard but no result from it in the available evidence. Keep these third states visible and never count them as a pass or a failure.

Validator exit `2` also means no result: the validator could not complete its work. It is distinct from `0` (valid) and `1` (invalid).

## Illustrations

`figures` describes illustrations without embedding the images. Each `figures[].id` names a sibling file `<stem>-<id>.<ext>` and becomes the `id` of the rendered HTML `<figure>`. `section` is `what` or `changes`. Rendering accepts at most one `what` figure and only in `full`; the JSON validator does not check either limit. `caption`, `alt` and optional `topicIds` describe and place the illustration.

For `diagram` and `mockup`, write a UTF-8 `.svg` up to 1 MiB. Check the actual destination with `git check-ignore` before writing or replacing it. The renderer requires exactly one well-formed SVG root and uses an allowlist of passive drawing elements and attributes. It rejects XML declarations, comments, processing instructions, CDATA, `<style>`, `<foreignObject>`, scripts and nonlocal references.

For `screenshot`, `overview_render.py figure JSON ID SOURCE` copies a repository-relative PNG, JPEG, GIF or WebP of at most 5 MiB. The helper validates the source and checks Git ignores the exact destination before replacing an image. The renderer reads the set's copy (`.png`, `.jpg`, `.gif` or `.webp`), not the original. Binary images are not covered by the credential scan.

## Artifacts

A set in `docs/reviews/overviews/` consists of `<stem>-overview.json`, `<stem>-overview.html`, `<stem>-pr.md` and any `<stem>-F<n>.<ext>` figure files. `overview.py paths` starts with `<date>-<branch-slug>`, skips an occupied stem by trying `-2`, `-3`, …, and reserves the first available stem atomically by creating the empty JSON file. It creates a catch-all `.gitignore` if missing. An existing `docs/reviews/overviews/.gitignore` must match the generated catch-all byte for byte or `paths` refuses to reserve a stem. All set paths stay ignored. See [the helper scripts](../../../plugins/code-review/skills/overview-format/SKILL.md#the-helper-scripts) for the exact ignore file.

The success report keeps its automation lines. Find the JSON by replacing `-overview.html` with `-overview.json` in the path on `Overview:`. The HTML has `<meta name="overview-json-sha256">` with the SHA-256 of the exact JSON bytes. The renderer reuses the scoped diff already obtained by validation for its file statistics. `overview_render.py check` compares the outputs with a fresh render byte for byte. `check --final` first checks the set is safe to remove and deletes it if it finds problems.

The PR section is always English apart from literal evidence. Rendering requires `pullRequest` when the primary language tag is not `en`; the JSON validator does not require the field on that basis. HTML labels are English or Polish; the renderer warns and uses English labels for other languages.

## Limits

Counts are inclusive. Lengths are in characters unless the unit is bytes. A field listed as a path may also be `null` where the field table allows it.

| Document or array | Limit |
|---|---|
| Document, including whitespace | 1,048,576 bytes (1 MiB) |
| `revision.uncommitted` | 0 in `committed`; 1–1,000 in `local` |
| `beforeAfter` | 1–6 |
| `topics` | 0–50 |
| `rules` | 0–3 in `short`; 0–8 in `full` |
| `policies`; `policies[].effects` | 0–30; 1–8 |
| `changes`; `changes[].paths` | 1–20; 1–100 |
| `tests` | 0–100 |
| `verification.checks` | 0–50 |
| `risks` | 0–20 |
| `beforeMerge` | 0–15 |
| `rollback.steps` | 1–10 |
| `sources.plans`; `sources.commits` | 0–10; 0–200 |
| `figures` | 0–10 |
| `terms`; `terms[].forms` | 0–40; 0–10 |
| `pullRequest.rules`; `pullRequest.risks`; `pullRequest.rollback` | 0–8; 0–20; 1–10 |
| `topics[].locations`, `tests[].locations` | 1–20 each |
| `rules[].locations`, `verification.checks[].locations` | 0–20 each |
| Each `ruleIds`, `topicIds`, `testIds` or `findingIds` array | 0–50 |

| String or numeric field | Limit |
|---|---|
| Repository-relative paths | 1–1,024 characters |
| Full commit SHAs | 40 or 64 lowercase hex characters |
| `language`; `date` | 2, 3, 5 or 6 characters; 10 characters, respectively, in the formats above |
| `task`, topic IDs and references | At most 64 characters each |
| Rule, change, test, check, risk and figure IDs and their references | At most 16 characters each |
| External finding IDs | No separate length limit; must match the pattern above |
| `repository`; root `title` | At most 200; 1–200 characters |
| `revision.branch` | 1–255 characters |
| `summary.lead`; `summary.roleNote`; `summary.goal`, `summary.impact` | 1–600; 1–300; 1–1,000 characters |
| `beforeAfter[].situation`, `beforeAfter[].before`, `beforeAfter[].after` | 1–300 characters each |
| `topics[].title`, `changes[].title`; `topics[].question` | 1–120; 1–300 characters |
| `rules[].text`; `rules[].evidence`; `rules[].guard`; `rules[].depends`; `rules[].before` | 1–400; 1–2,000; 1–600; 1–300; 1–1,000 characters |
| `rulesNone`, `policiesNone` | 1–600 characters each |
| `policies[].key`, `policies[].value`; `policies[].where`; `policies[].effects[].note` | 1–200; 1–300; 1–400 characters |
| `changes[].description`; `changes[].audience`; `tests[].name` | 1–1,000; 1–300; 1–300 characters |
| `verification.summary`, `verification.notChecked` | 1–1,000 characters each |
| `verification.checks[].check`; `verification.checks[].proves`, `verification.checks[].result` | 1–300; 1–600 characters |
| `risks[].title`; `risks[].description`; `risks[].action` | 1–160; 1–1,000; 1–600 characters |
| `beforeMerge[]`; `rollback.summary`, `rollback.steps[]` | 1–400; 1–600 characters |
| `sources.commits[].subject`; `figures[].caption`, `figures[].alt` | 1–300 characters each |
| `terms[].term`, `terms[].forms[]`; `terms[].definition` | 1–80; 1–300 characters |
| `pullRequest.summary`, `pullRequest.notChecked`; `pullRequest.rulesNone`; `pullRequest.rollback[]` | 1–1,000; 1–600; 1–600 characters |
| `pullRequest.rules[].text`; `.evidence`; `.guard`; `.depends` | 1–400; 1–2,000; 1–600; 1–300 characters |
| `pullRequest.risks[].title`; `.action` | 1–160; 1–600 characters |
| `generator.name`; `generator.version` | 1–100; 1–50 characters |
| Location `label`; `start` and `end` | 1–80 characters; integers from 1 to 10,000,000 |
| QA `total`, `passed`, `failed`, `noResult` | Integers from 0 to 100,000 |

## Versions and compatibility

A v1 revision may only add optional fields. A new required field, a removed or renamed field, a new enum value, a change in meaning or a stricter limit requires `schemaVersion` 2. Consumers ignore unknown fields. The validator warns with `unknown-field` and does not reject the document for that reason. If the version is unsupported, do not interpret the JSON; show only the HTML overview.

## Validating a document

From the marketplace checkout, run:

```text
python3 plugins/code-review/skills/overview-format/scripts/overview_json.py validate [--repo DIR] DOCUMENT
```

`--repo` selects the Git working tree to check; by default the validator finds the repository from the current directory. Keep the document outside that working tree or in its git-ignored `docs/reviews/overviews/` directory. Elsewhere in scope, an unignored untracked document itself counts as a local change.

| Exit | Result |
|---|---|
| `0` | Valid. The last line is `validate: ok`, even if there were warnings. |
| `1` | Invalid. At least one problem was found; there is no `validate: ok` line. |
| `2` | No validation result. The validator prints `error: <message>` for an invocation, schema-loading, repository or read error. |

Producers must redact credentials before writing or exporting an overview. The validator catches known candidates from the scoped diff as a backstop; a passing result does not prove that the document is free of secrets.

Diagnostics go to stdout, warnings first, then problems, with one diagnostic per line:

```text
warning: <code> <pointer>: <message>
problem: <code> <pointer>: <message>
```

`<code>` is lowercase ASCII words joined by hyphens. `<pointer>` is an RFC 6901 JSON Pointer encoded as a JSON string; `""` names the root. `<message>` is a short English explanation. When it quotes a document value, the value is JSON-encoded. The validator does not print the whole document.

Validation runs in this order:

1. **Size.** Stop with `too-large` if the byte limit is exceeded.
2. **JSON.** Require a UTF-8 JSON object. Bad encoding or syntax, duplicate keys, `NaN`, infinities, a parser recursion failure or a non-object root stops validation with `invalid-json`.
3. **Version.** Stop with `unsupported-version` unless `schemaVersion` is the integer `1`. A missing field, `true` and `1.0` do not qualify.
4. **Schema.** Check types, required fields, patterns, limits and conditional requirements. Report unknown keys without inspecting their values. If there is any `schema` problem, report the schema-stage diagnostics and stop. An unsupported or unreadable bundled schema gives exit `2`.
5. **Identifiers.** Check uniqueness and reference targets. Continue even if there are problems.
6. **Consistency.** Check the QA total, and require `summary.risk` to match the highest risk level (`none` if there are no risks). A `violated` rule needs a `high` risk that names it; an `at-risk` rule needs a risk of any level that names it. When `pullRequest` is present, require coverage of every rule and risk by ID, one English rollback step per `rollback.steps` entry, `rulesNone` for an empty root rules list, and `notChecked` when `verification.notChecked` is present. Continue even if there are problems.
7. **Git.** Check the following against the selected repository:
   1. Verify both `base` and `head`, in that order, with `git rev-parse --verify --quiet <sha>^{commit}`. Exit `1`, or success with a different resolved SHA (as with an annotated tag object's SHA), means `foreign-sha` at that revision field. If either fails this check, stop the Git stage after checking both. Other Git exits give validator exit `2`.
   2. A `local` document must match the repository's current `HEAD` and its uncommitted paths (the validator sorts the document's list before comparing). Stop the Git stage at the first mismatch. A `committed` document for the current `HEAD` with uncommitted changes in scope gets `local-as-committed`, but the Git checks continue against the committed trees. A `committed` document may refer to a head other than the current checkout's `HEAD`.
   3. If `sources.commits` lists any commits, each SHA must appear in `git rev-list <base>..<head>`. Continue after a mismatch.
   4. Compute the scoped diff and compare its mode with `mode`, then check each `changes[].paths` entry against the diff. Continue after a mismatch.
   5. If there are locations, compute hunks and check locations in `topics`, `rules`, `tests` and `verification.checks`, in that order. Report only the first problem per location: wrong side or missing path, reversed line range, unsupported text, end past the file, or no hunk overlap.
8. **Credentials.** Check all decoded string values, including strings in arrays and unknown fields. Report one `secret` problem per string containing a private-key marker (`PRIVATE KEY-----`) or quoting a candidate credential literally. Use the shared `secrets_in_line` detector in [`overview.py`](../../../plugins/code-review/skills/overview-format/scripts/overview.py) on added lines from the scoped diff: `base` to `head` for committed documents, or `base` to the working tree plus supported untracked text files for local documents. Apply the same exclusions as the Git stage. When the Git stage cannot establish the snapshot, check for private-key markers only. `secret` messages never quote the matched text; validator diagnostics mask candidate credentials in messages and unknown field names. The renderer also collects candidates from all added lines of the cited revision and from supported untracked text files, including plans, review reports and QA reports but excluding `docs/reviews/overviews/`. It uses this wider set to mask its diagnostics and to check HTML, PR Markdown and SVGs.

For location checks, the validator inspects the Git tree entry's type and size before reading a blob as bytes. A non-blob entry, a blob over 5 MiB, or a NUL in the first 8,192 bytes makes a location unsupported (`bad-lines`). For the working-tree side, the file must be regular, at most 5 MiB, and pass the same NUL check. The validator counts LF bytes plus one for nonempty content without a final LF. It reuses line counts for repeated locations on the same side and path. An unexpected Git or file read error gives exit `2`, not `bad-lines`.

| Code | Meaning | Pointer | Cases in `cases.json` |
|---|---|---|---|
| `too-large` | Document exceeds the byte limit. | `""` | `too-large` |
| `invalid-json` | The bytes do not decode and parse to a JSON object under the v1 rules. | `""` | `truncated`, `duplicate-key`, `deep-nesting` |
| `unsupported-version` | Version is missing or is not integer `1`. | `/schemaVersion` | `unsupported-version` |
| `schema` | A v1 field or condition is invalid or a required field is missing. | The invalid value or missing field, e.g. `/pullRequest/summary` | `local-repository-fallback-raw`, `remote-repository-percent-encoded-raw`, `missing-lead`, `path-escape`, `local-unrepresentable-path`, `empty-rules-without-note`, `empty-policies-without-note`, `short-too-many-rules`, `full-missing-before-after`, `committed-with-uncommitted`, `local-without-uncommitted`, `violated-without-origin`, `policy-without-note`, `role-without-note`, `pull-request-missing-summary` |
| `duplicate-id` | An ID or an internal reference repeats. | The repeated `id` or reference, e.g. `/pullRequest/rules/<i>/ruleId` | `duplicate-id`, `pull-request-duplicate-rule` |
| `unknown-id` | The reference does not name an entry of the required kind. | The reference, e.g. `/pullRequest/risks/<i>/riskId` | `unknown-id`, `pull-request-unknown-risk` |
| `inconsistent` | QA counts, summary risk, rule-linked risks or English PR coverage disagree. | `/verification/qa/total`, `/summary/risk`, `/rules/<i>`, or `/pullRequest/rules`, `/pullRequest/risks`, `/pullRequest/rollback`, `/pullRequest/rulesNone`, `/pullRequest/notChecked` | `qa-count`, `risk-mismatch`, `pull-request-missing-rule`, `pull-request-unknown-risk`, `pull-request-rollback-count`, `pull-request-missing-rules-none`, `pull-request-missing-not-checked` |
| `foreign-sha` | A revision is not a full SHA of a commit in the repository, or a source commit is outside the revision range. | `/revision/base`, `/revision/head` or `/sources/commits/<i>/sha` | `foreign-head`, `commit-outside-range`, `annotated-tag-is-not-a-commit-sha` |
| `local-as-committed` | The document claims the current `HEAD` is committed-only, but there are uncommitted changes in scope. | `/revision/state` | `local-as-committed` |
| `stale-local` | A local document's head or uncommitted paths do not match checkout state. | `/revision/head` or `/revision/uncommitted` | `stale-local`, `local-omits-unrepresentable-path` |
| `mode-mismatch` | `mode` does not match the scoped diff totals. | `/mode` | `mode-mismatch` |
| `path-not-in-diff` | A referenced path does not appear in the scoped diff. | The location's `path` or the `changes[].paths` item | `path-not-in-diff`, `artifact-only-diff` |
| `wrong-side` | The location's path appears only on the opposite side. | The location's `side` | `deleted-file-new-side`, `renamed-file-old-side` |
| `bad-lines` | The range is reversed, unsupported, beyond the file or outside its hunks. | The location object | `lines-past-end`, `lines-outside-hunk`, `lines-outside-hunk-with-low-rename-limit` |
| `secret` | A string contains a private-key marker or a candidate credential from the scoped diff. | The affected string | `local-quotes-secrets` |
| `unknown-field` (warning) | The schema does not define the field. | The unknown field, e.g. `/pullRequest/checks` | `future-field`, `pull-request-with-checks` |

## Conformance suite

The suite is portable test data. [`repo.json`](../../../plugins/code-review/tests/fixtures/overview-v1/repo.json) describes the Git repository; [`cases.json`](../../../plugins/code-review/tests/fixtures/overview-v1/cases.json) defines the cases. The [reference runner](../../../plugins/code-review/tests/test_overview_json.py) exercises the CLI.

**Build the repository.** `repo.json` has `objectFormat`, `branch`, `origin`, `author` (`name`, `email`) and an ordered `commits` array. Each commit has `id`, `date`, `message`, `write` (path to contents), `delete` (paths) and the expected `sha`.

1. Start with a copy of the environment without any inherited `GIT_*` variables. For both repository setup and validation subprocesses, set `HOME` and `XDG_CONFIG_HOME` to separate empty directories outside the fixture repositories. Set `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1` and `GIT_ATTR_NOSYSTEM=1`. Set `GIT_AUTHOR_NAME` and `GIT_COMMITTER_NAME` to `author.name`, and `GIT_AUTHOR_EMAIL` and `GIT_COMMITTER_EMAIL` to `author.email`.
2. From the build directory, run `git init -q -b <branch> --object-format=<objectFormat> <dir>` and `git remote add origin <origin>`. Check that `git rev-parse --show-toplevel` resolves to the build directory before staging anything. Run Git with that directory as its working directory.
3. For each commit in order, delete the listed paths and write each `write` value as exact UTF-8 bytes, creating parent directories. Run `git add --all`, then `git commit -q -m <message>` with both `GIT_AUTHOR_DATE` and `GIT_COMMITTER_DATE` set to the specified `date`. Check that `git rev-parse HEAD` matches `sha`.

**Run the cases.** `cases.json` has `schemaVersion: 1` and a `cases` array. Each entry has a `name`, exactly one of `document` (a suite-relative `documents/` path) or `nestedArrays` (a count), and `expect`. `expect` has `valid` (boolean), `problems` and `warnings` (arrays of `{code, pointer}` pairs, with pointers stored as strings) and can include `absentFromOutput` (strings that must not appear on stdout or stderr). The remaining fields are optional.

1. Copy the complete fixture repository for each case, preserving symlinks. Apply any `gitConfig` key/value pairs with `git config <key> <value>` in that copy, then apply `worktree.delete` and `worktree.write` as for fixture commits.
2. If present, `gitCommit` (`date`, `message`, `sha`) stages all changes and commits them with the fixture identity and the specified date and message. Check the resulting `HEAD` against `sha`. Next, if present, `gitTag` (`name`, `date`, `message`, `sha`) creates an annotated tag at `HEAD` with `git tag -a -m <message> <name>`, using the fixture committer and the supplied date. Check `git rev-parse <name>` against the tag-object `sha`.
3. For `nestedArrays: N`, write N ASCII `[` bytes followed by N ASCII `]` bytes. Otherwise read `document` as bytes. If `patch` is present, parse the document, apply the RFC 6902 `add`, `remove` and `replace` operations in order, and serialize as UTF-8 with two-space indentation and no ASCII-only escaping. Patch paths are JSON Pointers; a final `-` appends to an array on `add`. With no patch, keep the input bytes as they are. If `padTo` is present, require it to exceed the current size and append ASCII spaces to reach that byte length.
4. Write the document outside the case's repository and run `validate --repo <copy> <document>` with the isolated environment above. Check the validity result and read each diagnostic's level, code and decoded pointer. Expect `validate: ok` only as the last line of a valid result.

A v1-conforming validator gives the same validity result and reports every expected code at the expected level. Pointers help diagnose differences. The reference runner checks the exact sets of `(code, pointer)` pairs for both problems and warnings. Write integer fields without a fractional part; the reference validator rejects `1.0` as an integer.
