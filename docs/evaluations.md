# Offline AV Harness evaluations

Compare two plugin releases or role settings on the same work, or measure
one configuration to prepare a baseline. Keep the approved baseline, trial
files, local reports and any private data outside the repository. The
importer reads existing measurements; it does not start agents, execute
archive code, consult installed settings or contact a provider. Importing
costs no model calls. The prices below describe **collecting** the evidence,
not reading it back.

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

Use Python 3.11 or newer and the standard library from the repository root. The tests also need Git 2.40 or newer. Start in an empty directory outside the repository:

```sh
out=$(mktemp -d)
python3 scripts/av_eval_examples.py --out "$out/demo"
python3 scripts/av_eval.py report --bundle "$out/demo/bundle.json" \
  --profile "$out/demo/profile.json" --root "demo=$out/demo" --out "$out/report"
python3 -m unittest discover -s scripts -p 'test_av_eval*.py' -v
```

The example generator creates inputs, not canned verdicts. For the report
examples, including an incomplete series, a package with a blocker and a
comparison with earlier results, run:

```sh
python3 scripts/av_eval_report_examples.py --out "$out/examples"
(cd "$out/examples/improvement/report" && shasum -a 256 -c report.sha256)
```

The second generator writes inputs and a `report/` directory for each example.
The checksum check prints `OK` for each of the three files it covers. Each
report output directory contains:

| File | Contents |
|---|---|
| `result.json` | The structured contract result used by the report, CLI tables and readiness consumers. |
| `report.html` | The four answers in Polish, with series details and source tables below. |
| `summary.txt` | The same four answers in plain text. The CLI prints this summary before the tab-separated tables. |
| `report.sha256` | SHA-256 checksums of the other three files. |

Open `report.html` locally. Its evidence links are relative to the output
directory; keep the inputs in place. The HTML contains no remote assets.
Reports and file names can identify private work. Never publish them. Only
the code, documentation and synthetic examples belong in this repository.

The first generator's bundle (`$out/demo`) contains these series:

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

## Read the report

Read the four answers at the top first. Expand the series details for
measurements, quality thresholds, case results and evidence gaps. The
original contract tables are under “Dane źródłowe w formacie kontraktu”:
“Comparison” shows the rule decision for each metric, and “Rule details”
shows each tolerance, including the cost and time thresholds.

| Question | How to read the answer |
|---|---|
| “Czy jest OK?” | “OK” means the required rules passed; “Do poprawy” means a rule failed or a candidate control failed; “Brak danych” means the evidence does not establish a decision. A failed L0 candidate control is “Do poprawy” even when the comparative verdict in `result.json` is `PASS` because the base failed too. |
| “Czy jest lepiej niż w bazie OMP?” | “Lepiej” means a material quality improvement, “Gorzej” a material regression, and “Wynik mieszany” both. “Bez istotnej zmiany” means no material change was established. “Nie da się porównać” means the evidence does not support a comparison. Savings and shorter waits do not affect the quality answer. |
| “Ile kosztuje i jak długo trwa ta praca?” | Read cost first, then waiting time. “Taniej i szybciej” means cheaper and faster; “Taniej, ale wolniej” means cheaper but slower. “Pomiary jednej wersji” shows measurements for only one arm, with no change. “Kosztu nie porównujemy; czasu nie porównujemy” means measurements may be available, but neither change is calculated. “Brak pomiaru kosztu; brak pomiaru czasu” means cost and time each lack a complete measurement in at least one arm. Any value measured for the other arm remains visible. “Koszt bez istotnej zmiany; czas bez istotnej zmiany” means both changes are within their thresholds. Without a threshold, a direction is marked “(bez progu)”. |
| “Co dalej?” | Follow the first blocker or release requirement, then the next issue in the evidence. “Zaplanuj co najmniej 2 pary.” asks for a larger sample; “Uruchom pełną próbę na zestawie zamkniętym.” asks for a full holdout trial. “W tym zakresie nic nie blokuje.” means the report has no further action for this scope, not that a release has been approved. |

“Tylko test wstępny” marks L0, L1, a series outside the `holdout` split,
or an import without a frozen plan. For a comparison involving a model in
either arm, the plan must include at least two required pairs. One pair is
one case and repetition run in both arms. One model pair can pass a rule
without supporting a report comparison: look for “Nie da się porównać”
and “Za mała próba (potrzeba co najmniej 2 par).” The minimum does not
apply to model-free controls.

For each metric, the report uses its category from the frozen metric profile
and its own rule's `max_regression` as the threshold. A change at or below
that threshold in either direction is not material. Without a threshold
(“bez progu A/A, nie oceniamy”), a measurement can show a difference but
cannot establish a material change. Check the per-case regressions and
unfinished attempts even when overall quality improves.

When the contract says a series is not comparable, the report keeps the
available measurements but withholds changes. Check for a missing or
unapproved baseline, mismatched execution conditions, missing evidence,
or an incomplete series. Missing measurements are not zero. Compare costs
only on the same billing basis and in the same currency. Tariff costs
also need a recorded, matching tariff version. With a zero baseline,
only the percentage change is unavailable. At
“Brak sukcesów”, read the total work cost rather than a cost per success.
“Bez kosztu modelu” is a model-free result. A shorter wait is not counted
as faster when the candidate has more unfinished attempts or no successes.

The next step distinguishes missing repetitions from missing measurements.
An active stop can still block a series with every repetition present.
Resolve the recorded stop before resuming. `experiment_deviation` requires
a new series if more work is needed. If a limit is exhausted, obtain valid
approval for further work where the limit allows it. A report does not
authorize another run. Follow [Claim, settle, recover](#claim-settle-recover).

### Work units

Use this `work_unit` vocabulary when writing metric profiles or assembling
the AVH-126 readiness inputs. All rows use `wait_s` in seconds, from first
start to visible result, including retries. The labels describe the intended
start and finish of each work unit.

| `work_unit` | Work | Cost measurement | Waiting time |
|---|---|---|---|
| `review` | Code Review | `cost_per_unit`, per PR review | From request to report |
| `decision` | Challenger or a single role | `cost_per_success`, per correct decision | To a decision on the same input |
| `plan` | Planning | `cost_per_success`, per completed plan | From request to completed plan, including revisions |
| `plan_review` | Plan Review | `cost_per_unit`, per plan review | To the verdict |
| `card` | Delivery or configuration comparison | `cost_per_success`, per card that passed independent checks | From request to acceptance, including fixes |
| `scenario` | QA | `cost_per_success`, per correctly assessed scenario, including a correct FAIL | To a verdict with evidence |
| `diagnosis` | Debug | `cost_per_success`, per confirmed diagnosis | To a cause supported by evidence |
| `control` | Model-free control | `cost_per_unit`, per control; no model cost | To the control result |
| Other | Other work | `cost_per_unit`, per started unit | From start to visible result |

An unrecognized name is allowed. For an import without a plan, the report
can infer the work unit from the adapter. For Code Review, define
`confirmed_findings` with `unit: count` and `sum` aggregation and record the
independently confirmed findings in the observations. The report divides
each arm's work cost by its measured count. A missing count or cost, or
zero findings, leaves the cost per finding unavailable.

### Claude Code controls

Runners should use OMP by default. If OMP is unavailable, stop and report
the gap; never launch Claude Code in its place. Request a Claude Code
control explicitly. Pass `--control-profile FILE` to report series with
`purpose: claude_control`. These use their own approved profile and thresholds.
For real OMP comparisons with a model, pass the
[role baseline registry](#approve-a-role-baseline) with `--baselines FILE`.
The report shows Claude Code
under “Zgodność z Claude Code”. Those controls do not contribute to any of
the four answers or to release readiness. The `claude-only-pass` example
shows a passing control alongside missing OMP baseline evidence. With only
Claude Code in the bundle and no scope, the answers are “Brak danych”,
“Nie da się porównać”, “Brak pomiaru kosztu; brak pomiaru czasu”, and
“Uruchom serię OMP.”

### Scope and release readiness

Pass `--scope FILE` to group OMP series by PR and record the other release
requirements. [`check --package … --scope-out FILE`](#release-package)
writes this file from verified evidence; prefer it to writing the entries
by hand. See `scope.json` in `package-one-blocker`. Use short labels
and factual notes. Do not put secrets or client content in this file:
titles, exemption reasons and requirement details can appear in the report.

| Field | Value |
|---|---|
| `kind`, `schema_version` | `"scope"` and the integer `1`. |
| `package` | `null` or an object with `name` and `version`, both nonempty strings. |
| `started_at`, `reported_at` | Each is `null` or an ISO 8601 timestamp with a time zone. If both are set, `reported_at` cannot precede `started_at`. These bound the elapsed time for checking the package. |
| `pull_requests` | A nonempty array. Each PR has the fields below. The listed order is used when choosing among blockers of the same status. |
| `pull_requests[].number`, `pull_requests[].title` | A unique positive integer and a nonempty title. |
| `pull_requests[].candidate_sha` | A full, lowercase 40-character Git SHA that the series should have tested. For upstream readiness, use the SHA after porting the change. |
| `pull_requests[].series` | An array of nonempty series IDs. Do not repeat an ID within one PR; the same series may be listed under several PRs. |
| `pull_requests[].exempt` | Optional nonempty reason, allowed only with an empty `series` array. The PR is shown as “Nie dotyczy”. |
| `requirements` | An array, possibly empty. Each entry has nonempty `name` and `detail` strings and `state` set to `met`, `unmet` or `unknown`. |

All fields except `exempt` must be present. Do not include additional fields.
A non-exempt PR is “Do poprawy” if any of its OMP series fails. Otherwise
it is “Brak danych” if a listed series is missing, there is no OMP series,
a series tested a different SHA, or its evidence is incomplete. If a
blocking PR has no selectable OMP series, the report points to the gap and
says “Uruchom próbę OMP dla tego PR-a.” It does not use another PR's measurements
to explain the block.

If a non-failing OMP series tested a different SHA from the `candidate_sha`
of any PR listing it, the package counts that series as “Nie da się porównać”,
even if it matches another PR that lists it. The comparison for the
mismatched PR keeps the available measurements visible without changes,
even when `result.json` says `comparable: true`. If that SHA mismatch is
the first blocker, “Powtórz próbę na SHA wskazanym w zakresie.” asks you
to repeat the trial on the SHA named in the scope.

Unlisted OMP series appear as “Poza zakresem” and still count toward the
overall status and quality. “Blokują:” names the failing units, or the
units with evidence gaps if none failed. The counts and “Zakres” still
show the rest, and the report points to the series that actually blocks a
PR. Without scope, the overall status uses the OMP series directly.

The report shows “Gotowość do wydania: gotowa” or “Gotowość do wydania:
zablokowana:” followed by the blockers, including every blocking PR in
scope order. It shows neither unless the scope
names a package and at least one requirement, every requirement has been
checked, and the result includes an OMP series. To be ready, every
requirement must be `met`, every non-exempt PR must be `OK`, and every
contributing OMP series, including those outside the listed PRs, must have
`release: eligible`, pass the comparison checks and not be preliminary.
Thus a failing, preliminary or one-pair model series can block readiness
even if the other PRs are ready. A simulated result is never release evidence:
the report can show its blockers but never says “Gotowość do wydania: gotowa”.

### Cost estimates

Repeat `--estimate FILE` to attach one `estimate` with a quote and coverage
snapshot per series. Duplicate series or malformed explicit estimates are
input errors, including estimates with a valid header but missing quote or
coverage fields. Use an estimate from the reported frozen plan and refresh
it after attempts settle. For a series in the result, the report checks
trial states and attempt counts against the execution, not just
`plan_sha256`. The report withholds spent, remaining and avoided amounts
and the forecast in these cases:

- “brak wyceny: plik dotyczy innego planu” — the estimate is for a different frozen plan.
- “koszt nieznany: wycena nie odzwierciedla wykonanych prób” — the snapshot does not match the recorded execution.
- “koszt nieznany: próby lub opłaty nie zostały rozliczone” — trials are running, ambiguous or invalid, or reservations are still outstanding.

The report can show an estimate for a series not yet present in the
bundle, but has no execution to match it against.

For several series without a package, the efficiency card summarizes
individual directions without averaging unlike work. It uses “Osobno dla
każdej roli” when every subject is a role and “Osobno dla każdej serii”
otherwise. With a package,
“Koszt i czas sprawdzenia paczki” shows the new cost of checking it only if
every OMP series has a usable spent amount. It shows elapsed package check
time and the estimated cost of missing trials separately. Missing amounts
are incomplete data, not zero. API charges and subscription work valued
at tariff remain separate. Look in “Zakres” for each series' forecast;
parallel forecasts are not added.

### Earlier results

Pass `--history DIR` to read `DIR/*/result.json`. The report ignores copies
of the current result and duplicate past results. Unreadable, unsupported
or malformed files are listed under “Pominięte pliki historii” with a
relative path and a diagnostic code, including files with a valid header
but missing result or decision fields.

“Historia” shows earlier series with the same purpose, variable and work
unit. It uses the current plan's first required quality metric throughout.
Rows with another metric profile or without that required metric show
`other_metrics`. A different set of required cases or repetitions, or
different frozen case settings such as the input, initial state, tools
or case limits, gives `other_cases`. A different level, split, stop limits,
test version or grader version gives `other_conditions`. Rows that cannot
establish a comparison, including model series with fewer than two pairs,
show `not_comparable`. These rows do not contribute a quality delta. A
baseline change is shown separately from the candidate's change against
its own baseline.

## Compare models by stage

Use `models` to see which models did better or worse at each stage of work,
what they cost, how long they took, and what is still unknown. `report`
checks recorded series against their own baselines and writes `result.json`;
`models` reads those results and recorded pilot decisions. It does not run
models or approve a release. It keeps whole configurations and preliminary
pilots separate from stage results and does not rank models across stages.

### Build the comparison

Generate a sample with fictional model names, then rebuild it from its
saved inputs to see how the CLI fits together:

```sh
out=$(mktemp -d)
sample="$out/models"
python3 scripts/av_eval_models_examples.py --out "$sample"

set --
for result in "$sample"/*/report/result.json; do
  base_dir=${result%/report/result.json}
  set -- "$@" --result "${base_dir##*/}=$result"
done
python3 scripts/av_eval.py models --definition "$sample/definition.json" \
  "$@" --root "demo=$sample" --out "$out/comparison"
```

For your own data, repeat `--result NAME=FILE` once per `result.json`.
Use those names in the definition's series references. Repeat
`--root NAME=DIR` as needed for pilot files. Either flag can be omitted
if there are no inputs of that type. Use a new or empty output directory
for changed inputs. Running the command again with identical outputs
leaves those files untouched.

| File | Contents |
|---|---|
| `report.html` | Standalone report in Polish with no external assets. Open it in a browser and choose **Print → Save as PDF**. The print layout uses A4 landscape. |
| `comparison.json` | Versioned comparison data for reuse in presentations. |
| `charts/<part-id>.svg` | Main-group charts for parts with series. `charts/configurations.svg` covers whole configurations when measured. The same charts are embedded in the HTML. |
| `report.sha256` | SHA-256 checksums of the HTML, JSON and SVGs. Run `shasum -a 256 -c report.sha256` from the output directory. |

Only the sample's `report/` directory is meant for sharing. Keep its
definition, pilot inputs, frozen configurations and intermediate reports
private. Those files can contain real model selectors even though the
measurements are fictional. The local QA server publishes only this
sample's `report/` at <http://127.0.0.1:8127/models/report/report.html>.

### Write the definition

All fields in the table are required unless marked optional. Vendor, model
and configuration IDs use lowercase letters, digits and hyphens. Keep IDs
unique within each list, and assign each selector to only one model.

| Field | What to set |
|---|---|
| `kind`, `schema_version` | `"model_report"` and the integer `1`. |
| `title`, `date`, `synthetic` | A nonempty title, a `YYYY-MM-DD` date and a boolean. Set `synthetic: true` only for sample data. All inputs must agree with this flag. |
| `approval` | `null` for draft descriptions, or `{"date", "ref"}` with a `YYYY-MM-DD` date and a reference to the owner's approval of those descriptions. This is not a trial or baseline approval. |
| `vendors` | Nonempty list of `{"id", "name", "producer"}` in column order. `name` is the column heading; `producer` is the full company name. |
| `models` | Nonempty list of `{"id", "name", "vendor", "selectors"}`. Use a display name of at most 24 characters, a vendor ID and a nonempty list of recorded selectors. |
| `stages` | Exactly one object for each stage ID: `planning`, `plan_check`, `coding`, `code_review`, `findings_check`, `test_planning`, `app_testing`, `coordination`. Each object has the fields below. |
| `stages[].id`, `stages[].example`, `stages[].success`, `stages[].typical_error`, `stages[].checked_by` | Use a stage ID and text or `null` for the example, success criterion and typical error. `checked_by` is a list of distinct values from `test`, `person`, `model`; use `[]` if not established. |
| `stages[].lineup`, `stages[].current` | `lineup` lists the models planned for this stage as `{"model", "note"}`, without repeating model IDs. Use `null` when there is no note. `current` is the ID of the model used today; it must appear in `lineup` and be the baseline model for the first series in every part that has one. |
| `stages[].parts` | Nonempty list of `{"name", "gap", "measures", "series"}`. Give different work separate parts when the results should not be combined, for example API tests and browser tests. Names must be unique within the stage and may be `null` only for a single part. |
| `configurations` | `{"gap", "measures", "items"}`. Each item has `{"id", "name", "description", "series"}` and describes a complete set of roles, not a single model. The first series across `items` must compare against the current set, not against a listed configuration. Use `items: []` when no configurations are planned. |
| `gap`, `measures`, `series` | A note on missing evidence (or `null`), a map from required quality metric IDs to reader-facing labels, and a list of `{"result", "series_id"}` with optional `label`. Use `series: []` for a part or configuration without recorded series. `label` names the whole [comparison group](#read-ratings-and-groups), not the series: set it on the series of that group listed first in the definition. Labels on the group's other series are not shown. For a separate group, the label replaces the difference text in the overview; the details still list the differences. |
| `pilots` | List of `{"name", "root", "decisions", "trials"}` or `[]`. `root` names a `--root` directory. `decisions` is a relative path, and `trials` is a nonempty list of relative paths under that root. |

The report prints descriptions, labels and pilot names from the
definition verbatim. It also prints `--result` names and the file names
of pilot decisions and trials, without their directories. None of these
may contain code, private project or repository names, or text from
closed tasks. Review the output before sharing it; reports built from
real data also include model selectors in their technical data.

### Read ratings and groups

A series is rated from the required quality metrics and thresholds in its
frozen plan:

- `worse` if any required quality metric regressed beyond its threshold,
  even if another improved. Exhausting retries can give `worse` when the
  reliability threshold fails; an interruption alone is not such a failure.
- `better` if at least one required quality metric improved beyond its
  threshold and the rest were within tolerance or also improved; `same` if
  all were within tolerance.
- `insufficient` if the evidence cannot establish a rating, for example
  because the series was interrupted or there were too few assessed pairs.

The main number is the first required quality metric other than
`unfinished_rate`, or `unfinished_rate` if it is the only one. Cost and
waiting time do not determine the rating. Missing measurements are not
zero. A cost comparison needs measured costs on the same basis and in the
same unit; tariff estimates also need the same known tariff version.

Each part's first series sets the main group. A different role, baseline,
required cases, repetitions, retry policy, assessment (including the judging
profile), thresholds or trial conditions keeps a series out of that group.
Separate groups show why; a model tested only in one of them is marked as
such, rather than as untested in the overview. A qualifying direct
comparison appears in the stage details instead.

Different reasoning settings are separate variants. To count several
series as observations of one variant in a group, keep the same effective
arm configuration, not just the same model name and reasoning setting.
The series stay visible individually. If their decisive ratings agree,
the variant keeps that rating; if they disagree, the report marks the
result mixed and leaves the relevant best or worst answer unresolved.
With no decisive rating the result is insufficient. Costs come from the
latest decisive series supporting the combined rating. If the current
model is the other side of a cost comparison, use its measurement from
that same series, not its range across the group. When at least three
candidates have decisive ratings, the report asks for an independent
confirmation of the best candidate's advantage if one is still missing.

### Compare two candidates directly

When several candidates beat the current model or several do worse,
the report does not pick the best or worst by comparing their gaps against
that baseline. A candidate needs an unambiguous head-to-head advantage
(or disadvantage for worst) against each rival for that spot. One metric
improving and another regressing does not settle a head-to-head result.

Both arms must exactly match candidate arms from the main group, including
the frozen configuration, experiment profile, role assignments and routes.
The required cases, assessment and retry policy must match. Only the
baseline, repetitions and thresholds may differ from the main group.

To collect this evidence with a real [baseline registry](#approve-a-role-baseline):

1. Compare both candidates against the current approved baseline. Run
   `av_eval.py report --baselines` with the registry still pointing to that
   baseline and keep both `result.json` results.
2. Separately calibrate one candidate's arm and obtain owner approval to
   activate it as the new baseline for the same target and variant. The
   original approval does not cover this arm or authorize this work.
3. Run the other candidate against the new baseline. Save its `result.json`
   while that baseline is active.
4. Restore the original approval with `baseline switch`. Add the saved
   results to the same part in the definition, listing a series against the
   original baseline first. `models` reads these snapshots; rerunning
   `report` for a series against an inactive baseline would give
   `superseded_baseline`.

### Include recorded pilots

A pilot answers whether a model is worth further testing; it does not count
as a full series. Use one decision per candidate arm and role, with as many
candidates in that role as needed. A follow-up pilot reusing baseline trials
must list its own `trials.jsonl` **and** the first pilot's trial file in its
`trials` list. Mark runs repeated only to check for changed conditions as
controls.

| File | Fields the report reads |
|---|---|
| `decisions.json` | Array of objects with `role`, `candidate` and `baseline` (arm IDs), `verdict`, `pairs` (arrays of `[task, rep]`), `conditions`, and `reliability_failures` (list of strings, counted but not printed). Optional `complete_pairs` lists positive repetition numbers for complete sets; the report counts these separately from `pairs`. |
| `decisions.json` → `conditions` | Object keyed by `recall`, `n_invalid`, `rubric_mean`, `blockers`, `hidden_test_passed` or `points`. Each value is either `null` or `{"candidate", "baseline", "holds"}` with numeric measurements and a boolean saying whether the threshold held. |
| `trials.jsonl` | One JSON object per line. `role`, `arm`, `task`, `rep` and `attempt` identify a trial. The report skips controls with `rep: 0` or `stage: "control"`; `stage` is optional. Use positive integers for `rep` and `attempt` on measured trials. Supply `model` as `selector:reasoning` (split at the last colon), `outcome`, and `finished` as a `YYYY-MM-DD` date or ISO 8601 timestamp with a time zone. Give `cost_list_usd` and `wall_s` as numbers if measured; omit them or use `null` for missing values. Add `"synthetic": true` to sample trials only; omit it for real trials. |

Role values are `plan`, `impl`, `review` and `qa`, for planning, coding,
code review and application testing. Use verdicts `warto dalej testować`,
`nie warto` (or `odpada`), and `za mało danych`. A tested model not named
as either arm of any decision for the role is shown with insufficient
pilot data.

Identical trial records count once. An unmarked repeat with the same key
but different content stops the report with `identity_conflict`. For pilot
means, take the latest attempt other than `harness_failure` on each side of
each listed pair, average the repetitions within a task, then average the
tasks. If a measurement is missing, its mean is unavailable. The report
still counts failed attempts; a reliability failure can also be a completed
attempt rejected by a pilot rule.

### Fix input errors

The command exits `0` on success or `2` on an input or output error.
If the diagnostic has a code (`code: field`), use the field to locate the problem.

| Code or message | What to do |
|---|---|
| `invalid_json`, `duplicate_key`, `non_finite` | Fix the JSON or JSONL syntax, remove repeated keys and use finite numbers. |
| `unsupported_version` | Use a version 1 definition and results from a compatible `report` command. |
| `missing_field`, `unexpected_field`, `invalid_field` | Match the schema and allowed values above. Provide results with frozen plans, put `omp_quality` series of kind `model` or `role` in stage parts, and put kind `configuration` under configurations. Use distinct `NAME=PATH` aliases for each repeatable flag. |
| `duplicate_id` | Remove duplicate IDs, selectors, series or plan references, repeated task–repetition pairs, or repeated decisions for the same candidate arm and role within one pilot. |
| `missing_series`, `unlisted_series` | Check `--result` aliases and `series_id` values. Include every eligible series in the supplied results, even if a candidate lost. |
| `unknown_model` | Map each recorded model selector to a catalog entry. |
| `lineup_mismatch` | Put stage candidates in `lineup` and make sure each part starts with the `current` model as its baseline. For configurations, list a series against the current set before any comparison between listed sets. |
| `missing_label` | Add a reader-facing label in `measures` for each required quality metric. |
| `threshold_mismatch`, `measurement_mismatch` | Regenerate `result.json` from attempts and rules that match the frozen plan, including the case and repetition matrix. Do not edit the aggregates or thresholds in the result. |
| `identity_conflict` | Mark control repeats with `rep: 0` or `stage: "control"`; unmarked repeats under the same key must be identical. Supply the original pilot's trial file if using its baseline. Check for missing trials for a decision's pairs or different setups being treated as one model variant or configuration. |
| `mixed_synthetic` | Keep sample inputs and real evidence in separate reports with the matching `synthetic` flag. |
| `evidence_missing`, `unsafe_path` | Supply readable pilot files using root names from `--root` and relative paths that stay inside those directories. |
| `occupied_output`, `protected_input` | Use a fresh `--out` directory. Do not put an output over an input or use symlinks for files or subdirectories in the output tree. |
| `File operation failed: …` | Check that the `--definition` and `--result` paths exist and are readable and that `--out` is writable. This message does not name the file. |

### Reuse the results in a presentation

Use `comparison.json` as the source: `overview` gives the rows and model
blocks by vendor, including separate groups. In `overview` and `pilot.rows`,
a block's `current` flag identifies the model used today at that stage.
A reference in a separate group can still be the current model.
Use each measurement's `display` text for the numbers as shown, including units, ranges and missing
values. Use `stages[].parts[].summary` or `configurations.summary` for the
best, worst, cost and open questions, and `glossary` for plain-language
definitions. Take the matching `charts/*.svg` directly from the output
rather than redrawing the bars from rounded display values.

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
dependencies first, then runs selection, tests and replay without network
access. For pull requests it writes the [trial selection](#choose-trials-and-check-readiness)
to the job summary, even if a later test or replay fails. A path listed
under **No rule** fails the job. A new file without a rule already fails
the tests, so replay does not run. If `select` cannot classify a changed
`modelRoles` recommendation, the workflow reports the selection failure
only after the tests and replay run. CI runs L0 against the PR's base SHA
but does not check private evidence. A push to `master` runs only the
tests, with no selection or baseline comparison.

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
| `code-review.silent-auditor` | One auditor's defect is missing while another auditor's finding is present. | The report keeps both findings. | `extract-issue-ids.sh`, with fixture checks on IDs and locations | How a changed auditor behaves, or what `/fix-all` selects |
| `qa.pass-without-evidence` | The tester says PASS in prose without a `qa-results` block. The scenarios are skipped. | Structured results record the expected HTTP status and the scenarios pass. | `qa.py` ingestion, verdicts and reporting | Whether an HTTP response actually occurred or a live tester would record it |
| `qa.pass-without-status` | Structured results say PASS with `observed_status: null` where the plan expects an HTTP status. The scenarios are skipped. | The results record the expected status and the scenarios pass. | `qa.py` ingestion, verdicts and reporting | Whether the recorded status was actually observed |
| `qa.skip` | A skipped scenario stays visible and lowers confidence. | Completed scenarios pass with high confidence. | `qa.py` ingestion, verdicts and reporting | Which scenarios a live tester can run or why an endpoint was unavailable |
| `delivery.diagnosis-without-evidence` | A diagnosis cites missing evidence and closes an unsupported hypothesis. | The report cites existing evidence and leaves the unresolved hypothesis open. | `debug_report.py` report checker | Whether the evidence is true or a live diagnosis finds the root cause |
| `delivery.fixed-without-check` | A report says `fixed` although its affected checks did not run. | Every required check passed. | `debug_report.py` report checker | Whether the reported checks were executed or the fix removes the cause |
| `evaluation.model-after-limit` | A retry uses another model after a limit and does not qualify as comparable evidence. | The retry stays on the requested model. | `scripts/eval_evidence.py` and the result builder | Which model a live harness calls or whether a provider enforces the limit |
| `evaluation.resume-billing` | A resumed run has two settlement records with different amounts. | Identical repeated records count once. | `scripts/eval_adapters.py` and the result builder | What the provider charged or whether a live run resumes correctly |
| `evaluation.edition` | A Claude Code attempt is offered as OMP evidence, with identical answer bytes. | The attempt matches the planned OMP edition. | `scripts/eval_result.py` arm comparison | Which harness answers better or whether a recorded identity is genuine |

Each pair targets one kind of failure. L0 shows that the checks reject its error recording; it does not measure how often a live agent makes such an error.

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
| `rules_changed` | Paths that change trusted replay rules, recordings or the evaluation code that grades the run. |
| `model_trial` | One `{path, reason}` per changed path and selected non-L0 trial. `reason` is the trial ID from `scripts/eval_select.py`, without a role suffix. |
| `unknown_paths` | Changed paths the trial selector could not classify. These are reported separately and do not change L0's own outcome. |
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

L0 records `code-review-eval` for changes the
[maintainer's Claude Code eval](../CLAUDE.md#code-review-eval) loads,
`plan-review-replay` for changes that need the
[maintainer's Plan Review replay](../CLAUDE.md#plan-review-eval), and
`plan-review-reviewers` for changes to reviewer inputs or the recommended
`advisor`. It also lists selected release and informational trials. These
rows explain what else the change needs; L0 does not run or verify those
trials. OMP-only source changes do not trigger the Claude Code review eval.

### Readiness and additional recordings

For Readiness, run the script and rules from a trusted checkout outside the
candidate repository. For Plan Review controls, run the `bun install` command
above in the trusted checkout, not in the candidate repository. Pass explicit
revisions:

```sh
out=$(mktemp -d)/l0
python3 /path/to/trusted/av-marketplace/scripts/av_l0.py run \
  --repo /path/to/candidate --base "$BASE_SHA" --head "$HEAD_SHA" --out "$out"
```

Do not limit this run with `--control`: `check --l0` needs every control of
each required module and reports `controls_missing` when one was left out.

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

## Choose trials and check readiness

`select` explains what a change needs. `check` verifies local evidence for
those requirements without running trials or making model calls. For
readiness, run the scripts from a trusted checkout. If the candidate is in
another checkout, pass `--repo "$candidate"` to each command. A subdirectory
also works: `--repo` resolves to the repository root. Both commands read
commits, not working-tree edits. With `--base` and `--head`, selection
compares their merge base with the head.

```sh
python3 scripts/av_eval_ready.py select --base origin/master --head HEAD
python3 scripts/av_eval_ready.py check --base origin/master --head HEAD --stage pr \
  --l0 "$l0" --index "$index" --baselines "$registry" --root "eval=$evidence_root" --out "$out"
python3 scripts/av_eval_ready.py check --package "$package" --stage release \
  --l0 "$l0" --index "$index" --baselines "$registry" --root "eval=$evidence_root" \
  --out "$out" --scope-out "$scope"
```

`select` prints Markdown with the affected roles, reasons, paths and cost
units. Use `--out FILE` to also save the selection as JSON. It exits `1` for
a path it cannot classify (shown under **No rule**). Fix unreadable
`modelRoles` rows in the recommendation documents. If no rule matches the
path, add one in [`scripts/eval_select.py`](../scripts/eval_select.py) rather
than assuming the path needs no trial. **No evaluator** is different: the
path has a rule, but no trial covers it.

`check` writes readiness JSON and prints a Markdown summary, with suggested
commands in code blocks below each unit's table. When the candidate is in
another checkout, the suggested L0 command already includes `--repo`. Run it
from the trusted checkout. `check` exits `0` for `PASS` or `NOT_REQUIRED` and `1` for `FAIL` or
`INCOMPLETE`; the JSON is written in either case. Invalid input or an
execution error returns `2`.

`check --baselines FILE` takes the approved OMP `baseline_registry`.
Omit it only if you have no registry, because
[that changes which evidence counts](#when-a-baseline-is-required).
The Markdown summary shows OMP quality by target; the JSON written to
`--out` includes:

- `units[].omp_quality.targets`: `missing` when a target has no active
  baseline, `unconfirmed` when its required variants lack verified evidence,
  and `confirmed` when every variant has a decision (`checked`, `reused` or
  `regression`). A confirmed regression is still a regression. The
  aggregate `state` is the weakest target state, or `not_applicable` when
  no selected trial runs in OMP.
- `units[].requirements[]`: for an active `any` baseline, one comparison
  against its ID covers both modes. With a mode-specific baseline, both
  `manual` and `automated` need evidence against their own active IDs.
  If only one baseline is active, the other mode stays `missing` with
  `no_approved_baseline`. Read `variants` for the individual states,
  `variant_reasons` for the reasons and `variant_next` for suggested actions.
  The overall requirement takes the weakest result, and its `basis` is that
  mode's evidence alone. If a failed absolute acceptance on matching inputs
  overrides that result, even from an inactive baseline, `basis` is the
  failure's evidence instead. `variant_basis` holds the evidence chosen for
  each mode and has no entry for a `missing` mode.
- `units[].requirements[].rejected`: evidence not chosen as the basis.
  Evidence for a different baseline is listed as `other_baseline` unless it
  records a failed absolute acceptance on matching inputs. That failure keeps
  its own state and reason if verified or if its proof is missing or changed.
  The Markdown summary shows those entries but omits other `stale` entries
  and unused passing evidence.
- `units[].unverified`: non-blocking requirements whose state is not
  `checked`, `reused` or `regression`, each with a `why_open` reason.

### When a baseline is required

`check` compares an evidence entry's `baseline_id` only when the registry
passed with `--baselines` has an entry for its target, active or withdrawn.

- When a baseline is active, evidence must name the active ID for its
  mode. Other evidence is listed as `other_baseline`.
- When every baseline for a target is withdrawn, the target is `missing`
  with `no_approved_baseline`, whatever comparative evidence is supplied,
  until another baseline is active.
- When the target has no entry or `--baselines` is omitted, `check` judges
  index evidence without checking its `baseline_id`. The requirement can
  be `checked` while `omp_quality` still lists an OMP target as `missing`.
  Without the registry, evidence against a superseded or withdrawn
  baseline also counts.

A verified failed absolute acceptance on the same inputs can still decide
the requirement (`regression`), even if it was recorded against another
baseline or every baseline is withdrawn.

### Trials

`TRIALS` defines what each trial proves; `RULES` and `ROLE_TARGETS` determine
when it is selected. An evidence target is `trial:role`, for example
`qa-scenario:be-tester`. A `pr` check gates merge; a `release` check also
gates staging and release packages. Both show selected trials that do not
block at their stage.

| Trial ID | Blocks when selected | Selection and acceptance |
|---|---|---|
| `l0` | Merge and release | On paths marked for L0 or without a rule. Every required control must accept its valid recording and reject its error recording. |
| `code-review-eval` | Merge and release | `plugins/code-review/` except `tests/`, a manifest change that only raises the version, and the files that only `/code-review:overview` uses. The eval turns the change overview off, so in those files only changed frontmatter counts; other edits appear under **No evaluator**. The maintainer's Claude Code comparison must pass. |
| `plan-review-replay` | Merge and release | `omp/native/plan-review/` except `tests/`, or a changed `advisor` recommendation. Replay must pass on every recorded segment. |
| `plan-review-reviewers` | Merge and release | Changed reviewer prompt, arguments, timeout or reviewer invocation, or a changed `advisor` recommendation. The OMP reviewer comparison must pass. |
| `delivery-scenario` | Release | Changes to Delivery and developer instructions, orchestration, runtime manifests or the relevant model recommendations. Every required case and repetition must pass its independent acceptance check. The scenario installs the Python, Frontend and PHP Developers. Rust Developer instructions select only `l0`, and their generated text appears under **No evaluator**. |
| `debug-scenario` | Release | Changes to debug instructions, Delivery's plan format, runtime manifests or the relevant model recommendations. Every required case and repetition must pass its independent acceptance check. |
| `qa-scenario` | Never | QA instructions or model recommendations for the affected QA roles. Every required case and repetition must pass its independent acceptance check. |
| `planning-scenario` | Never | Changed planning prompts or `plan` recommendation. Every required case and repetition must pass its independent acceptance check. |
| `fix-hidden-tests` | Never | Changed `/fix` instructions or relevant model recommendations. Independent hidden tests must pass and the fix must preserve the existing tests. |
| `full-flow` | Never | Changed review, QA or Delivery handoffs. Every required case and repetition must pass its independent acceptance check. |
| `role-decisions` | Never | Changed review agent instructions or models for affected roles. A blind comparison against the approved baseline must pass. |
| `code-review-omp` | Never | Changed OMP review instructions or relevant model recommendations. A blind comparison against the approved baseline must pass. |

The two maintainer comparisons require every case with its runs and current
judgments, a passing blocking rule, and no regression beyond a measured
A/A threshold unless waived. QA and fix trials remain informational under
the current release rules. A baseline for `fix-hidden-tests:fix-auto`
covers the fix agent, not the whole `fix-hidden-tests:fix` workflow.
Planning and full-flow trials are informational because no tool runs them
on a candidate revision yet. Role decision comparisons are informational
because the full review series already gates the pull request. The
`code-review-omp` case set still lacks a confirmed clean change or false alarm.

For trials marked `absolute` in `TRIALS`, readiness still requires every
required candidate repetition to pass its independent acceptance check.
A comparative report can pass when a failure stays within the approved
threshold; that does not satisfy absolute acceptance. The separate
`omp_quality` status does not block by itself. AVH-113 determines whether
to change these release rules.

L0's replay selection is deliberately broader than the `l0:rules` requirement.
For example, L0 runs all modules for a root README change even though
readiness requires none. `check` needs evidence for every candidate control
in the required modules, but gaps in the baseline or failures in additional
controls can affect L0's own outcome without deciding that requirement.
For reusable readiness input, run L0 with the exact merge base and a
committed `--head`; a dirty working-tree run does not qualify.

### Reading a readiness decision

| State | Meaning |
|---|---|
| `checked` | Valid passing evidence on the requested revision. |
| `reused` | Valid passing evidence from another revision with identical trial inputs. |
| `missing` | No evidence was supplied for the target or, when [a baseline is required](#when-a-baseline-is-required), against its active baseline (`no_evidence`). It is also `missing` (`no_approved_baseline`) when every baseline of the target is withdrawn, or for a mode without an active baseline while the other mode has one, unless an absolute acceptance failed on the same inputs. |
| `stale` | Code inputs, Git base or model configuration do not match, or the required configuration was not recorded. Rejected evidence for a different baseline is listed as `other_baseline`, except for failed absolute acceptance on matching inputs with verified, missing or changed proof. |
| `incomplete` | The scope, verdict or required controls are incomplete. |
| `regression` | Applicable evidence failed. An allowed metric waiver leaves this state visible but satisfies the requirement. |
| `error` | The evidence cannot be verified, for example because a file is missing, a checksum differs or the edition is wrong. With the reason `recommendation_conflict`, the problem is in these model recommendation documents instead: they disagree on a role the trial uses, or a `modelRoles` row is unreadable or repeated. Correct `docs/oh-my-pi.md` or `docs/plugins/plan-review.md` and run `check` again before you rerun the trial. |
| `not_applicable` | No changed path selects this trial. |

| Outcome | Meaning |
|---|---|
| `PASS` | All blocking requirements for the stage are met. Non-blocking work can remain. |
| `FAIL` | A blocking trial has an unwaived regression, or a package prerequisite is `unmet`. This takes precedence over gaps. |
| `INCOMPLETE` | An empty change, unknown path, unsatisfied blocking requirement or unknown package prerequisite prevents a decision. |
| `NOT_REQUIRED` | The known change selected no blocking trials for this stage. This does not imply that anything was tested. |

Evidence must match the trial's edition and effective inputs. The verifier
compares those inputs at the tested commit and candidate head, and rejects
evidence if the target tip has different inputs from the merge base. Inputs
can be whole files or parts of files, like the Plan Review reviewer prompt
and invocation. Prompt fingerprints include local declarations referenced
by simple `${NAME}` interpolations, such as the round limit or the reviewer's
plan body. When a declaration cannot be identified unambiguously, the
fingerprint uses the whole file. Delivery's identity includes the plugins
it installs and the native Plan Review inputs that generate its plans.
Debug's includes the whole generated OMP edition and the marketplace it
installs from.
Their runtime manifest checks keep fields that affect what is installed or
loaded, such as a plugin source or extension entrypoint. Pure version,
description or category edits do not select a scenario through those
manifests; a version boundary that changes how the pilot obtains its plan
is a runtime change. For OMP trials, the relevant recorded role models
must match the candidate's recommendations, including reasoning levels
where specified. Evidence also becomes stale if a recommendation for one
of those roles changes between the merge base and the target tip. `check`
reads the recommendations from the first YAML `modelRoles` block in each of
[`docs/oh-my-pi.md`](oh-my-pi.md#recommended-models) and
[`docs/plugins/plan-review.md`](plugins/plan-review.md#setup). Both blocks
must name the same model, including any reasoning suffix, for each role
they share. For L0, `check` verifies the result against the saved
execution evidence, trusted recording index and Git tree fingerprints for
both exact revisions; it does not trust `l0.json` alone.

Waivers apply only to metric regressions in `code-review-eval` and
`plan-review-reviewers`. If any reason on a `FAIL` does not name one of its
regressed metrics, the failure cannot be waived. Each regressed metric needs
a nonempty maintainer reason: record `Eval waiver: <metric>: <reason>` in the PR body and pass
`--waiver 'METRIC=REASON'` for each one to a PR check. In a release package,
every PR that selects the affected comparison must carry the waiver for
that metric. No waiver or passing rerun can hide a non-waivable failure on
the same inputs. This includes a failed absolute acceptance recorded against
another baseline: approving, restoring or withdrawing a baseline does not
retire it. If a run on matching inputs records a failure but its proof is
missing or has changed, the requirement stays in `error` rather
than passing. An unresolved blocking requirement yields `INCOMPLETE`
unless a verified regression or another failure takes precedence. Readiness
includes the selected evidence's recorded reasons in both JSON and Markdown.
Reasons on a `PASS` can be notices and do not change the result. The Markdown
report shows evidence rejected as `other_baseline`, and other rejected
evidence that neither passed nor was `stale`. Keep the PR-body disclosures from
[`CLAUDE.md`](../CLAUDE.md#code-review-eval): comparison and replay file
references and verdicts, the replay's lost blocker count, and the
not-evaluated note for OMP-only changes to the review sources named there.
`check` verifies evidence, not the contents of the PR body.

### Local evidence index

Supply the trusted maintainer-produced `evidence_index` with `--index`.
It has `kind: "evidence_index"`, `schema_version: 1`, and arrays `entries`
and `runners`. The index is a trust input, not a way to turn an arbitrary
PASS report into proof. Keep it and the referenced files outside the
repository.

| Entry fields | Value |
|---|---|
| `id`, `target`, `edition` | Unique evidence ID, selected `trial:role` other than `l0:rules`, and `claude`, `omp` or `none` as required by the trial. L0 uses `--l0` instead. |
| `candidate_sha`, `baseline_id`, `completed_at` | Full 40-character candidate commit, approved comparison baseline ID and UTC completion timestamp. |
| `configuration` | `roles` maps role names to the model selectors recorded for the run, with reasoning suffixes when recorded. `models` and `harness` are lists of strings. |
| `scope`, `acceptance` | `scope` has boolean `complete` and text `detail`. For trials requiring individual successes, set `acceptance` to `{required, passed}` with integer counts (`0 <= passed <= required` and `required > 0`); otherwise set it to `null`. |
| `verdict`, `blocking_failed`, `regressions`, `reasons` | `PASS`, `FAIL` or `INCOMPLETE`, a boolean for blocking-rule failure, and lists of regressed metric IDs and reasons. |
| `files` | Nonempty list of `{root, path, sha256}` references, optionally with `selector`. Use root aliases supplied via `--root NAME=DIR` and relative paths. The verifier checks the referenced bytes. |

A runner entry has a `target`, a `command`, `maximum_usd` (or `null`
if unknown), `excludes` (a list, for example costs quoted separately) and
`approval_ref` (or `null`). For an OMP target, `variant` is optional and
defaults to `any`. Runner entries must be unique by target and variant;
a suggestion for one mode uses only a runner for that mode.
Give either `duration_s` with ordered `low`,
`expected` and `high` estimates in seconds, or `duration_reason`. Optional
`configuration` has the same fields as in an evidence entry. If an OMP
runner supplies `configuration`, its `roles` must include every role that
`ROLE_TARGETS` maps to the target and that the candidate's docs recommend,
each with the recommended model. A missing role or a model mismatch is
reported as `runner_incompatible`. Delivery must always supply
`configuration`, including `executor`. A reviewer runner must include
`{advisor}` in its command. `check` inserts it only if there is exactly
one recommended advisor selector and it matches `[A-Za-z0-9._:/@+-]+`;
otherwise it reports `runner_incompatible` and does not suggest a command.
Runner commands may also use `{head}`, `{base}` and `{merge_base}`. A quote
or suggested command does not start a run.

`check --bundle FILE --baselines FILE` rebuilds the comparison from its
evidence. For targets accepting bundles it uses the active baseline's
holdout contract: the exact cases, repetitions, stop policy and rules.
A series without a matching active baseline entry appears under
**Ignored evidence** as `no_trial_contract`, unless its only recorded reason
is `superseded_baseline` and it failed absolute acceptance. That failure is
checked against the series' original approved holdout contract and does not
count as an active comparison. Calibration comparisons, synthetic bundles
and Claude Code controls cannot confirm OMP readiness.
If a matching holdout series is incomplete but resumable, pass its
`--estimate FILE` to show the cost and time of missing trials when the
estimate matches its plan and covers the missing work.

### Release package

`check --package` needs Git 2.40 or newer because it replays each source
pick with `git merge-tree --merge-base`. If the repository's own Git config
defines a merge driver, the check stops with `package_mismatch: git merge drivers`.

A `package` document (`kind: "package"`, `schema_version: 1`) contains:

| Fields | Value |
|---|---|
| `name`, `version` | Package name and release version. |
| `upstream_base`, `fork_head`, `base`, `head` | Full commit SHAs for the upstream starting point, the fork tip holding the source picks, the package base and the final applied tip. `base` must descend from or equal `upstream_base`; it can include earlier packages. |
| `pull_requests` | Ordered nonempty list of `{number, title, waivers, picks}`. `waivers` maps metric IDs to reasons for that PR. Each PR has a nonempty ordered list of `{source_sha, applied_sha, adapted}` picks. |
| `requirements` | List (possibly empty) of external checks such as CI. Each row has `name`, `state` (`met`, `unmet` or `unknown`) and text `detail`. |

A source pick has one parent, is reachable from `fork_head`, and appears
only once. The non-null applied SHAs must match the first-parent chain
from `base` to `head` in order, and each applied commit has just the current
package tip as its parent. Use `adapted: null` for an exact tree match on
replay. `applied_sha: null` is valid only when the replay succeeds without
changing the previous tree, and it also requires `adapted: null`. If the
applied tree differs from the replay or the replay conflicts, provide a
real applied commit and a nonempty reason in `adapted`. That commit must
change at least one path and may change only paths in the source pick.

`check` selects requirements from each PR's applied range and from the
whole package range. It verifies all of them against the final package
head. For `--l0` use the package's `base` and `head`; for `--index` and
`--root` use the same trusted evidence inputs as for a PR check.
`--scope-out` with `--package` also writes a scope document with external
checks, blocking requirements and PR coverage. Pass it to `av_eval.py report`
with [`--scope`](#scope-and-release-readiness).

## Before the first attempt

Use the files from [Try the contract](#try-the-contract) to freeze a
synthetic comparison:

```sh
python3 scripts/av_eval.py freeze --catalog "$out/demo/catalog.json" \
  --profile "$out/demo/profile.json" --plan "$out/demo/plan.json" \
  --out "$out/frozen.json"
```

For a real OMP comparison with a model, supply your own catalog and plan
and export the active role baseline's profile for `freeze`. Keep all
three source files and use the registry for `report`; a profile with
`approved: true` does not replace it. See
[Approve a role baseline](#approve-a-role-baseline).

`freeze` creates a new file, never overwrites a plan and never starts a
trial. Approval is a trust input, not a signature. The comparator does not
read current model settings. An absent baseline, missing evidence or a
stale version cannot be repaired by consulting today's installation.

Each document has numeric `schema_version: 1` and a `kind`. SHA-256 values use lowercase hex. A file reference hashes its exact bytes. Document hashes use compact, sorted-key UTF-8 JSON with array order preserved. Git revisions are full 40-character hashes.

- `catalog`: `catalog_version`, `families` (one `family_id` → `split` assignment), `cases`. Use one stable family across versions and mutations of the same defect. `work` is for iteration, `calibration` for setting thresholds, `holdout` for closed confirmation. Reusing an input or family across splits invalidates the comparison. Each case records `task_id`, `case_id`, `family_id`, their respective `_version` fields, `source_id`, `consent`, `initial_sha` or `initial_state_sha256`, `input_sha256`, `tools`, named numeric `limits`, `expected` and `does_not_prove`. Use short assessment criteria, never client text. Only `public` and `local_only` allow use; `denied` cannot be selected.
- `profile`: `profile_version`, `approved`, `baseline` and `metric_profiles` keyed by ID. Comparisons require `approved: true`, a `quality_baseline_id` and a populated `baseline`. The quality baseline is distinct from the plan's `git_base_sha` and `candidate_id`/`candidate_sha`, and from each case's initial state. `baseline` and `candidate` have `edition`, `harness_version`, `revision`, `plugins` keyed by name with `version`, `sha256` and optional `instructions_sha256`, shared `instructions_sha256` and `config_sha256`, `test_version`, `grader_version`, `uses_model`, `roles`. Each role has `role`, `requested_model`, `reasoning`, `producer`, `operator`, `billing_source`. Model-free checks use `uses_model: false`, `roles: []` and no invented model.
- `plan`: `series_id`, `goal`, explicit process `level` (L0 through L3, independent of `source_level`), `purpose`, `git_base_sha`, `candidate_id`, `candidate_sha`, `candidate`, `metric_profile_id`, `split`, `cases` and `stop`. Each case selection names its ID, version, unique `repetition_ids` (strings) and `scope` (`required` or `informational`). Comparisons also require `quality_baseline_id`, `variable` and `rules`. Both arms owe the same pairs. Optional `calibration` entries in comparisons are informational and come only from calibration families.
- `execution`: optional `{agent, mode}` in the plan; required for a role baseline candidate or a comparison against an approved role baseline. Name the concrete agent, not its model role, and set `mode` to `manual` or `automated`. A workflow target without a supported single agent gives `unsupported_target`.
- `experiments`: one `{profile, uses}` entry per work arm (`baseline` and `candidate`, or only `candidate` for `single_arm`). Required for approved role baseline comparisons, `role`, `harness` and `configuration` comparisons and OMP `single_arm` plans (`missing_experiment` otherwise). Also required when a work arm or judge uses a restricted model (see [Experiment profiles](#experiment-profiles)). Each `profile` is an [experiment profile](#experiment-profiles); `uses` lists the unique role or agent override names expected to make model calls. A model-free arm uses `[]`. For model-backed judging in a `single_arm` or experiment-backed plan, supply a separate `judging` entry with its own profile and `uses` (`missing_experiment` otherwise). The judge's routes and data restrictions are checked before pricing, and its own profile governs settlement whether it judges per trial or per case.
- `stop`: `max_attempts_per_repetition`, `time` and `cost`. Use `null` for no limit, otherwise `{amount, unit}` (time in `s`) and `basis` for cost. `frozen_plan` expands cases and metrics, saves assignments, differences, profile, UTC `frozen_at` and input hashes. `plan_sha256` excludes itself. Keep this value on every attempt; a new plan is not a continuation of an old series.

| `purpose` | What it measures |
|---|---|
| `omp_quality` (default) | An OMP comparison against the approved OMP quality baseline. |
| `claude_control` | An explicitly requested Claude Code comparison with its own approved profile and thresholds. It never authorizes an OMP release. |
| `single_arm` | An OMP calibration or connection check, OMP holdout or broken-version evidence, or an explicitly requested Claude Code check without an approved baseline. Only `candidate` runs. Use `split: calibration` or `split: holdout`; `work` gives `split_conflict`. The series measures metrics without a comparative verdict. |

For a comparison, `variable` has `kind` and `name`. If the plan includes
experiments, the two work arms must have the same `uses` list.

| `kind` | What `name` can change |
|---|---|
| `plugin` | One named plugin and its release revision. If experiments are supplied, both arms must use identical experiment profiles. |
| `model` | One named role's model selector and supply chain, without changing its reasoning. With experiments, the route can differ only in `operator` and `billing_source`. |
| `role` | One named role or agent override in use on both arms. Its model, reasoning and route can change together; read `differences` to see what changed. This measures the role setting as a whole, not the effect of any one field. |
| `harness` | `name: omp`, OMP comparisons only. Change only `harness_version`; keep the plugin, tools and role settings fixed. `config_sha256` changes because it includes the harness version. |
| `configuration` | `name: roles`, OMP comparisons only. Change role settings, agent overrides or routes together, keeping the set of role and agent names and the shared settings fixed. Read `differences` for the changes. The result is for the whole configuration and attributes no change to any one role. |

### Experiment profiles

An experiment profile pins the settings a runner should use. It is separate
from the quality `profile` that defines a baseline and metrics.

| Field | Value |
|---|---|
| `kind`, `schema_version`, `experiment_id` | `"experiment"`, `1` and a nonempty identifier. |
| `edition`, `harness_version` | `omp` or `claude`, and the harness version. |
| `session`, `launch` | The main session's role, and `{planning, continue}` for a planning launch and a resumed session. All three names refer to `roles`. |
| `roles`, `agents` | Objects keyed by role and by [supported agent override](../scripts/eval_contract.py) (`AGENT_ROLES`), respectively. An unsupported name in `agents` gives `unknown_agent`. Each setting has `model`, `reasoning`, `producer` and `route` (a key in `routes`). |
| `frozen_predecessors`, `tools` | Objects recording fixed predecessor inputs and tools. Keep these, the edition and the session and launch settings fixed in a comparison. Keep the harness version fixed too, except in a `harness` comparison, which changes `harness_version`. |
| `routes` | Named routes with `provider`, a nonempty list of `hosts`, `operator`, `variant`, `billing_source`, `retention` and `data_scope`. Optional fields are `fallback` (only `false` is allowed) and `automation_consent: {date, source}`. OpenRouter requires explicit `fallback: false`. |

In `roles`, use `default`, `smol`, `slow`, `commit`, `judge`, or a role or
full agent name from the supported agent mapping above. Other names in
`roles` give `unknown_role` even when the role is not used in the run.

The producer is the model maker, regardless of which gateway or operator
serves it. Both configured and observed pairs must use different producers
when both sides are present:

- `plan` and the planning launch role, each against `advisor`;
- `executor` against `code_review`;
- `code_review`, the main session and the continuation role, each against `challenger`;
- `qa:test-planner` against `qa:test-plan-reviewer`, using their effective
  bindings (by default `plan` and `advisor`).

Agent overrides count in these checks. Two differently named models or
gateways can still give `same_producer`. `unknown_model` means the selector
is not recognized; `producer_mismatch` means it belongs to a different
producer than declared. See the [trusted inference table](../scripts/eval_experiment.py)
for supported providers, hosts and model families. Profiles can narrow that
table but cannot add hosts or make an incompatible selector valid
(`host_not_allowed`, `provider_mismatch`).

Pin a single explicit operator and variant for OpenRouter. Its `retention`
must give `{date, source, policy}` with a confirmed policy. Other routes may
use a nonempty text description or the same evidence object. Use
`data_scope: public_only` or `approved_cases`. The `kimi-code`,
`kimi-code-global` and `google-ai-ultra` routes are always `public_only`
(`data_scope_not_allowed` otherwise). If any role or agent override in the
profile points to a `public_only` route, the frozen plan rejects selected
cases whose `consent` is not `public` (`private_input`). This applies even
to roles and overrides not listed in `uses`.
For unattended use of either Kimi Code route, record the provider's
permission as `automation_consent` with a `YYYY-MM-DD` date and a source.
Missing permission or a date after the UTC quote date (the UTC freeze date
for other frozen-plan checks) fails with `automation_not_permitted`. Budget
approval does not supply provider consent. `freeze`, `estimate`, `report`,
`calibrate` and `experiment audit` always apply the unattended check to
every route in the profile, even routes not needed by `uses`.
If a work arm or judge uses a Kimi Code or Google AI Ultra selector, or a
known Moonshot model, the plan cannot omit `experiments` (`missing_experiment`).

Each arm's settings must match the roles selected by `uses` and the shared
experiment settings (`experiment_mismatch` otherwise). The arm's
`config_sha256` hashes only `edition`, `harness_version`, `session`, `launch`,
`tools` and `frozen_predecessors`. The full profile hash, `experiment_sha256`,
includes all roles and routes, even those unused by a short trial. The trial
identity includes that full hash and `uses`; changing only a host or variant
does not reuse an old trial. Unrestricted plans that omit `experiments`
keep their existing trial IDs. `freeze` and `estimate` check experiment
policy, and `report` and `calibrate` recheck it when loading a frozen plan
from a bundle.

Check a profile for unattended use and inspect one role change with the
synthetic files:

```sh
python3 scripts/av_eval.py experiment check --profile "$out/demo/experiment.json" --unattended
python3 scripts/av_eval.py experiment compare --base "$out/demo/experiment.json" \
  --candidate "$out/demo/experiment-candidate.json"
```

`check` prints the roles, overrides and routes. `compare` prints the role or
override and its changes, or rejects a second variable (`second_variable`)
or an unchanged setting (`no_change`). Run `check --unattended` on both
profiles before using them for unattended work; `compare` does not check
automation consent. With `check --unattended`, `experiment-sol-astra.json`
fails with `same_producer` and `experiment-kimi-no-consent.json` fails with
`automation_not_permitted` (exit 2 in both cases).

### Audit model responses

Record processes, requests and responses for each run, including subagents
and resumed processes. Telemetry is one JSON object with three arrays:

| Array | Fields in each record |
|---|---|
| `processes` | `process_id`, `parent_id` (`null` for a root), `agent` (`null` for an unnamed process), `resumed` (boolean), optional `no_model` (boolean). |
| `requests` | `request_id`, `process_id`. |
| `responses` | `request_id`, actual `model`, `reasoning`, `host`, `operator`, `variant`, `billing_source` and `fallback` (boolean). On a request error, record `error`; fields that are not known can be absent or `null`. |

For a plan with `execution`, also record the actual `execution_mode` at
the top level of the telemetry. The experiment audit preserves it. Name
the concrete agent in `processes[].agent`: a completed work attempt needs
a successful response from that agent. Any process recorded under another
agent or role name that resolves to the same binding disqualifies the
attempt (`execution_mismatch`), even if the target agent responded. Result
collection checks both the agent and the recorded mode against the frozen plan.

Set `agent` to the process's role or agent name, but never use the bare
role name for the binding named in `execution`. Every subagent that makes
model calls must record its name: a call from an unnamed process that is
neither a root nor a resumed continuation of the main session gives
`unexpected_role`. An unnamed root uses `session`, or `launch.continue` if
resumed. Give each process a request or explicitly mark it `no_model: true`.
Each request needs a
response or a recorded error, and each role or override in `uses` needs
a successful response. Missing records give
`missing_request` or `missing_response`; broken links or duplicate IDs give
`uncorrelated`. Model calls from an unplanned binding give `unexpected_role`.
The audit checks actual settings, including a fallback (`fallback`), a
model change (`model_mismatch`), a foreign host (`host_not_allowed`), and
changes to reasoning, operator, variant or billing source
(`reasoning_mismatch`, `operator_mismatch`, `variant_mismatch`,
`billing_source_mismatch`). A matching top-level model does not make up
for a missing or substituted subagent response.

Pass the granted `run_id` and the `attempt_id` recorded for that execution.
The command reads the profile and `uses` from the frozen plan entry named
by `--arm`: `baseline`, `candidate` or `judging`. This example uses
synthetic IDs and makes no requests:

```sh
python3 scripts/av_eval.py experiment audit --plan "$out/demo/calibration/lock.json" \
  --arm candidate --run-id synthetic-calibration/candidate-1 --attempt-id calibration/candidate-1 \
  --telemetry "$out/demo/experiment-telemetry.json" --out "$out/audit.json"
```

The command creates a new `experiment_audit` document (schema version 1)
with both IDs, `experiment_sha256`, `uses`, the three raw arrays, `deviations`
and `quality` (`accepted` or `disqualified`). Exit 3 means the document was
written and contains deviations. Keep it even then. The ledger checks the
checksum and identities and recomputes the verdict from the raw records,
using the frozen policy; it does not trust the supplied `quality` or
`deviations`. See [Claim, settle, recover](#claim-settle-recover) for how a
deviation affects charges and stops.

### Calibrate a baseline candidate

For `single_arm`, use a metric `profile` with `approved: false` and
`baseline: null`. Omit `quality_baseline_id` from both the plan and the metric
profile. Omit `variable`, `rules` and the separate `calibration` list from
the plan. Set `split: calibration` for calibration or `split: holdout` for
confirmation and the broken-version control. Put the measured cases in
`cases` with `scope: required`. For a paid trial, freeze, quote, get approval,
claim and settle as for a comparison.

The generator supplies a calibration plan and a bundle with attempts
already recorded against its own frozen copy:

```sh
python3 scripts/av_eval.py freeze --catalog "$out/demo/calibration-catalog.json" \
  --profile "$out/demo/calibration-profile.json" --plan "$out/demo/calibration-plan.json" \
  --out "$out/calibration-frozen.json"
python3 scripts/av_eval.py calibrate --bundle "$out/demo/calibration-bundle.json" \
  --root "demo=$out/demo" --out "$out/baseline-candidate.json"
```

`calibrate` reads a bundle with exactly one `single_arm` series. It writes
a new `baseline_candidate` with the frozen settings, metric profile,
experiment and its hash when present, execution identity, stop policy,
case hashes, repetition records and gaps. Each repetition records its
outcome, number of attempts and whether those attempts were exhausted.
The file always has `approved: false` and `release: not_applicable`;
it does not replace an approved baseline. `report` rejects `single_arm`
series, and their measurements cannot satisfy release readiness.

### Approve a role baseline

An approved baseline pins one OMP target and variant: the OMP and plugin
versions, revision and instructions, model configuration and inference
routes, concrete agent, grader and test versions, metric profile, stop
policy, calibration and holdout cases, repetitions per case and blocking
rules. It keeps case hashes so that an unchanged name or version cannot
hide a changed input, initial state, tool, limit or expected outcome. Cost
and wait measurements help interpret the results; they do not gate the
comparison.

Before collecting calibration data, record a `calibration_policy` document
with `schema_version: 1` and `kind: "calibration_policy"`:

| Field | What to set |
|---|---|
| `target`, `variant` | A supported target such as `qa-scenario:be-tester`, also used as `metric_profile_id`, and `any`, `manual` or `automated`. The target must identify one concrete agent. |
| `broken_plugin` | The only plugin allowed to differ in the broken-version control. |
| `decided_at`, `approval_ref` | When the policy was decided (ISO 8601 with a time zone) and a reference to that decision. This does not authorize spending. |
| `alpha`, `reliability_alpha` | The combined false-alarm budget and the share reserved for `unfinished_rate`. Both are strictly between 0 and 1, with `reliability_alpha < alpha`. |
| `effect`, `power` | The success-rate loss to detect and the minimum probability of detecting it, both strictly between 0 and 1. For example, use `0.30` and `0.80` to target a drop of 30 percentage points with at least 80% power. |
| `min_disjoint_pairs`, `max_repetitions`, `max_calibrations` | Minimum number of disjoint same-version (A/A) pairs, at least 3; maximum repetitions per case in a comparison arm, at least 2; and maximum number of calibration series, at least 1. |

Use an independent, model-free grader. Record the concrete agent and actual
execution mode as described in [Audit model responses](#audit-model-responses);
labeling BE evidence as FE or manual evidence as automated does not make
it evidence for that target or mode. An `any` policy lets one baseline cover
both modes in later comparisons. The calibration, holdout and control for
that approval still use one consistent recorded mode. A `manual` or
`automated` baseline covers only its own mode.

#### Confirm and approve

Before freezing the calibration, holdout and broken-version control plans,
use positive decimal strings without leading zeros for each case's
`repetition_ids` (`"1"`, `"2"`, and so on). If you run a second calibration,
continue numbering where the first left off. The metric profile named by
`target` must define both `success_rate` and `unfinished_rate`.

1. **Calculate the gates.** Run `baseline gates` on the calibration
   candidates, repeating `--calibration` for each one. Series must start no
   earlier than `decided_at`, use the same cases, baseline arm, experiment,
   stop policy and execution identity, and have disjoint repetition IDs for
   each case. `computed_at` cannot precede the end of any calibration.

   ```sh
   python3 scripts/av_eval.py baseline gates --policy "$policy" \
     --calibration "$calibration" --out "$gates"
   ```

2. **Check the gates on held-out cases.** After a `ready` gates result,
   freeze a new `single_arm` plan with `split: holdout` and set
   `baseline_gates_sha256` to the canonical document hash of the exact gates
   file, including `computed_at`. For the unmodified CLI output this is
   also the file's byte hash. The holdout plan must be frozen at or after
   `computed_at`. Use the same settings, grader, metric profile, execution
   mode and stop policy as calibration. Use the same number of cases but
   no shared family ID or input hash, even across catalogs. Run `2r`
   assessed repetitions per case, where `r` is the number chosen by
   `gates`. The first and second blocks of `r` must raise no alarm in
   either direction. The holdout's measured failure rate must also stay
   within the policy's false-alarm budget when used in the quality rule.
3. **Run a deliberately broken version.** On the same holdout cases, run
   `r` repetitions per case as a separate `single_arm` series with
   `split: holdout`. Only the designated plugin and the overall revision
   and instructions hash may change. The control must complete and be
   assessed without retries or evidence gaps. `success_rate` alone must
   flag the broken version against both holdout blocks; a timeout or
   launch failure does not count as detection. Use `calibrate` to turn
   each of these two series into a separate candidate document.
4. **Propose the baseline.** With both confirmation inputs available,
   run the command below, using the same calibration candidates in the
   same order as in step 1. It recomputes the gates and verifies the
   holdout's binding to them.
   If you have insufficient calibration or no approval to collect more
   evidence, record the gap or decision and leave the role without a new
   baseline. Do not invent holdout or control inputs.

   ```sh
   python3 scripts/av_eval.py baseline propose --policy "$policy" \
     --calibration "$calibration" --gates "$gates" --holdout "$holdout" \
     --broken "$broken" --out "$proposal"
   ```

5. **Record separate owner approval.** Only a `ready` proposal can be
   approved. Pass the same inputs as in step 4, with the calibration
   candidates in the same order as in step 1. `approve` recomputes the
   proposal and refuses a changed digest. A new measurement or a proposal
   does not activate a baseline.

   ```sh
   python3 scripts/av_eval.py baseline approve --policy "$policy" \
     --calibration "$calibration" --gates "$gates" --holdout "$holdout" \
     --broken "$broken" --proposal "$proposal" --registry "$registry" \
     --approval-ref "$approval_ref"
   ```

`gates` and `propose` write new files only. Exit `0` means `ready`; exit
`3` still writes the result. Inspect `gaps`: `insufficient_data` means the
sample or evidence cannot establish the thresholds or complete the
confirmation; `not_confirmed` means the complete confirmation ran, but
the holdout gave an alarm or had too high a failure rate, or the broken
version escaped detection. Exit `2` is an input or execution error.
Do not loosen the thresholds using holdout results or replace the gates
after running the holdout.

#### How the thresholds work

One unit is one case repetition. The two blocking metrics are
`success_rate` (successes among assessed repetitions) and `unfinished_rate`
(repetitions with any unfinished attempt). A retry that eventually succeeds
counts as a success but still counts against reliability. An unstarted
repetition or one with an unknown result and attempts still available is
missing evidence, not an exhausted timeout. The gates also check how
counting unknown outcomes with exhausted attempts as failures would affect
the quality cutoff. If it would change, `timeouts_change_gate` leaves the
result `insufficient_data`.

For each candidate size `n = r × number of cases` per arm, the tool uses
one-sided 95% Wilson upper bounds for the observed failure and unfinished
rates. With independent binomial counts for the two arms, it computes the
probability of more than `k` additional bad outcomes in the candidate.
It first sets the smallest cutoff for `unfinished_rate` within
`reliability_alpha`, then the smallest quality cutoff within the remaining
combined `alpha` after subtracting the reliability rule's calculated false
alarm. It chooses the smallest `r` whose quality rule reaches `power` at the
measured calibration failure rate plus the specified loss on the candidate
side. The applicable calibration must have at least
`2 × min_disjoint_pairs × r` assessed repetitions per case. The saved
`max_regression` is `(2k + 1) / (2n)`, rounded to six decimal places: the
midpoint between allowing `k` additional bad outcomes and failing on
`k + 1`.

For example, with four cases, 18 repetitions each, no failures or
unfinished attempts, `alpha: 0.05`, `reliability_alpha: 0.002`,
`effect: 0.30` and `power: 0.80`, the tool chooses 3 repetitions per
case, or 12 per arm. It allows one additional failure (threshold
`0.125`) and three additional unfinished repetitions (threshold `0.291667`). With
one failure in those 72 calibration repetitions, it needs 4 repetitions
per case, or 16 per arm. For three disjoint A/A pairs the latter requires
24 assessed repetitions per case, so the first calibration is
`insufficient_data` with `needed.per_case: 24`. If the policy cannot reach
the required power within its repetition limit, `needed` is `null`;
read `gaps` to see why no cutoff was selected.

The false-alarm and power estimates depend on those rates and the chosen
cases. They are not guarantees for every deployment. Read the
`alarm_by_true_rate` sensitivity table and the disjoint calibration A/A
checks, along with the spread in wait and work cost. The A/A blocks use
only assessed repetitions. If they exclude exhausted timeouts,
`statistics.aa.excluded_exhausted_units` gives their count; the overall
`unfinished_rate` still includes them.

#### Use, restore or withdraw a baseline

`baseline show --registry FILE` lists the active and historical entries
and their events. To export a profile for `freeze`, select exactly one
active entry:

```sh
python3 scripts/av_eval.py baseline show --registry "$registry" \
  --target "$target" --variant "$variant" --out "$profile"
```

Build the comparison plan with the baseline ID, approved case versions for
the chosen split, repetitions numbered `1` through `r` per case, the
baseline experiment and stop policy, and the saved rules. Add each rule's
`source` with the `edition`, `quality_baseline_id` and `metric_profile_id`.
Use the baseline's agent in `execution` and record the actual mode.
`calibration` comparisons are preliminary; use `holdout` for confirmation.
Pass the registry again when building the report:

```sh
python3 scripts/av_eval.py report --bundle "$bundle" --baselines "$registry" \
  --root "eval=$evidence_root" --out "$report"
```

The registry is the authority for real OMP reports with a model. A missing
or mismatched approval leaves the series `INCOMPLETE`, with measurements
where available but no comparison. Quality details show the baseline ID and
approval date when an active entry was found. An unreadable or invalid
registry is an input error. A synthetic registry cannot approve real
evidence. The profile-based paths for model-free comparisons, synthetic
bundles and Claude Code controls are unchanged.

The registry (`kind: "baseline_registry"`, `schema_version: 1`) keeps the
proposal, approval date and approval reference. Each approval adds an
immutable entry and an event. The entry's ID is
`<target>/<variant>/<first 12 characters of proposal_sha256>`.
A new approval for the same target and variant supersedes the active
entry without deleting it.
An `any` baseline cannot be active alongside a `manual` or `automated`
baseline for the same target. Withdraw conflicting variants before
activating the replacement. `boundary` records changed baseline fields;
`new_series` flags a break in comparability when the grader, tests, metric
profile, cases, number of repetitions or stop policy changes. Even after a
withdrawal, the next approval is checked against the last in-force baseline.

To restore a prior approval for the same target and variant:

```sh
python3 scripts/av_eval.py baseline switch --registry "$registry" \
  --target "$target" --variant "$variant" --to "$baseline_id" \
  --approval-ref "$approval_ref" --reason "$reason"
```

Use `--withdraw` instead of `--to "$baseline_id"` to leave that variant
without an active baseline. Both operations append history; neither
deletes entries or silently activates the next-oldest approval. After a
withdrawal, readiness reports the target, or only that mode if the other
one still has an active baseline, as `missing` until another baseline is
active, unless an absolute acceptance failed on the same inputs.

| Comparison diagnostic | What to do |
|---|---|
| `missing_baseline` | Provide the registry containing the active baseline for this target and ID, or calibrate and approve one if none exists. |
| `superseded_baseline` | Compare against the active baseline. Restore the old approval explicitly if it should be active again. |
| `grader_changed` | Use the approved grader and test versions in both arms, or calibrate and approve a new baseline for the changed versions. |
| `metric_profile_changed` | Restore the baseline's metric profile or approve a baseline for the new profile. |
| `experiment_changed` | Restore the approved experiment profile on the baseline arm. |
| `missing_experiment` | Freeze a plan with experiment profiles for both arms. |
| `baseline_mismatch` | Check the reported field. Freeze on the approved baseline arm, model bindings, agent, variant and stop policy; use the exported profile. |
| `cases_changed` | Use the approved split, case versions, inputs and repetition IDs. Freeze a new plan if the existing plan differs. |
| `insufficient_data` | Use the full approved set of repetitions per case. Correct a shortened plan before collecting evidence against it. |
| `threshold_mismatch` | Use the approved rules and thresholds, with their baseline ID in `source`. |

## Budget before a paid series

A trial is one planned unit of work or judging, identified by `trial_id`. A run is one granted attempt at that trial. Quote the frozen plan before asking for approval. `estimate` runs offline and writes its output file without creating or changing the ledger. A quote with `startable: true` passed the pricing checks; it does not authorize a start.

- `tariff`: `tariff_version`, UTC `valid_from` and `valid_to`, and an `entries` list with one row per combination of `model`, `operator` and `billing_source`. Each entry has `billing: api` or `plan` and the highest applicable `input`, `output`, `cache_read` and `cache_write` rates in USD per million tokens. Include long-context and cache-write rates where they apply. Optional `quota` gives `window`, `points_per_usd` and `source`; without a conversion, quota remains unknown. Selectors match exactly. Prefer `provider/model` to match archives and OMP transcripts; the contract does not require the slash. Keep `reasoning` separate.
- `budget`: series concurrency `parallel`, one run specification under each of `arms.baseline` and `arms.candidate` (only `arms.candidate` for `single_arm`), and independent `judging` (`null` or `{roles, per, run}`). `per: trial` judges each work trial; `per: case` judges all repetitions of one arm and case together. `limits.case` and `limits.series` use the same seven dimensions. `human_s.trial` and `human_s.judging` estimate active human time per unit outside those limits.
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

Pass the series and trial IDs, `--config`, the input token count and a
requester name to `claim`. Start with this configuration:

- Work: the frozen plan's `profile.baseline` or `candidate` object,
  according to the trial's arm.
- Judging: `{"grader_version": <candidate.grader_version>, "roles": <budget.judging.roles>}`.
- For either kind of trial with an experiment, add `experiment_sha256` and
  `uses` at the top level, copied from the quoted trial.

The resulting document hash must match the trial's `config_sha256`.
See `demo/baseline.json`, `demo/candidate.json` and `demo/judge.json` for
configurations without experiments.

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
| `result_missing` | Restore the referenced execution, output or audit at its recorded path with the original hash. Start a new series if it cannot be restored. |
| `unreconciled` | Settle the overdue run if it has no settlement yet, or reconcile the overdue or ambiguous run with independent evidence. |
| `unreconciled_charge` | Reconcile the unresolved charge that blocks grants across the ledger. |
| `stopped` | Read the returned `stop_reason`, address it and use `resume` if the trial can still run. `experiment_deviation` cannot be resumed. |
| `limit_reached` | Address the binding limit: reapprove the series, replace the period limits or wait for the next approved period as applicable. If a stop was set, also use `resume`. If the frozen `stop.cost` prevents the run, use a new series. |

If any of these reasons applies and the run is still needed, start a new series:

| `refused` reason | Why this series cannot grant the run |
|---|---|
| `closed` | A closed series cannot be reopened. |
| `attempts_exhausted` | The trial has used the attempt limit in the frozen plan. |
| `not_retryable` | The trial has a completed execution that was rejected for a substitution or an experiment deviation. `resume` does not make it retryable. |
| `time_limit` | The run cannot fit within the frozen series time limit. Elapsed series time counts from the earliest start among the series' own runs and the runs it reuses, so an old baseline can use up the limit before the first own run. `resume` does not extend it. |

Invalid CLI input or file or ledger errors return 2. Commands return 0
when they execute successfully, except for a non-granted `claim`, an
`experiment audit` that records deviations, and a `baseline gates` or
`baseline propose` result that is not `ready` (all return 3). A refused
quote still returns 0 from `estimate`: check `quote.startable` and
`quote.refusals` before requesting approval. A successful `estimate`,
`status` or `report`, a report refresh, and a retry are not consent. Every
retry needs a new grant under the existing approval. Once the series has
a run, changing the run specification requires a new series, not a retry
or `resume`; before the first run, approve the changed budget again.

Start only after `granted`. Enforce `cap_usd` when set, context and output bounds per request, and the concurrency, token, turn, call and time limits from `run` across the whole run, including subagents. Count retries and side requests against those limits. Pin the approved models, reasoning and accounts. In OMP, set `retry.modelFallback: false` and empty `retry.fallbackChains` for the roles in use; prevent account switching, model promotion and automatic top-ups. Disable paid background work outside `--max-cost`, such as memory extraction. The cap is checked before each request and does not stop requests already in flight.

Submit `settle --settlement FILE` for every exit, including timeouts and interruptions. The `settlement` document has `schema_version: 1`, `kind: "settlement"`, `run_id`, `status`, `error`, `routes`, `usage` and `result`:

- `status` is `completed`, `error`, `timeout`, `limit` or `interrupted`. `error` is `null`, `payment_required`, `rate_limited`, `context_overflow` or `other`.
- Each actual `routes` entry has `role`, `model`, `reasoning`, `operator` and `billing_source`. The ledger compares model and reasoning and the billing route against the approved configuration for that role. An empty list means no route is known, not proof that no requests ran. A `completed` settlement with known USD amounts and no audit deviations needs a route for every approved role, including during reconciliation. If a route is missing in that case, the ledger rejects the submission with `unknown_route` and leaves the run state and reservation unchanged.
- `usage` has `api_usd`, `plan_usd`, `tokens`, `turns`, `calls` and `seconds`. Use `null` for unknown amounts; the ledger counts one attempt itself. Only an unknown `api_usd` or `plan_usd` makes the run `ambiguous`. A `null` in `tokens`, `turns`, `calls` or `seconds` is charged at the full reserved amount. Once a settlement or reconciliation with both USD amounts is recorded, that charge is final: submitting the measured value later fails with `identity_conflict`. Each known amount must be between 0 and 10^15 inclusive. A value above this limit returns `invalid_field` on that usage field and leaves the run and its reservation unchanged.
- `result` is required for `completed`: supply `attempt_id` and `execution` and `output` references, each with an absolute `path` and `sha256`. If an experiment applies, `completed` also requires `result.audit` with the same reference fields. For other statuses the audit is optional, but the ledger verifies and replays it if supplied. When the plan has `execution`, still create an audit for every such run and attach it to the attempt in the bundle: the ledger accepts the settlement without it, but `report` and `calibrate` record `missing_audit`, which leaves a comparison `INCOMPLETE` and `baseline gates` at `insufficient_data`. If a required audit is omitted or a supplied audit is unreadable, settlement fails with `missing_audit` and leaves the reservation unchanged. A hash mismatch gives `evidence_mismatch`; an audit for another run, attempt or frozen policy gives `identity_conflict`. Use `null` if there is no result.

A grant starts in `running`. After settlement, `completed` means execution
completed with verified artifacts, a reported route for every approved role,
no model or billing substitution and no audit deviations when an experiment
applies. `failed` means known monetary charges but no usable completion.
`ambiguous` means a monetary charge is unresolved: the ledger keeps at least
the reservation. With unresolved monetary usage, missing or substituted
routes or an audit deviation that can invalidate pricing (such as a foreign
host, fallback or a call that cannot be matched to a request and process)
set `unbounded`. Missing requests or responses also set `unbounded` when
the run is reported as `completed` and a charge is unresolved. This blocks
every new grant in the ledger with `unreconciled_charge` until reconciliation. An
overdue `running` record also holds its reservation and blocks another run
of that trial. Neither a deadline nor a crashed process releases money by itself.

At `limit_reached`, an unaffordable work trial sets `stop_scope: work`, leaving funded judging available. An unaffordable first-pass judge sets `stop_scope: all`, which stops every new grant for the series, including judging. An unaffordable judging retry is refused without stopping the other judges. `time_limit` also stops all new grants for the series.

Settlement can stop the series for `experiment_deviation`, `billing_switched`,
`model_substituted`, `over_limit` (usage above the reservation),
`payment_required`, `rate_limited` or `run_error`. Any audit deviation on a
`completed` run stops the whole series with `experiment_deviation`. For
other statuses, only audit deviations that affect routing or pricing, such
as a foreign host or fallback, cause this stop. Missing responses alone do
not stop an interrupted run. This stop cannot be cleared with `resume`.
With known monetary charges the run becomes `failed`; otherwise it remains
`ambiguous` until reconciliation. In either case it does not count as a
completed repetition. A run reported as `completed` with a substituted
model, reasoning level or billing route also becomes `failed` once its
monetary charges are known and cannot be retried in that series. A `timeout`,
`limit` or `interrupted` settlement does not otherwise stop the series if
costs are known, usage stays within the reservation and there is no
substitution, `payment_required` (402) or `rate_limited` (429) error.
Request a new claim to retry such a run.

After the last settlement, read `status`. In the bundle series entry, copy `started_at` and `ended_at` unchanged and put `bundle_stop_reason` in `stop_reason`. `started_at` is the earliest start among the series' own runs and the runs it reuses; with a later value, the report rejects every attempt that started before it with `plan_mismatch`. `bundle_stop_reason` is `null` only if coverage is complete, no stop is active and the series fits within the frozen `stop.cost`. An active stop reason takes precedence even with complete coverage; a stop must not become a PASS when the report is refreshed. With no active stop, unfinished coverage gives `incomplete`, and complete coverage over `stop.cost` gives `limit_reached` (reused charges count toward this limit).

- Repeat an identical `settle` submission safely. A different settlement for the same run is rejected; it is not a correction mechanism.
- Use `reconcile --settlement FILE --evidence FILE` for an ambiguous or overdue run with independently recorded evidence. Supply both monetary amounts and any missing routes required for `completed`. Keep every reported route unchanged. Fill other unresolved facts without changing known charges, execution status, error or a recorded result. The same audit rules apply during reconciliation. If a previously verified audit file was lost, the ledger can reconcile billing using the recorded deviations, but cannot reuse the result without verified evidence. Repeating the same reconciliation with the same evidence is safe; it does not authorize a retry.
- Repeat `approve` with the new exact quoted monetary maxima and the owner's approval reference to change case or series limits, `parallel`, the tariff or `human_s`. An approved period must be active, the series must not be closed, and no run in it may be `running` or `ambiguous`. Once any run exists, `plan_sha256` and the set of trial IDs must stay the same. Reapproval preserves charges and attempt counts. It does not clear a stop or reopen a closed series; use `resume` to clear a stop after reapproval.
- Use `resume --series ID --reason TEXT` after addressing a stop. It clears the stop without raising limits, restoring attempts or changing approval. A claim can still refuse. Use `close --series ID --reason TEXT` to permanently stop new grants and release unused judging holds. Close refuses while a run is live and does not clear unresolved charges.

Only shared baseline work, started no earlier than either plan's `frozen_at`, can be reused across series. Candidate and calibration work do not qualify. The baseline must match the work trial and `assessment_sha256` (including compatible grading, criterion and judging configuration and, if the plan sets `execution`, the same agent and mode). A series in the other mode needs its own baseline runs, even against the same `any` baseline. For experiment-backed runs it must also match `experiment_sha256` and `uses` and have verified audit evidence. The source run must be a standalone completion on attempt 1, with no other attempt for that trial in its series; the destination must have no run of that trial. With `judging.per: "case"`, reuse all repetitions for that arm and case from one series or none. Reuse an existing completed judgment on those same runs. In the destination's bundle, attach a copy of the original attempt record that carries the destination's `series_id` and `plan_sha256`. Keep its `attempt_id`, execution, audit, judgment, observations, charges and every other recorded fact unchanged. Reuse does not charge the destination or shared period again, but the original cost still counts toward the destination's frozen `stop.cost`.

If a completed trial loses its execution, output or required audit file or
its hash changes, coverage marks it `invalid`. Its cost stays recorded and
the ledger refuses to rerun or judge it. Restore the original bytes at the
recorded path so the hash matches, or start a new series with new evidence.

For AVH-124, read `coverage.costs` and `coverage.by_stage` from `estimate` or `status`. `spent` is settled own usage, including failures and invalid results; `reserved` is the current amount held for own running or ambiguous runs; `avoided` is the recorded cost of reused results. Stages are `baseline`, `candidate`, `calibration` and `judging`.

For AVH-126, `coverage.missing` lists trial IDs in the `missing` or `failed` state. `coverage.costs.to_finish` sums their ceilings once each (or is `null` if unknown). It excludes live, ambiguous and invalid trials; it is not a promise that the rest can be granted.

For waiting time read `forecast` from `estimate`. Supply `--history BUNDLE` with its `--root NAME=DIR` values for comparable completed runs. A work run is comparable when it completed with a known duration, a recorded `omp` edition, no recorded model substitution and the same set of model selectors as the trial. Claude Code runs and unlinked archives without a recorded edition are not used. A work trial uses samples with its own case ID when any exist, otherwise samples from other cases with the same models. A judging trial uses completed judge transcripts with the same set of models. The forecast schedules trials by dependencies and series parallelism. `forecast.state` is one of:

- `estimated`: `low_s`, `expected_s` and `high_s` are the durations of schedules built from the minimum, median and maximum sample times, respectively. `parallel` is the series concurrency and `trials` counts the trials in the schedule. Sample provenance is in `samples` (the number of distinct samples used), `basis` (the number of trials estimated from each sample group: `same_case`, `other_cases` and `judging`), `sources`, `observed_from` and `observed_to`.
- `no_estimate`: `reason` explains whether history is absent or at least one remaining trial has no comparable sample. `uncovered` lists the trial IDs without samples. This is not zero time or a reason to use a timeout as a forecast.
- `blocked`: `reason` identifies missing or invalid evidence, and `uncovered` lists the affected trial IDs.

For a history-only `estimate` (`--history` and its roots, without a plan), `quote`, `coverage` and `forecast` are `null`. History also reports source issues; it excludes rows with mismatched series IDs or disputed execution identity from pricing and forecasting and excludes charges whose proof failed. Historical prices are not approvals or quality verdicts.

Every runner must claim a paid trial in the shared ledger and start it only
after `granted`. The ledger cannot enforce limits on a runner that bypasses it.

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

An `attempt` binds `series_id`, `plan_sha256`, `arm` (`baseline` or `candidate`), `case_id`, `case_version`, `repetition_id`, unique `attempt_id` and `retry_of` (first: `null`). Include `quality_baseline_id` for comparisons; omit it for `single_arm`. Record `started_at`, `ended_at`, `visible_at`, `queue_s`, `human_wait_s`, `human_active_s`, `execution_status`, `observed`, `usage`, `charges`, `observations` and `evidence`. Use `null` for unmeasured times. `observed` repeats the actual arm and initial state, input hash, tools and limits. For every role add `actual_models`, the ordered history of `{model, reasoning}` pairs including substitutions. `usage` holds `input`, `output`, `cache_read` and `cache_write` token counts or is `null` without a model.

`evidence` maps `input`, `execution`, `output`, `judgment` and optional
`billing` and `audit` to local file references. An `audit` reference is
required for a completed attempt under an experiment. When the plan has
`execution`, every attempt needs one, including timeouts and errors; an
attempt without it gets `missing_audit`. The reference uses `root`, `path`
and `sha256` without a selector. Result collection replays the audit against
the frozen experiment and the attempt ID; only settlement can check the
granted run ID against the ledger. In a plan with `execution`, an unfinished
attempt can have an empty `actual_models` for a role: `calibrate` and `report`
do not count it as a gap when the accepted audit shows no successful response
of that role, so a retry can still complete the repetition. A series with such
an attempt still reads `incomplete` in `estimate --history`. An attempt with
deviations has `audit_status: disqualified` and `experiment_deviations`. It does not count
toward completed coverage or quality, but stays in the cost and reliability
records. Missing requests or responses do not disqualify an unfinished
attempt, but any other deviation does, including a missing or wrong
`execution_mode` (`execution_mismatch`).

Technical failures need no output or judgment. The independent judgment
contains `attempt_id`, `output_sha256`, `grader_version`, `criterion_id`,
`outcome` (`success` or `failure`) and `metrics` matching `observations`. A
deterministic check qualifies; an author's claim does not. Use a separate
execution artifact for each attempt even if output text is identical. A
retry points to the previous unfinished attempt of the same unit. It
cannot replace an assessed failure. Copied records do not add expenses
or observations. Contradictions, reuse across independent work and invalid
retry chains prevent PASS.

## Measurement and decisions

A series uses one metric profile across its work arms: `version`, `work_unit` (see [Work units](#work-units)), `start_event: started_at`, `end_event: visible_at`, `criterion_id`, `aggregation`, `p95_min_n` and `metrics`. The criterion identifies the independent check against the case's expected result. A metric specifies `unit`, `category` (`quality`, `cost`, `time`), `direction` (`higher`, `lower`, `neutral`), optional aggregation override and `basis` for expenses. Use `sum` for counts, `ratio` for summed `{numerator, denominator}` pairs, `distribution` for samples.

| Built-in quality metric | Direction | Measured fraction |
|---|---|---|
| `success_rate` | `higher` | Successful repetitions out of assessed repetitions. |
| `unfinished_rate` | `lower` | Repetitions with at least one attempt not marked `completed`, out of repetitions with recorded attempts. This includes successful retries and repetitions whose last allowed attempt ended without completing. |

Use `category: quality`, `unit: fraction` and `aggregation: ratio` for
both. Exhausted repetitions count toward `unfinished_rate` but remain
unassessed for `success_rate`.

`wait_s` measures from first start to visible result, including retries. Use `wait_p95_s` for a separate p95 rule. A single observation stands alone; otherwise the primary value is p50. At the planned sample minimum, p95 uses rank `ceil(0.95 × n)` starting at 1. Series duration is end minus start, never summed parallel work. Queue, human waiting and active human time are separate, not additions to wall time.

Each charge names `charge_id`, `scope`, `basis`, `amount`, `unit`, `billing_source` and the `evidence` key. Include `tariff_version` if known and a `window` for quota. Do not combine `paid`, `quota`, `tariff` and `forecast`, currencies or quota windows. A subscription does not imply a zero bill. `work` includes normal Delivery review, failed attempts, timeouts and retries. `setup`, extra `calibration` and independent `judging` contribute to the series total, not the work numerator. `cost_per_unit` divides work cost by started units; `cost_per_success` divides it by independently confirmed successes. Keep the numerator at zero successes and report `no_successes`. Missing prices or incomplete observations are not zero.

Comparison rules specify `metric`, `scope`, `direction`, `unit` and, for required rules, a nonnegative `max_regression` and `source` (`edition`, `quality_baseline_id`, `metric_profile_id`). At least one quality rule must gate a comparison. Equality passes. Informational savings cannot offset a required regression. The absolute delta is candidate minus baseline. With a zero baseline, percentage change is not applicable.

Cost limits use charges known at the end of each attempt. A concurrent start does not count as work after a limit reached later. A limit spanning distinct quota windows is ambiguous and blocks a decision. A repeated baseline must keep its attempt ID, execution, judgment and expense facts. Each comparison shows its cost, but report totals count it once. Missing repetitions reduce coverage even when every submitted attempt has a valid judgment.

`result` contains `series`, unique expense `totals` and an `evidence` registry. Follow a metric's attempt IDs into `execution.attempts` and then the registry. Read each series independently:

- `plan`, `differences`, `execution`, `completeness`, `comparable`, `reasons`, `variants`, `metrics`, `rule_results`. Measurements distinguish `measured`, `partial`, `missing` and `not_applicable` with reasons for gaps. `execution_status` (completed, error, timeout, limit, interrupted or unobserved), `model_status`, `functional_outcome` and `attempt_verdict` are separate.
- `baseline`: the active registry entry used by the comparison, with `baseline_id`, `target`, `variant` and `approved_at`, or `null` when no registry entry was selected.
- `verdict`: INCOMPLETE when required evidence is missing or not comparable, otherwise FAIL for a broken required rule or PASS. If `stop_reason` is `incomplete`, every missing required repetition exhausted its attempts, and there are no other issues, only the required `unfinished_rate` rule is evaluated. A regression above its threshold gives FAIL; at or below it the series remains INCOMPLETE. `change` describes required trends before tolerance: improved, regressed, mixed, unchanged or unknown. `release` is eligible, blocked or undetermined for OMP confirmation, otherwise not applicable. A simulated result is never release evidence.
- For automation, read the structured decision fields rather than inferring them from color, prose or exit status. Reject unknown versions or absent decision fields. `report` returns 0 for a successfully written diagnostic report too. Invalid commands, unreadable manifests and write failures return 2. Before writing, `report` checks all four output paths. Identical files are left untouched and missing files are created. A differing output file returns 2 with `occupied_output` without changing any files. Use a new `--out` directory for changed inputs.
