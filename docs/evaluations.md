# Offline AV Harness evaluations

Compare two plugin releases or two models on the same work. Keep the approved baseline, trial files, local reports and any private data outside the repository. The importer reads existing measurements; it does not start agents, execute archive code, consult installed settings or contact a provider. Importing costs no model calls. The prices below describe **collecting** the evidence, not reading it back.

## Evidence inventory

Paths are relative to a local root you supply. A recorded API price in USD is a tariff estimate, not a payment receipt. `wall_s` and `elapsed_s` are seconds; `wall_min` and `wall_total_min` are minutes. Neither interval necessarily ends when a user sees the result.

| Adapter and source | Work and assessment | Cost and limits of the evidence |
|---|---|---|
| `review` — `results/<run>/meta.json`, `cases/<case>.json`, `judged.json` | Review a commit range against a request and references. Blind matches give important and known-miss hits, totals, false alarms and harmful fixes. | `cost_usd` per review, `model_usage` when recorded. A saved report need not have a current judgment. Claude Code runs and A/A thresholds belong to their own control. |
| `plan_replay` — `plan-review/results/REPLAY-*.json` | Replay a recorded segment through a gate, matching `results` to `arms` by name and segments by ID. Count rounds and preserve outcomes and gate decisions. | No model. A gate replay (source level 1) does not test reviewer accuracy or establish success per segment. |
| `plan_reviewer` — `plan-review/results/<run>/`, `plan-review/cases/` | Review one frozen plan (source level 2). Compare blocker and defect hits with references and count false blockers. | `cost_usd` per run, including timeouts. `review.kind` distinguishes a missing answer from a clean review. Source levels are not the process level. |
| `judge_session` — one OMP judge transcript (`.jsonl`) | One judging session. Read usage and timestamps with the metadata needed to identify the session, models and stop status. No message text or judgment is imported. | Recorded tariff USD from assistant responses and `model_usage` events, separate from work. Missing cost stays unknown. |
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

## Budget before a paid series

A trial is one planned unit of work or judging, identified by `trial_id`. A run is one granted attempt at that trial. Quote the frozen plan before asking for approval. `estimate` runs offline and writes its output file without creating or changing the ledger. A quote with `startable: true` passed the pricing checks; it does not authorize a start.

- `tariff`: `tariff_version`, UTC `valid_from` and `valid_to`, and an `entries` list with one row per combination of `model`, `operator` and `billing_source`. Each entry has `billing: api` or `plan` and the highest applicable `input`, `output`, `cache_read` and `cache_write` rates in USD per million tokens. Include long-context and cache-write rates where they apply. Optional `quota` gives `window`, `points_per_usd` and `source`; without a conversion, quota remains unknown. Selectors match exactly. Prefer `provider/model` to match archives and OMP transcripts; the contract does not require the slash. Keep `reasoning` separate.
- `budget`: series concurrency `parallel`, one run specification under each of `arms.baseline` and `arms.candidate`, and optional independent `judging` (`null` or `{roles, per, run}`). `per: trial` judges each work trial; `per: case` judges all repetitions of one arm and case together. `limits.case` and `limits.series` use the same seven dimensions. `human_s.trial` and `human_s.judging` estimate active human time per unit outside those limits.
- `period`: `period_id`, UTC `starts_at` (inclusive) and `ends_at` (exclusive), `limits`, `approved: true` and `approval_ref`. Periods cannot overlap. Resubmitting the same `period_id` replaces only `limits` and `approval_ref`; `starts_at` and `ends_at` cannot change once recorded. Each run counts toward the period in which it starts, even if it ends later. Replacement period limits and repeated approvals must still cover existing charges, outstanding reservations and held judging funds.

Each run specification requires `cap_usd` (a USD threshold), `max_parallel_calls` (all simultaneous requests, including subagents), `context_tokens` and `output_tokens` per request, `tokens`, `turns` and `calls` per run, `timeout_s` (run timeout), `grace_s` (time to shut down), `fallbacks` and `auto_top_up`. A startable quote requires `fallbacks: []` and `auto_top_up: false`. In any run field except `cap_usd`, `null` means the runner cannot enforce that bound: the quote has an `unbounded` refusal and cannot be approved.

The seven dimensions are `api_usd` (API charges), `plan_usd` (subscription work valued at tariff), `tokens`, `turns`, `calls`, `attempts` and `seconds` (sum of run durations, not series wall time). A `case` limit covers both arms, retries and judging for one case. A `series` limit covers the whole series; a `period` limit covers participating series in the shared ledger. Keep API and subscription amounts separate. The frozen plan's optional `stop.cost` is an additional report limit in USD: `paid` checks API only, and `tariff` checks the combined tariff value. The plan's `stop.time` limits elapsed series time separately.

For one run, let `P` be `max_parallel_calls`. Compute `call_usd` as the largest amount across its roles: `(context_tokens × max(input, cache_read, cache_write) + output_tokens × output) / 1,000,000`. Reserve the smaller of `cap_usd + P × call_usd` and `(calls + P) × call_usd`; if `cap_usd` is `null`, use only the second term. For example, a 5 USD threshold with two in-flight requests at up to 0.3 USD each gives `5 + 2 × 0.3 = 5.6 USD` if the call-count bound is no lower. Reserve that full amount in each applicable billing dimension when a run can use both; a model-free run reserves no USD. The other reservations are `tokens + P × (context_tokens + output_tokens)`, `turns + P`, `calls + P`, one attempt and `timeout_s + grace_s` seconds.

The quote lists trials, totals by stage, the first pass, the bound with retries and `totals.maximum` (the retry bound capped by the series limits). Missing rates or unenforceable bounds are unknown, not zero. A stale tariff, incomplete or incompatible limits, fallback routes or automatic top-ups can also prevent approval. The ledger protects funds for first-pass judging before it grants work or retries.

The default ledger is `~/.local/state/av-eval/budget.sqlite3`. Every participating runner for real series must use the same file. Separate ledgers do not share reservations, period limits or duplicate protection. Use the synthetic files from [Try the contract](#try-the-contract). The `--ledger` override below keeps this demo separate from the real ledger:

```sh
demo="$out/demo"
ledger="$out/budget.sqlite3"
eval_cli() {
  subcommand=$1
  shift
  python3 scripts/av_eval.py "$subcommand" --ledger "$ledger" "$@"
}
eval_cli estimate --plan "$demo/improvement/lock.json" --budget "$demo/budget.json" \
  --tariff "$demo/tariff.json" --out "$out/estimate.json"
eval_cli period --period "$demo/period.json"
```

For a real series, show both monetary maxima to the owner. After the owner approves the exact amounts on the card, record those amounts and a link to the reply. A period approval does not approve any series. The ledger trusts the approval record; it does not verify a signature. The synthetic quote above has maxima of 10.4 API USD and 44.8 subscription USD:

```sh
eval_cli approve --plan "$demo/improvement/lock.json" --budget "$demo/budget.json" \
  --tariff "$demo/tariff.json" --api-usd 10.4 --plan-usd 44.8 --approval-ref "synthetic example"
```

## Claim, settle, recover

Pass the series and trial IDs, `--config`, the input token count and a requester name to `claim`. For work, `--config` is the frozen plan's `profile.baseline` or `candidate` object, according to the trial's arm. For judging, it is `{"grader_version": <candidate.grader_version>, "roles": <budget.judging.roles>}`. The document hash must match the trial's `config_sha256`. See `demo/baseline.json`, `demo/candidate.json` and `demo/judge.json`.

A claim checks `frozen_at`, tariff validity through the deadline, context size, remaining attempts, dependencies and applicable limits before it grants a run. It reserves atomically so concurrent requesters cannot launch the same trial. To request a synthetic candidate run without launching a model:

```sh
trial=$(python3 -c 'import json,sys; print(next(t["trial_id"] for t in json.load(open(sys.argv[1]))["quote"]["trials"] if t["stage"] == "candidate"))' "$out/estimate.json")
eval_cli claim --series improvement --trial "$trial" --config "$demo/candidate.json" \
  --input-tokens 1000 --requester demo
eval_cli status --series improvement --out "$out/status.json"
```

| `claim` decision | Exit | What the runner does |
|---|---|---|
| `granted` | 0 | Start one run. Keep `run_id`, `attempt`, `retry_of`, `deadline` and `reserved`. Enforce `run` and, for judging, use the returned `inputs`. |
| `reuse` | 3 | Use the recorded `result`, `run_id`, `repetition_ids` and `cost`. Do not launch anything. |
| `busy` | 3 | A live reservation already exists for this trial, possibly from an earlier process of the same requester. Read the returned `run_id`, `requester` and `deadline`. Do not start another run. Settle the existing run if it is yours; otherwise wait. |
| `wait` | 3 | Claim again when a series slot opens (`parallel`), a live reservation releases capacity (`pool`) or a live dependency finishes (`not_ready`). |
| `refused` | 3 | Do not start. Read `reason` to decide whether to correct the request, recover the series or start a new one. |

For a refusal that can be cleared without starting a new series:

| `refused` reason | What the runner does |
|---|---|
| `no_approval` | Obtain and record series approval before requesting another claim. |
| `no_period` | Wait for or record an approved period covering the run's start. |
| `unknown_trial` | Check the series ID and use the trial ID from its approved quote. |
| `config_mismatch` | Pass the exact approved configuration for the trial. |
| `context_too_large` | Use an input within `run.context_tokens` without changing the frozen work. If the planned input cannot fit, a larger bound is needed: before the series has a run, approve the changed budget again, otherwise use a new series. |
| `not_frozen` | Wait until the approved plan's `frozen_at`. |
| `stale_tariff` | Use a tariff valid from the claim through the deadline. Reapprove with an updated tariff if needed. |
| `not_ready` | Complete the missing work dependencies before claiming the judge again. |
| `result_missing` | Restore the referenced execution or output at its recorded path with the original hash. Start a new series if it cannot be restored. |
| `unreconciled` | Settle the overdue run if it has no settlement yet, or reconcile the overdue or ambiguous run with independent evidence. |
| `unreconciled_charge` | Reconcile the unresolved charge that blocks grants across the ledger. |
| `stopped` | Read the returned `stop_reason`, address it and use `resume` if the trial can still run. |
| `limit_reached` | Address the binding limit: reapprove the series, replace the period limits or wait for the next approved period as applicable. If a stop was set, also use `resume`. If the frozen `stop.cost` prevents the run, use a new series. |

If any of these reasons applies and the run is still needed, start a new series:

| `refused` reason | Why this series cannot grant the run |
|---|---|
| `closed` | A closed series cannot be reopened. |
| `attempts_exhausted` | The trial has used the attempt limit in the frozen plan. |
| `not_retryable` | The trial has a completed execution that was rejected for a substitution. `resume` does not make it retryable. |
| `time_limit` | The run cannot fit within the frozen series time limit. Elapsed series time counts from the earliest start among the series' own runs and the runs it reuses, so an old baseline can use up the limit before the first own run. `resume` does not extend it. |

Invalid CLI input or file or ledger errors return 2. Commands other than `claim` return 0 when they execute successfully. This includes `estimate` when its quote is refused: check `quote.startable` and `quote.refusals`, not the exit status, before requesting approval. A successful `estimate`, `status` or `report`, a report refresh, and a retry are not consent. Every retry needs a new grant under the existing approval. Once the series has a run, changing the run specification requires a new series, not a retry or `resume`; before the first run, approve the changed budget again.

Start only after `granted`. Enforce `cap_usd` when set, context and output bounds per request, and the concurrency, token, turn, call and time limits from `run` across the whole run, including subagents. Count retries and side requests against those limits. Pin the approved models, reasoning and accounts. In OMP, set `retry.modelFallback: false` and empty `retry.fallbackChains` for the roles in use; prevent account switching, model promotion and automatic top-ups. Disable paid background work outside `--max-cost`, such as memory extraction. The cap is checked before each request and does not stop requests already in flight.

Submit `settle --settlement FILE` for every exit, including timeouts and interruptions. The `settlement` document has `schema_version: 1`, `kind: "settlement"`, `run_id`, `status`, `error`, `routes`, `usage` and `result`:

- `status` is `completed`, `error`, `timeout`, `limit` or `interrupted`. `error` is `null`, `payment_required`, `rate_limited`, `context_overflow` or `other`.
- Each actual `routes` entry has `role`, `model`, `reasoning`, `operator` and `billing_source`. The ledger compares model and reasoning and the billing route against the approved configuration for that role. An empty list means no route is known, not proof that no requests ran. When both USD amounts are known, a `completed` settlement must report a route for every approved role. If a route is missing, the ledger rejects the submission with `unknown_route` on `settlement.routes` and leaves the run state and reservation unchanged. An ambiguous settlement may omit routes, but reconciliation of a `completed` settlement must supply them.
- `usage` has `api_usd`, `plan_usd`, `tokens`, `turns`, `calls` and `seconds`. Use `null` for unknown amounts; the ledger counts one attempt itself. Only an unknown `api_usd` or `plan_usd` makes the run `ambiguous`. A `null` in `tokens`, `turns`, `calls` or `seconds` is charged at the full reserved amount. Once a settlement or reconciliation with both USD amounts is recorded, that charge is final: submitting the measured value later fails with `identity_conflict`. Each known amount must be between 0 and 10^15 inclusive. A value above this limit returns `invalid_field` on that usage field and leaves the run and its reservation unchanged.
- `result` is required for `completed`: supply `attempt_id` and `execution` and `output` references, each with an absolute `path` and `sha256`. Use `null` if there is no result.

A grant starts in `running`. After settlement, `completed` means execution completed with verified artifacts, a reported route for every approved role, and no model or billing substitution. `failed` means known monetary charges but no usable completion. `ambiguous` means a monetary charge is unresolved: the ledger keeps at least the reservation. With unresolved monetary usage, the ledger blocks every new grant with `unreconciled_charge` until reconciliation if any approved role has no reported route (an empty or partial `routes` list) or if a route substitution was reported. An overdue `running` record also holds its reservation and blocks another run of that trial. Neither a deadline nor a crashed process releases money by itself.

At `limit_reached`, an unaffordable work trial sets `stop_scope: work`, leaving funded judging available. An unaffordable first-pass judge sets `stop_scope: all`, which stops every new grant for the series, including judging. An unaffordable judging retry is refused without stopping the other judges. `time_limit` also stops all new grants for the series.

Settlement can stop the series for `billing_switched`, `model_substituted`, `over_limit` (usage above the reservation), `payment_required`, `rate_limited` or `run_error`. A run reported as `completed` with a substituted model, reasoning level or billing route becomes `failed` once its monetary charges are known. That trial cannot be retried in this series, even after `resume`. A `timeout`, `limit` or `interrupted` settlement does not stop the series if costs are known, usage stays within the reservation and there is no substitution, `payment_required` (402) or `rate_limited` (429) error. Request a new claim to retry such a run.

After the last settlement, read `status`. In the bundle series entry, copy `started_at` and `ended_at` unchanged and put `bundle_stop_reason` in `stop_reason`. `started_at` is the earliest start among the series' own runs and the runs it reuses; with a later value, the report rejects every attempt that started before it with `plan_mismatch`. `bundle_stop_reason` is `null` only if coverage is complete, no stop is active and the series fits within the frozen `stop.cost`. An active stop reason takes precedence even with complete coverage; a stop must not become a PASS when the report is refreshed. With no active stop, unfinished coverage gives `incomplete`, and complete coverage over `stop.cost` gives `limit_reached` (reused charges count toward this limit).

- Repeat an identical `settle` submission safely. A different settlement for the same run is rejected; it is not a correction mechanism.
- Use `reconcile --settlement FILE --evidence FILE` for an ambiguous or overdue run with independently recorded evidence. Supply both monetary amounts and any missing routes required for `completed`. Keep every reported route unchanged. Fill other unresolved facts without changing known charges, execution status, error or a recorded result. Repeating the same reconciliation with the same evidence is safe; it does not authorize a retry.
- Repeat `approve` with the new exact quoted monetary maxima and the owner's approval reference to change case or series limits, `parallel`, the tariff or `human_s`. An approved period must be active, the series must not be closed, and no run in it may be `running` or `ambiguous`. Once any run exists, `plan_sha256` and the set of trial IDs must stay the same. Reapproval preserves charges and attempt counts. It does not clear a stop or reopen a closed series; use `resume` to clear a stop after reapproval.
- Use `resume --series ID --reason TEXT` after addressing a stop. It clears the stop without raising limits, restoring attempts or changing approval. A claim can still refuse. Use `close --series ID --reason TEXT` to permanently stop new grants and release unused judging holds. Close refuses while a run is live and does not clear unresolved charges.

Only shared baseline work, started no earlier than either plan's `frozen_at`, can be reused across series. Candidate and calibration work do not qualify. The baseline must match the work trial and `assessment_sha256` (including compatible grading, criterion and judging configuration). The source run must be a standalone completion on attempt 1, with no other attempt for that trial in its series; the destination must have no run of that trial. With `judging.per: "case"`, reuse all repetitions for that arm and case from one series or none. Reuse an existing completed judgment on those same runs. In the destination's bundle, attach a copy of the original attempt record that carries the destination's `series_id` and `plan_sha256`. Keep its `attempt_id`, execution, judgment, observations, charges and every other recorded fact unchanged. Reuse does not charge the destination or shared period again, but the original cost still counts toward the destination's frozen `stop.cost`.

If a completed trial loses its execution or output file or its hash changes, coverage marks it `invalid`. Its cost stays recorded and the ledger refuses to rerun or judge it. Restore the original bytes at the recorded path so the hash matches, or start a new series with new evidence.

For AVH-124, read `coverage.costs` and `coverage.by_stage` from `estimate` or `status`. `spent` is settled own usage, including failures and invalid results; `reserved` is the current amount held for own running or ambiguous runs; `avoided` is the recorded cost of reused results. Stages are `baseline`, `candidate`, `calibration` and `judging`.

For AVH-126, `coverage.missing` lists trial IDs in the `missing` or `failed` state. `coverage.costs.to_finish` sums their ceilings once each (or is `null` if unknown). It excludes live, ambiguous and invalid trials; it is not a promise that the rest can be granted.

For waiting time read `forecast` from `estimate`. Supply `--history BUNDLE` with its `--root NAME=DIR` values for comparable completed runs. A work run is comparable when it completed with a known duration, a recorded `omp` edition, no recorded model substitution and the same set of model selectors as the trial. Claude Code runs and unlinked archives without a recorded edition are not used. A work trial uses samples with its own case ID when any exist, otherwise samples from other cases with the same models. A judging trial uses completed judge transcripts with the same set of models. The forecast schedules trials by dependencies and series parallelism. `forecast.state` is one of:

- `estimated`: `low_s`, `expected_s` and `high_s` are the durations of schedules built from the minimum, median and maximum sample times, respectively. `parallel` is the series concurrency and `trials` counts the trials in the schedule. Sample provenance is in `samples` (the number of distinct samples used), `basis` (the number of trials estimated from each sample group: `same_case`, `other_cases` and `judging`), `sources`, `observed_from` and `observed_to`.
- `no_estimate`: `reason` explains whether history is absent or at least one remaining trial has no comparable sample. `uncovered` lists the trial IDs without samples. This is not zero time or a reason to use a timeout as a forecast.
- `blocked`: `reason` identifies missing or invalid evidence, and `uncovered` lists the affected trial IDs.

For a history-only `estimate` (`--history` and its roots, without a plan), `quote`, `coverage` and `forecast` are `null`. History also reports source issues; it excludes rows with mismatched series IDs or disputed execution identity from pricing and forecasting and excludes charges whose proof failed. Historical prices are not approvals or quality verdicts.

The ledger can stop only programs that use it and enforce their grants. The private `eval.py` does not use it yet; its runs are outside these limits.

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
