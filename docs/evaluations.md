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
