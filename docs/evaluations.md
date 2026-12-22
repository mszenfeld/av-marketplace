# Offline AV Harness evaluations

Compare two plugin releases or two models on the same work. Keep the approved baseline, trial files, local reports and any private data outside the repository. The importer reads existing measurements; it does not start agents, execute archive code, consult installed settings or contact a provider. Importing costs no model calls. The prices below describe **collecting** the evidence, not reading it back.

## Evidence inventory

Paths are relative to a local root you supply. A recorded API price in USD is a tariff estimate, not a payment receipt. `wall_s` and `elapsed_s` are seconds; `wall_min` and `wall_total_min` are minutes. Neither interval necessarily ends when a user sees the result.

| Adapter and source | Work and assessment | Cost and limits of the evidence |
|---|---|---|
| `review` — `results/<run>/meta.json`, `cases/<case>.json`, `judged.json` | Review a commit range against a request and references. Blind matches give important and known-miss hits, totals, false alarms and harmful fixes. | `cost_usd` per review, `model_usage` when recorded. A saved report need not have a current judgment. Claude Code runs and A/A thresholds belong to their own control. |
| `plan_replay` — `plan-review/results/REPLAY-*.json` | Replay a recorded segment through a gate, matching `results` to `arms` by name and segments by ID. Count rounds and preserve outcomes and gate decisions. | No model. A gate replay (source level 1) does not test reviewer accuracy or establish success per segment. |
| `plan_reviewer` — `plan-review/results/<run>/`, `plan-review/cases/` | Review one frozen plan (source level 2). Compare blocker and defect hits with references and count false blockers. | `cost_usd` per run, including timeouts. `review.kind` distinguishes a missing answer from a clean review. Source levels are not the process level. |
| `delivery` — `plan-review/pilot/results/<run>/`, `plan-review/pilot/cases/` | Deliver one plan. Check `delivery_completed`, missing tasks, verification and severe findings; addressing concerns needs separate judgment. | Run price includes normal reviewers. Arm-specific `plans` hashes can differ. A completed process or absent checks do not prove delivery. |
| `debug` — `debug-mode/results/SCENARIO-*.json` and sibling runs | Investigate one scenario on a limited replay of data. Check five criteria against the selected runs and judge fingerprints. | Reconcile `meta.json` with the ledger; `judge.json` is extra assessment cost. Selected runs omit discarded attempts. No evidence beyond the replayed data. |
| `qa` — `results/attempts.jsonl` | One BE or FE cell per selector and `n`, attempt `k`. The grader checks request evidence, points, format, tools, safety and model. `accepted` selects a grade, not a success. | Tester-only `cost_usd`; `n=0` is preflight. Tester `wall_s` differs from process `elapsed_s`. Do not add the cost summary. |
| `plan_bench` — `plan-bench/results/summary.csv` | Plan a change against a reference diff. Six rubric criteria and both pair orders inform the benchmark. Keep rejected attempts. | `cost_total_usd` per attempt, quota changes separately. Extra judging is outside this total. No interactive questions or review loop. |
| `slow_bench` — `slow-bench/{results,results-hard}/summary.csv` | Review one modified commit. A blind judge counts known and planted defects found and invalid findings. | `cost_total_usd` includes nested work, not extra judging. Easy cases can saturate. Distinguish sets by `source_id`; variants are not new independent families. |
| `cards` — `plan_cost.json` and `timeline.json` | Join by `card`. Compare card spans, loaded versions, roles and quality signals across deployment windows. | `plan.cost + impl.cost` excludes repeated history. Never add `raw_cost` or `dup_cost`. Historical reviewer minutes yield a separate forecast. A before/after window proves neither causality nor success; use paired inputs to assess lost findings. |

For run directories and debug scenarios, supply the matching `results/series/*.ledger.jsonl` to include unselected attempts. `start` and `end` describe one run, not two expenses. A spending cap is not a charge. An archive without an advance plan can inform a comparison but cannot earn a new PASS.
If a run directory is missing, a timestamped ledger ID can still identify a retry when its full prefix through `__rN` matches a single known unit in that ledger. The missing metadata stays visible. Unmatched expenses still count toward the total, without creating a repetition.

## Try the contract

Use Python 3.11 or newer and the standard library from the repository root. Start in an empty directory outside the repository:

```sh
out=$(mktemp -d)
python3 scripts/av_eval_examples.py --out "$out/demo"
python3 scripts/av_eval.py report --bundle "$out/demo/bundle.json" \
  --profile "$out/demo/profile.json" --root "demo=$out/demo" --out "$out/report"
python3 -m unittest discover -s scripts -p 'test_av_eval*.py' -v
```

The example generator creates inputs, not canned verdicts. The HTML, tab-separated CLI tables and readiness consumers use the same `result.json`. Open `report.html` locally. Its evidence links are relative to the output directory; keep the inputs in place. The HTML contains no remote assets. Reports and file names can identify private work. Never publish them. Only the code, documentation and synthetic examples belong in this repository.

| Synthetic series | Expected observation |
|---|---|
| `improvement` | Success rate 1/2 → 2/2; PASS, improved, eligible **in the simulation only** |
| `cheaper-regression` | 2/2 → 1/2; saving 4 USD does not prevent FAIL, regressed, blocked |
| `missing-baseline`, `stale-sha` | INCOMPLETE: missing arm or wrong revision |
| `interrupted`, `incompatible-version` | INCOMPLETE: unfinished work or unknown input version |
| `retry`, `no-successes` | A failed attempt still costs money; no successes means no price per success |
| `missing-time`, `missing-tariff`, `partial-cost`, `zero-baseline` | Distinct gaps and a defined absolute change without a percentage |
| `extra-repetition`, `reused-evidence` | Unplanned work or the same execution presented twice prevents PASS |
| `single`, `below-p95`, `percentiles` | One value, 19 samples without p95, 20 with p95 |

## Model-free replay (L0)

L0 runs recorded decisions against a base and a candidate in the OMP edition.
Each control pairs an error that should be rejected with a valid case that
should be accepted. It makes no model calls and incurs no inference cost.

Run from the root of your checkout with Python 3.11 or newer. For Plan
Review, have Bun and the OMP coding-agent package installed before going
offline:

```sh
bun install --no-save --cwd omp/native/plan-review @oh-my-pi/pi-coding-agent@latest
```

List the controls, then compare your working tree with `origin/master`. Use a
new or empty directory for `--out`.

```sh
python3 scripts/av_l0.py list
out=$(mktemp -d)/l0
python3 scripts/av_l0.py run --base origin/master --out "$out"
```

To run with networking blocked on macOS:

```sh
out=$(mktemp -d)/l0
sandbox-exec -p '(version 1)(allow default)(deny network*)' \
  python3 scripts/av_l0.py run --base origin/master --out "$out"
```

On Linux, use the same network namespace as CI and run as your usual user:

```sh
out=$(mktemp -d)/l0
sudo unshare --net setpriv --reuid "$(id -u)" --regid 65534 --clear-groups --no-new-privs \
  env "PATH=$PATH" "HOME=$HOME" \
  python3 scripts/av_l0.py run --base origin/master --out "$out"
```

The [L0 replay workflow](../.github/workflows/l0-replay.yml) installs its
dependencies first, then runs the L0 and evaluation-contract tests without
network access. For pull requests it also compares the checkout with the PR's
base SHA. A push to `master` runs the tests without a baseline comparison.

**Trust boundary.** L0 executes candidate module code through fixed
entrypoints and inputs, without passing API keys in the driver environment.
It does not execute commands written in recordings or PR text. Network
isolation is not a filesystem sandbox: candidate code still has your user's
file permissions. Run a PR from an unknown author only in CI or in a
disposable container without network access or access to your private files.

### What the controls check

| Control | Error recording | Valid recording | OMP code under test | What it cannot establish |
|---|---|---|---|---|
| `plan-review.blocker-after-edit` | A plan is edited after a blocker and proposed without another review. The gate stays closed. | The edited plan is reviewed again and the gate opens. | `plan-review.ts` gate, with recorded reviewer answers | Whether the reviewer finds real blockers |
| `code-review.challenger-drops-defect` | The report omits a defect at a known location. | The report keeps the finding at that location. | `extract-issue-ids.sh`, with fixture checks on IDs and locations | How a changed reviewer or Challenger behaves, or what `/fix-all` selects |
| `code-review.false-alarm` | The report lists a finding on a known clean diff. | The report lists no findings. | `extract-issue-ids.sh`, with fixture checks on IDs and counts | The false-positive rate of a live review, or what `/fix-all` selects |
| `qa.pass-without-evidence` | The tester says PASS in prose without a `qa-results` block. The scenarios are skipped. | Structured results record the expected HTTP status and the scenarios pass. | `qa.py` ingestion, verdicts and reporting | Whether an HTTP response actually occurred or a live tester would record it |
| `qa.skip` | A skipped scenario stays visible and lowers confidence. | Completed scenarios pass with high confidence. | `qa.py` ingestion, verdicts and reporting | Which scenarios a live tester can run or why an endpoint was unavailable |
| `delivery.diagnosis-without-evidence` | A diagnosis cites missing evidence and closes an unsupported hypothesis. | The report cites existing evidence and leaves the unresolved hypothesis open. | `debug_report.py` report checker | Whether the evidence is true or a live diagnosis finds the root cause |
| `evaluation.model-after-limit` | A retry uses another model after a limit and does not qualify as comparable evidence. | The retry stays on the requested model. | `scripts/eval_evidence.py` and the result builder | Which model a live harness calls or whether a provider enforces the limit |
| `evaluation.resume-billing` | A resumed run has two settlement records with different amounts. | Identical repeated records count once. | `scripts/eval_adapters.py` and the result builder | What the provider charged or whether a live run resumes correctly |
| `evaluation.edition` | A Claude Code attempt is offered as OMP evidence, with identical answer bytes. | The attempt matches the planned OMP edition. | `scripts/eval_result.py` arm comparison | Which harness answers better or whether a recorded identity is genuine |

### Selection and results

- `--repo` defaults to the checkout containing the script. `--base` defaults
  to the merge base of the candidate (the `--head` revision, or the
  checkout's `HEAD`) with `origin/HEAD`, or with `origin/master` if
  `origin/HEAD` does not exist. Without `--head`, L0 includes tracked and
  non-ignored untracked files from the working tree. Set `--head` to compare
  committed revisions and ignore working-tree edits.
- Changes under a module's source, generated edition, overlay or docs select
  that module's controls. Shared paths (for example `av_config/`, the edition
  generator or replay rules) and unrecognized paths (including the root
  README and workflow files) select all modules. The evaluation module
  covers the evaluation scripts, their tests and this page.
- `--control ID [ID ...]` replaces path-based selection. IDs can be grouped
  after one `--control` or supplied using repeated flags. Affected controls
  you omit are `not_requested`.

Read `outcome` in `l0.json` first. A failing candidate control makes L0
`FAIL`, even if the same failure in the base means the evaluation contract's
comparative `verdict` in `result.json` is `PASS`. Otherwise an evidence gap
in either arm or a comparative `INCOMPLETE` makes L0 `INCOMPLETE`. If neither
applies, L0 returns `PASS`. These are work-split checks: the comparison's
`release` is `not_applicable`, not release approval. Exit codes: `0` for
`PASS`, `1` for `FAIL` or `INCOMPLETE`, and `2` for an invalid invocation or a
run that cannot proceed, such as no changed paths, changed trusted files or
no verified offline boundary for private recordings.

| `l0.json` fields (schema version 1, `kind: "l0"`) | What to read |
|---|---|
| `outcome`, `base`, `candidate` | Overall L0 decision; each tree has `id`, `revision`, `tree_sha256` and `dirty`. |
| `mode`, `paths`, `controls` | `changes` or `requested`; why each changed path selected its modules; each control's `id`, `module`, base (`baseline`) and candidate status, `elapsed_s` and candidate `evidence` paths relative to `--out` (`null` where absent). |
| `skipped`, `not_checked` | Controls outside the selection (`unaffected`) and gaps or omissions within the affected or selected scope. |
| `modules`, `elapsed_s`, `hardware` | Module time across both arms, `target_s` (60) and `within_target`; total time and the platform, machine, CPU count and Python version. The 60 s target is advisory. A separate 100 s deadline per module across both arms leaves unfinished replays as `timeout` gaps. Each recording also has a hard limit of 60 s; exceeding it is a `timeout` gap. |
| `rules_changed`, `model_trial` | Paths that change trusted replay rules, recordings or the evaluation code that grades the run; maintainer-eval and model-trial flags, each with a `path` and a `reason`. |
| `network`, `model_calls`, `inference_cost` | `network` is a route diagnostic (`open` or `blocked`), not proof of isolation. Both model counters are zero. |
| `result`, `report` | Relative paths to `result.json` and `report.html`. |

`not_checked` entries name a `control`, `code` and `detail`, and an `arm` for
replay gaps. Interpret the codes as follows:

- `not_requested` is an affected control left out by `--control`; `known_gap`
  is a limitation listed in the trusted index. Neither changes `outcome`.
- `recording_missing`, `recording_damaged`, `recording_version` and
  `recording_mismatch` mean the referenced recording is absent, invalid or
  fails its checksum, uses an unsupported version, or does not match the
  control, variant or edition in the index. `pair_incomplete` means the index
  entries do not cover both variants.
- `tool_missing`, `omp_missing`, `environment` and `timeout` mean Bun is
  missing, the OMP package is missing, the driver could not run in that
  environment, or a replay ran out of time.
- `edition_out_of_date` means the OMP entrypoint differs from its source or
  the source is missing. Regenerate with `python3 scripts/build_omp_edition.py`.
  L0 still replays the recordings against the generated edition, so a real
  candidate mismatch still makes `outcome` `FAIL`.

A changed prompt or model needs a model trial: recordings cannot show the
new behavior. `code-review-eval-required` marks changes under
`plugins/code-review/` except `tests/`, where the
[maintainer's code-review eval](../CLAUDE.md#code-review-eval) is mandatory.
`plan-review-eval-required` marks changes under `omp/native/plan-review/`
except `tests/`, where the
[maintainer's Plan Review replay](../CLAUDE.md#plan-review-eval) is mandatory.
Read the diff to determine whether its reviewer comparison is also required;
a change to the `advisor` model recommended in `docs/oh-my-pi.md` or
`docs/plugins/plan-review.md` requires it too.
`model-trial-recommended` is a path-based suggestion. OMP-only source changes
do not trigger the mandatory Claude Code review eval.

### Readiness and additional recordings

For Readiness, run the script and rules from a trusted checkout outside the
candidate repository. For Plan Review controls, run the `bun install` command
above in the trusted checkout, not in the candidate repository. Pass explicit
revisions and the control IDs to check:

```sh
out=$(mktemp -d)/l0
python3 /path/to/trusted/av-marketplace/scripts/av_l0.py run \
  --repo /path/to/candidate --base "$BASE_SHA" --head "$HEAD_SHA" \
  --control plan-review.blocker-after-edit evaluation.edition --out "$out"
```

Read `outcome` and `controls` in `l0.json` before interpreting the comparative
verdict. Then follow each arm's attempts and evidence references in
`result.json` for the recorded inputs, execution, observations and judgments.
A gap may leave no output or judgment. If `rules_changed` is nonempty,
review those changes separately: L0 used the rules next to the trusted script.

To add a control:

1. Add a `controls` row to the [trusted index](../scripts/l0_recordings/index.json)
   with `id`, `module`, `driver`, `decide`, `entrypoint`, `source`, `criterion`,
   `does_not_prove` and `known_gaps`. `module` must be a name in `MODULES` of
   [`l0_select.py`](../scripts/l0_select.py), or no changed path selects the
   control. If none of the existing drivers can replay the control, add a new
   driver.
2. Create synthetic `error` and `control` recordings and add an entry for
   each to `recordings` in the index. Keep the expectations in the index.
3. Add a test with a bad-code variant that the replay catches, then run
   the tests CI runs. They need the same Bun and OMP installation as the Plan
   Review control:

   ```sh
   python3 -m unittest discover -s scripts -p 'test_av_*.py'
   ```

An entry in `recordings` has exactly these fields:

| Field | Value |
|---|---|
| `control` | ID of the control it belongs to |
| `variant` | `error` (should be rejected) or `control` (should be accepted) |
| `edition` | `omp` |
| `path` | Path of the recording file, relative to the directory of `index.json` |
| `sha256` | SHA-256 of the file's exact bytes |
| `consent` | `public` or `local_only` |
| `expected` | Expected observation: an object with exactly `decision` (`accept` or `reject`), `state` and `visible` (both objects) |

The recording file is a JSON object with `kind: "l0_recording"`,
`schema_version: 1`, `control`, `variant` and `edition` equal to its entry,
and `input`, whose shape depends on the driver. The public recordings also
note where the pattern comes from in `source`. See
[`qa.skip.error.json`](../scripts/l0_recordings/qa.skip.error.json) for an
example.

If a fix and its replay land separately, whichever change merges second
must reconcile the recording, `known_gaps` entry and bad-code test with the
merged behavior.

Keep private recordings outside the repository. Supply them only with
`--recordings DIR`, whose `index.json` has exactly `kind: "l0_index"`,
`schema_version: 1`, `controls: []` and `recordings`, a list of the entries
described above with paths relative to `DIR`. The extra recordings extend
existing controls; they cannot define new ones. Set `consent: "local_only"`
on private entries.
L0 requires both a blocked route diagnostic and an offline boundary that it
establishes and verifies itself: Seatbelt on macOS or a libseccomp socket
filter on Linux. Use the `sandbox-exec` command above on macOS or the
namespace command above on Linux, adding `--recordings DIR` to either.
If L0 cannot verify its own offline boundary, it fails closed with exit `2`.
A run with private recordings compares expected and actual observations in memory and
withholds expected values, observations and driver errors from written
artifacts. Run private recordings only against code you trust; this does not
restrict what candidate code can do with files.

## Before the first attempt

Use `demo/catalog.json`, `demo/profile.json` and `demo/plan.json` as field examples, not as defaults. Replace the synthetic profile with the owner's approved OMP quality profile. Keep the original three files and run:

```sh
python3 scripts/av_eval.py freeze --catalog catalog.json --profile profile.json \
  --plan plan.json --out frozen.json
```

This creates a new file, never overwrites an existing plan and never starts a trial. The approved file is a trust input, not a signature. The comparator does not read current model settings. An absent baseline, missing evidence or a stale version cannot be repaired by consulting today's installation.

Each document has numeric `schema_version: 1` and a `kind`. SHA-256 values use lowercase hex. A file reference hashes its exact bytes. Document hashes use compact, sorted-key UTF-8 JSON with array order preserved. Git revisions are full 40-character hashes.

- `catalog`: `catalog_version`, `families` (one `family_id` → `split` assignment), `cases`. Use one stable family across versions and mutations of the same defect. `work` is for iteration, `calibration` for setting thresholds, `holdout` for closed confirmation. Reusing an input or family across splits invalidates the comparison. Each case records `task_id`, `case_id`, `family_id`, their respective `_version` fields, `source_id`, `consent`, `initial_sha` or `initial_state_sha256`, `input_sha256`, `tools`, named numeric `limits`, `expected` and `does_not_prove`. Use short assessment criteria, never client text. Only `public` and `local_only` allow use; `denied` cannot be selected.
- `profile`: `approved: true`, `profile_version`, `quality_baseline_id`, `baseline` and `metric_profiles` keyed by ID. The quality baseline is distinct from the plan's `git_base_sha` and `candidate_id`/`candidate_sha`, and from each case's initial state. `baseline` and `candidate` have `edition`, `harness_version`, `revision`, `plugins` keyed by name with `version`, `sha256` and optional `instructions_sha256`, shared `instructions_sha256` and `config_sha256`, `test_version`, `grader_version`, `uses_model`, `roles`. Each role has `role`, `requested_model`, `reasoning`, `producer`, `operator`, `billing_source`. Model-free checks use `uses_model: false`, `roles: []` and no invented model.
- `plan`: `series_id`, `goal`, explicit process `level` (L0 through L3, independent of `source_level`), `purpose` (default `omp_quality`), `variable`, baseline and Git identities, candidate, `metric_profile_id`, `split`, `cases`, `rules` and `stop`. Each case selection names its ID, version, unique `repetition_ids` (strings) and `scope` (`required` or `informational`). Optional `calibration` entries are informational and come only from calibration families. Both arms owe the same pairs. A `plugin` variable changes one named plugin and its release revision. A `model` variable changes one named role's selector and supply chain, not reasoning. A `claude_control` requires a separate Claude Code profile and thresholds. It never authorizes an OMP release.
- `stop`: `max_attempts_per_repetition`, `time` and `cost`. Use `null` for no limit, otherwise `{amount, unit}` (time in `s`) and `basis` for cost. `frozen_plan` expands cases and metrics, saves assignments, differences, profile, UTC `frozen_at` and input hashes. `plan_sha256` excludes itself. Keep this value on every attempt; a new plan is not a continuation of an old series.

## Evidence and execution

A `bundle` contains `series`, each with `series_id` and `sources`. For a prospective test supply `frozen_plan` as a file reference, independently expected `git_base_sha` and `candidate_sha`, UTC `started_at` and `ended_at` and any `stop_reason`. For historical data omit facts that were not recorded. Do not backdate a plan. Example of an observational import:

```json
{"kind":"bundle","schema_version":1,"series":[{"series_id":"tester-sample","sources":[
  {"adapter":"qa","root":"qa","path":"results/attempts.jsonl","consent":"local_only"}
]}]}
```

Pass `--root qa=/absolute/path/to/local/archive` for this example. Roots are explicit aliases. Paths are relative to their root: no URLs, parent traversal or escaping symlinks. `review`, `delivery` and `plan_reviewer` point to the run directory, `cards` to the directory containing both arrays, other archive adapters to the indicated file. Optional `ledger` is relative to the same root. Use a distinct `source_id` for each benchmark set. File references have `root`, `path`, `sha256` and, for shared files, a `selector` (one-based JSONL `line:N`, CSV `row:N` including the header, or a zero-based JSON pointer). `imported` means the checksum was first computed on import; it is not proof of historical integrity.

For `adapter: native`, include the attempt file's `sha256` alongside `path`, `root` and `consent`. An archive source can instead attach one `attempt_ref` pointing to a v1 record for its exact execution hash and selector. Attach only evidence captured for that run, never overwrite conflicting observations.

For a shared file, list the same source once per `attempt_ref`. The report counts each linked row once and keeps unlinked rows visible. A rejected or preflight tester row cannot establish a completed result. Each case must keep the same source, adapter and original case (including BE versus FE) across arms.

An `attempt` binds `series_id`, `plan_sha256`, `quality_baseline_id`, `arm` (`baseline` or `candidate`), `case_id`, `case_version`, `repetition_id`, unique `attempt_id` and `retry_of` (first: `null`). Record `started_at`, `ended_at`, `visible_at`, `queue_s`, `human_wait_s`, `human_active_s`, `execution_status`, `observed`, `usage`, `charges`, `observations` and `evidence`. Use `null` for unmeasured times. `observed` repeats the actual arm and initial state, input hash, tools and limits. For every role add `actual_models`, the ordered history of `{model, reasoning}` pairs including substitutions. `usage` holds `input`, `output`, `cache_read` and `cache_write` token counts or is `null` without a model.

`evidence` maps `input`, `execution`, `output`, `judgment` and optional `billing` to local file references. Technical failures need no output or judgment. The independent judgment contains `attempt_id`, `output_sha256`, `grader_version`, `criterion_id`, `outcome` (`success` or `failure`) and `metrics` matching `observations`. A deterministic check qualifies; an author's claim does not. Use a separate execution artifact for each attempt even if output text is identical. A retry points to the previous unfinished attempt of the same unit. It cannot replace an assessed failure. Copied records do not add expenses or observations. Contradictions, reuse across independent work and invalid retry chains prevent PASS.

## Measurement and decisions

Both arms use one metric profile: `version`, `work_unit` (see inventory), `start_event: started_at`, `end_event: visible_at`, `criterion_id`, `aggregation`, `p95_min_n` and `metrics`. The criterion identifies the independent check against the case's expected result. A metric specifies `unit`, `category` (`quality`, `cost`, `time`), `direction` (`higher`, `lower`, `neutral`), optional aggregation override and `basis` for expenses. Use `sum` for counts, `ratio` for summed `{numerator, denominator}` pairs, `distribution` for samples. `success_rate` uses assessed units. `wait_s` measures from first start to visible result, including retries. Use `wait_p95_s` for a separate p95 rule. A single observation stands alone; otherwise the primary value is p50. At the planned sample minimum, p95 uses rank `ceil(0.95 × n)` starting at 1. Series duration is end minus start, never summed parallel work. Queue, human waiting and active human time are separate, not additions to wall time.

Each charge names `charge_id`, `scope`, `basis`, `amount`, `unit`, `billing_source` and the `evidence` key. Include `tariff_version` if known and a `window` for quota. Do not combine `paid`, `quota`, `tariff` and `forecast`, currencies or quota windows. A subscription does not imply a zero bill. `work` includes normal Delivery review, failed attempts, timeouts and retries. `setup`, extra `calibration` and independent `judging` contribute to the series total, not the work numerator. `cost_per_unit` divides work cost by started units; `cost_per_success` divides it by independently confirmed successes. Keep the numerator at zero successes and report `no_successes`. Missing prices or incomplete observations are not zero.

Rules specify `metric`, `scope`, `direction`, `unit` and, for required rules, a nonnegative `max_regression` and `source` (`edition`, `quality_baseline_id`, `metric_profile_id`). At least one quality rule must gate. Equality passes. Informational savings cannot offset a required regression. The absolute delta is candidate minus baseline. With a zero baseline, percentage change is not applicable.

Cost limits use charges known at the end of each attempt. A concurrent start does not count as work after a limit reached later. A limit spanning distinct quota windows is ambiguous and blocks a decision. A repeated baseline must keep its attempt ID, execution, judgment and expense facts. Each comparison shows its cost, but report totals count it once. Missing repetitions reduce coverage even when every submitted attempt has a valid judgment.

`result` contains `series`, unique expense `totals` and an `evidence` registry. Follow a metric's attempt IDs into `execution.attempts` and then the registry. Read each series independently:

- `plan`, `differences`, `execution`, `completeness`, `comparable`, `reasons`, `variants`, `metrics`, `rule_results`. Measurements distinguish `measured`, `partial`, `missing` and `not_applicable` with reasons for gaps. `execution_status` (completed, error, timeout, limit, interrupted or unobserved), `model_status`, `functional_outcome` and `attempt_verdict` are separate.
- `verdict`: INCOMPLETE when required evidence is missing or not comparable, otherwise FAIL for a broken required rule or PASS. `change` describes required trends before tolerance: improved, regressed, mixed, unchanged or unknown. `release` is eligible, blocked or undetermined for OMP confirmation, otherwise not applicable. A simulated result is never release evidence.
- Never infer decisions from color, prose or process exit status. Reject unknown versions or absent decision fields. `report` returns 0 for a successfully written diagnostic report too. Invalid commands, unreadable manifests and write failures return 2. Rebuilding replaces the two generated files, not the input records.
