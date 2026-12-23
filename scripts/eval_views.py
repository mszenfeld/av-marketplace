"""Text and script-free HTML share cells. Neither renderer evaluates a rule."""

import os
import re
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import quote

from eval_budget import DIMENSIONS
from eval_contract import Invalid, encode
from eval_evidence import local_path

STYLE = """
*{box-sizing:border-box} body{margin:0;background:#f4f6fb;color:#14263c;font:16px/1.5 system-ui,sans-serif}
main{max-width:90rem;margin:auto;padding:2vw} h1,h2,h3{line-height:1.2;overflow-wrap:anywhere}
h1{font-size:clamp(1.7rem,4vw,3rem);margin:.5em 0} h2{margin-top:0} h3{font-size:1rem}
section,header{background:white;border:1px solid #d5dfeb;border-radius:12px;padding:clamp(12px,2vw,28px);margin:1rem 0}
header{border-top:5px solid #126f6b} p{overflow-wrap:anywhere} .scroll{overflow:auto;max-height:32rem}
table{width:100%;border-spacing:0;font:14px/1.5 system-ui;font-variant-numeric:tabular-nums;text-align:left}
th,td{padding:9px 12px;border-bottom:1px solid #e1e8f0;vertical-align:top} th{background:#e8eef6;position:sticky;top:0;white-space:nowrap}
tr:nth-child(even){background:#f7f9fd} td{min-width:5rem;overflow-wrap:anywhere} tr:hover{background:#effaf8}
a{color:#075b94} strong{color:#105c5b} summary{cursor:pointer;font-weight:600;margin:1rem 0}
.pass{color:#006750}.fail{color:#a62315}.incomplete{color:#805100}.hash{font:12px/1.4 monospace;min-width:14rem}
td strong{white-space:nowrap} header td{white-space:nowrap}
@media(max-width:600px){main{padding:6px}th,td{padding:8px}td{min-width:6rem}td:first-child{min-width:10rem}}
"""


def _fmt(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, Decimal):
        raw = format(value, "f")
        return raw.rstrip("0").rstrip(".") if "." in raw else raw
    if isinstance(value, (list, dict)):
        value = encode(value).decode()
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))


def _value(metric: dict) -> str:
    if metric["state"] == "measured":
        return _fmt(metric["value"])
    why = metric["reason"]
    if why == "no_successes":
        why = "No successes"
    known = " " + _fmt(metric["value"]) if metric["value"] is not None else ""
    return f"{metric['state']}{known} ({why})"


def _rate(metric: dict) -> str:
    return f"{_fmt(metric['numerator'])} / {metric['denominator']} = {_value(metric)}"


def _href(ref: dict, roots: dict, out: Path) -> str | None:
    if not ref["verified"]:
        return None
    try:
        path = local_path(ref, roots)
    except Invalid:
        return None
    return quote(os.path.relpath(path, out.resolve())) if path.is_file() else None


class _Report:
    def __init__(self, *, text_only: bool = False) -> None:
        self.text_only = text_only
        self.html = (
            []
            if text_only
            else [
                '<!doctype html><html lang="en"><meta charset="utf-8">',
                '<meta name="viewport" content="width=device-width, initial-scale=1">',
                "<title>AV Harness evaluation</title><style>",
                STYLE,
                "</style><body><main>",
            ]
        )
        self.lines = []

    def title(self, line: str, tag: str = "h2") -> None:
        self.lines.append(_fmt(line))
        if not self.text_only:
            self.html.append(f"<{tag}>{escape(line)}</{tag}>")

    def table(
        self, title: str, headings: str, rows: list, links: dict | None = None
    ) -> None:
        if not rows:
            return
        self.title(title, "h3")
        cols = headings.split("|")
        self.lines.append("\t".join(cols))
        if self.text_only:
            self.lines.extend("\t".join(map(_fmt, row)) for row in rows)
            return
        self.html.append('<div class="scroll" tabindex="0"><table><thead><tr>')
        self.html.extend(f'<th scope="col">{escape(h)}</th>' for h in cols)
        self.html.append("</tr></thead><tbody>")
        for row in rows:
            cells = list(map(_fmt, row))
            self.lines.append("\t".join(cells))
            self.html.append("<tr>")
            for i, cell in enumerate(cells):
                content = escape(cell)
                if links and i == 1 and links.get(cells[0]):
                    content = f'<a href="{escape(links[cells[0]])}">{content}</a>'
                if cell in ("PASS", "FAIL", "INCOMPLETE"):
                    content = f'<strong class="{cell.lower()}">{content}</strong>'
                css = ' class="hash"' if len(cell) >= 40 else ""
                self.html.append(f"<td{css}>{content}</td>")
            self.html.append("</tr>")
        self.html.append("</tbody></table></div>")

    def expenses(self, title: str, totals: list) -> None:
        self.table(
            title,
            "Basis|Unit|Window|All scopes|Work|Setup|Calibration|Judging",
            [
                (
                    c["basis"],
                    c["unit"],
                    c["window"],
                    c["total"],
                    *(
                        c["scopes"].get(k)
                        for k in ("work", "setup", "calibration", "judging")
                    ),
                )
                for c in totals
            ],
        )

    def series(self, entry: dict) -> None:
        sid, execution, plan = entry["series_id"], entry["execution"], entry["plan"]
        self.html.append("<section>")
        self.title(sid)
        self.title(
            " · ".join(
                [
                    entry["verdict"],
                    entry["change"],
                    entry["release"],
                    entry["completeness"],
                ]
            ),
            "strong",
        )
        self.title("Series duration (s): " + _value(execution["duration_s"]), "p")
        if plan:
            variable = plan["variable"]
            self.title(
                f"{plan['goal']} · {plan['level']} · {plan['purpose']} · {plan['split']} · "
                f"{variable['kind']}: {variable['name']}",
                "p",
            )
            self.table(
                "Identity",
                "Quality baseline|Git start|Candidate|Revision|Plan SHA-256",
                [
                    [
                        plan[k]
                        for k in (
                            "quality_baseline_id",
                            "git_base_sha",
                            "candidate_id",
                            "candidate_sha",
                            "plan_sha256",
                        )
                    ]
                ],
            )
            self.table(
                "Changed inputs",
                "Field|Baseline|Candidate",
                [(d["path"], d["before"], d["after"]) for d in entry["differences"]],
            )
        if entry.get("release_reason"):
            self.title("Release: " + entry["release_reason"], "p")
        self.table(
            "Evidence and plan gaps",
            "Reason|Field|Attempt",
            [
                (r["code"], r.get("field"), r.get("attempt_id"))
                for r in entry["reasons"]
            ],
        )
        self.table(
            "Missing pairs",
            "Scope|Arm|Case|Version|Repetition",
            [
                (scope, *key)
                for scope in ("required", "informational")
                for key in execution["missing_" + scope]
            ],
        )
        self.table(
            "Comparison",
            "Metric|Better|Unit|Baseline|Candidate|Delta|Delta %|Change|Rule",
            [
                (
                    m["metric"],
                    m["direction"],
                    m["unit"],
                    _value(m["baseline"]),
                    _value(m["candidate"]),
                    m["delta"],
                    _value(m["delta_pct"]),
                    m["change"],
                    r["decision"],
                )
                for m, r in zip(entry["metrics"], entry["rule_results"])
            ],
        )
        self.table(
            "Rule details",
            "Metric|Scope|Tolerance|Reason|Baseline count|Candidate count",
            [
                (
                    m["metric"],
                    r["scope"],
                    r["max_regression"],
                    r["reason"],
                    *[
                        f"{v['numerator']} / {v['denominator']}"
                        if "numerator" in v
                        else f"{v['n']}/{v['expected']}"
                        for v in (m["baseline"], m["candidate"])
                    ],
                )
                for m, r in zip(entry["metrics"], entry["rule_results"])
            ],
        )
        variants = entry["variants"]
        self.table(
            "Work",
            "Variant|Attempts|Units|Retries|Successes|Unfinished attempts|Unfinished units",
            [
                (
                    arm,
                    *(
                        v["counts"][k]
                        for k in (
                            "attempts",
                            "units",
                            "retries",
                            "successes",
                            "unfinished_attempts",
                            "unfinished_units",
                        )
                    ),
                )
                for arm, v in variants.items()
            ],
        )
        self.table(
            "Selected tester points",
            "Variant|Agent|Points|Observed|Min|Max",
            [
                (
                    arm,
                    agent,
                    _value(m),
                    f"{m['n']}/{m['expected']}",
                    m.get("min"),
                    m.get("max"),
                )
                for arm, v in variants.items()
                for agent, m in v.get("points", {}).items()
                if m["expected"]
            ],
        )
        self.expenses("Series costs", entry["totals"])
        self.table(
            "Cost by variant",
            "Variant|Basis|Unit|Total|Work|Setup|Calibration|Judging|Per unit|Per success",
            [
                (
                    arm,
                    c["basis"] + (" " + c["window"] if c["window"] else ""),
                    c["unit"],
                    c["total"],
                    _value(c["work"]),
                    *(c["scopes"].get(k) for k in ("setup", "calibration", "judging")),
                    _rate(c["per_unit"]),
                    _rate(c["per_success"]),
                )
                for arm, v in variants.items()
                for c in v["costs"]
            ],
        )
        self.table(
            "Time",
            "Variant|Measurement|Unit|Value|Observed|Min|Max|p50|p95",
            [
                (
                    arm,
                    key,
                    "s",
                    _value(m),
                    f"{m['n']}/{m['expected']}",
                    m.get("min"),
                    m.get("max"),
                    m.get("p50"),
                    m.get("p95", m.get("p95_reason")),
                )
                for arm, v in variants.items()
                for key, m in v["times"].items()
            ],
        )
        self.html.append("<details><summary>Attempts and evidence</summary>")
        attempts = execution["attempts"]
        self.table(
            "Attempts",
            "Variant|Case|Repetition|Attempt|Execution|Model|Functional|Verdict|Observations|Expenses",
            [
                (
                    r["arm"],
                    r["case_id"],
                    r["repetition_id"],
                    r["attempt_id"],
                    r["execution_status"],
                    r["model_status"],
                    r["functional_outcome"],
                    r["attempt_verdict"],
                    r["observations"],
                    ", ".join(
                        f"{_fmt(c['amount'])} {c['unit']} {c['scope']} {c['basis']}"
                        for c in r["charges"]
                    ),
                )
                for r in attempts
            ],
        )
        self.table(
            "Attempt times and token usage",
            "Attempt|Start|End|Visible|Source wall (s)|Process (s)|Tokens",
            [
                (
                    r["attempt_id"],
                    r.get("started_at"),
                    r.get("ended_at"),
                    r.get("visible_at"),
                    r.get("wall_s"),
                    r.get("elapsed_s"),
                    r.get("usage"),
                )
                for r in attempts
            ],
        )
        self.html.append("</details>")


def render(result: dict, roots: dict[str, Path], out: Path) -> tuple[str, str]:
    view = _Report()
    view.html.append("<header>")
    view.title("AV Harness evaluation", "h1")
    view.title(
        "Synthetic examples · Not release evidence"
        if result["synthetic"]
        else "Local evidence · Do not publish",
        "p",
    )
    view.table(
        "Series decisions",
        "Series|Verdict|Change|Release|Coverage",
        [
            [
                s[k]
                for k in ("series_id", "verdict", "change", "release", "completeness")
            ]
            for s in result["series"]
        ],
    )
    view.expenses("Report costs · unique charges", result["totals"])
    view.html.append("</header>")
    registry = result["evidence"]
    for entry in result["series"]:
        view.series(entry)
        links, rows = {}, []
        for attempt in entry["execution"]["attempts"]:
            for kind, key in sorted(attempt["evidence"].items()):
                ref = registry[key]
                label = f"{attempt['attempt_id']} · {kind}"
                links[label] = _href(ref, roots, out)
                rows.append(
                    (
                        label,
                        f"{ref.get('root')}:{ref.get('path')}",
                        ref.get("selector"),
                        ref.get("sha256"),
                        ref.get("provenance", "verified")
                        if ref["verified"]
                        else "invalid",
                    )
                )
        view.html.append("<details><summary>Local evidence files</summary>")
        view.table(
            "Evidence", "Attempt and role|File|Selector|SHA-256|Origin", rows, links
        )
        view.html.append("</details></section>")
    view.html.append("</main></body></html>")
    return "\n".join(view.lines) + "\n", "".join(view.html)


_STAGE_NAMES = {
    "baseline": "Baseline refresh",
    "candidate": "Candidate",
    "calibration": "Calibration",
    "judging": "Judging",
}
_MONEY_COLUMNS = "API USD|Subscription USD"
_COVERAGE_STATES = (
    "planned",
    "completed",
    "reused",
    "running",
    "ambiguous",
    "failed",
    "invalid",
    "missing",
)


def _known(value: object) -> object:
    return "unknown" if value is None else value


def _money(vector: dict | None) -> tuple[object, object]:
    if vector is None:
        return "unknown", "unknown"
    return _known(vector["api_usd"]), _known(vector["plan_usd"])


def _render_coverage(view: _Report, snapshot: dict) -> None:
    sections = [("Total", snapshot)] + [
        (label, snapshot["by_stage"][stage]) for stage, label in _STAGE_NAMES.items()
    ]
    view.table(
        "Trial coverage",
        "Stage|Planned|Completed|Reused|Running|Ambiguous|Failed|Invalid|Missing",
        [
            (label, *(section["trials"][state] for state in _COVERAGE_STATES))
            for label, section in sections
        ],
    )
    view.table(
        "Costs by coverage",
        "Stage|Cost|" + _MONEY_COLUMNS,
        [
            (label, key, *_money(section["costs"][key]))
            for label, section in sections
            for key in ("spent", "reserved", "avoided", "to_finish")
        ],
    )


def _render_quote(view: _Report, quote: dict) -> None:
    view.table(
        "Quote (not approval)",
        "Series|Startable",
        [(quote["series_id"], "yes" if quote["startable"] else "no")],
    )
    view.table(
        "Refusals",
        "Code|Field",
        [(issue["code"], issue["field"]) for issue in quote["refusals"]],
    )
    counts = quote["counts"]
    view.table(
        "Trial counts",
        "Cases|Versions (arms)|Repetitions|Models|Work trials|Judging trials",
        [
            (
                counts["cases"],
                counts["arms"],
                counts["repetitions"],
                ", ".join(counts["models"]),
                counts["work"],
                counts["judging"],
            )
        ],
    )
    totals = quote["totals"]
    view.table(
        "Cost bounds",
        "Stage or total|" + _MONEY_COLUMNS,
        [
            (label, *_money(totals["by_stage"][stage]["ceiling"]))
            for stage, label in _STAGE_NAMES.items()
        ]
        + [
            (key, *_money(totals[key]))
            for key in ("first_pass", "with_retries", "maximum")
        ],
    )
    if quote["quota"]:
        view.table(
            "Subscription quota",
            "Window|Points|Source",
            [
                (
                    row["window"],
                    _known(row["points"]),
                    row["source"]
                    if "source" in row
                    else f"{row['model']}: {row['reason']}",
                )
                for row in quote["quota"]
            ],
        )
    else:
        view.title("Subscription quota: none", "h3")
    view.table("Human time", "Active seconds", [(quote["human_s"],)])


def _render_forecast(view: _Report, prediction: dict) -> None:
    state = prediction["state"]
    if state == "estimated":
        view.table(
            "Waiting forecast",
            "Low (s)|Expected (s)|High (s)|Parallel|Trials|Samples|Observed from|Observed to",
            [
                tuple(
                    prediction[key]
                    for key in (
                        "low_s",
                        "expected_s",
                        "high_s",
                        "parallel",
                        "trials",
                        "samples",
                        "observed_from",
                        "observed_to",
                    )
                )
            ],
        )
        view.table(
            "Forecast sources",
            "Series|Adapter|Source",
            [
                (row["series_id"], row["adapter"], row["source_id"])
                for row in prediction["sources"]
            ],
        )
        view.table("Forecast basis", "Match|Trials", list(prediction["basis"].items()))
    else:
        label = "No estimate" if state == "no_estimate" else "Blocked"
        view.title(f"Waiting forecast: {label} ({prediction['reason']})", "h3")
    view.title("Time limits are not a forecast.", "p")


def _render_history(view: _Report, history: list[dict]) -> None:
    view.table(
        "History coverage",
        "Series|State|Basis|Cases|Arms|Repetitions|Completed|Expected|Judging transcripts",
        [
            (
                row["series_id"],
                row["state"],
                row["basis"],
                row["cases"],
                row["arms"],
                row["repetitions"],
                row["completed"],
                row["expected"],
                row["judging"].get("transcripts", "not recorded"),
            )
            for row in history
        ],
    )
    costs, issues, missing = [], [], []
    for row in history:
        series = row["series_id"]
        series_costs = row["costs"]
        judged = row["judging"]["state"] != "not_recorded"
        if not series_costs:
            costs.append(
                (
                    series,
                    None,
                    None,
                    None,
                    "unknown",
                    None,
                    None,
                    "unknown" if judged else "not recorded",
                )
            )
        else:
            recorded_scopes = {
                scope for cost in series_costs for scope in cost["scopes"]
            }
            work_default = None if "work" in recorded_scopes else "unknown"
            judging_default = None if "judging" in recorded_scopes else "unknown"
            for cost in series_costs:
                scopes = cost["scopes"]
                costs.append(
                    (
                        series,
                        cost["basis"],
                        cost["unit"],
                        cost["window"],
                        scopes.get("work", work_default),
                        scopes.get("setup"),
                        scopes.get("calibration"),
                        scopes.get("judging", judging_default)
                        if judged
                        else "not recorded",
                    )
                )
        issues.extend(
            (
                series,
                issue["code"],
                issue["field"],
                issue.get("attempt_id"),
                issue.get("source"),
            )
            for issue in row["issues"]
        )
        missing.extend((series, *case, arm, rep) for case, arm, rep in row["missing"])

    view.table(
        "History costs (recorded charges)",
        "Series|Basis|Unit|Window|Work|Setup|Calibration|Judging",
        costs,
    )
    if issues:
        view.table("History issues", "Series|Code|Field|Attempt|Source", issues)
    if missing:
        view.table(
            "Missing history trials",
            "Series|Source|Case|Version|Arm|Repetition",
            missing,
        )


def render_estimate(doc: dict) -> str:
    """Render the offline quote, coverage, forecast and historical prices as text."""
    view = _Report(text_only=True)
    view.title("Evaluation estimate", "h1")
    if doc["quote"] is not None:
        _render_quote(view, doc["quote"])
        _render_coverage(view, doc["coverage"])
        _render_forecast(view, doc["forecast"])
    _render_history(view, doc["history"])
    return "\n".join(view.lines) + "\n"


def render_status(doc: dict) -> str:
    """Render the ledger's series status and reservations as text."""
    view = _Report(text_only=True)
    view.table(
        "Evaluation budget status",
        "Series|State|Stop scope|Stop reason|Bundle stop reason|Started|Ended",
        [
            tuple(
                doc[key]
                for key in (
                    "series_id",
                    "state",
                    "stop_scope",
                    "stop_reason",
                    "bundle_stop_reason",
                    "started_at",
                    "ended_at",
                )
            )
        ],
    )
    _render_coverage(view, doc["coverage"])
    view.table(
        "Remaining limits and judging hold",
        "Scope|" + _MONEY_COLUMNS + "|Tokens|Turns|Calls|Attempts|Seconds",
        [
            (
                label,
                *(
                    vector[key] if vector is not None else "unknown"
                    for key in DIMENSIONS
                ),
            )
            for label, vector in (
                ("Series left", doc["left"]["series"]),
                ("Period left", doc["left"]["period"]),
                ("Held for judging", doc["held_for_judging"]),
            )
        ],
    )
    view.table(
        "Runs",
        "Run|Series|Stage|Trial|Attempt|State|Result|Error|Requester|Deadline|Overdue",
        [
            (
                run["run_id"],
                run["series_id"],
                _STAGE_NAMES[run["stage"]],
                run["trial_id"],
                run["attempt"],
                run["state"],
                run["status"],
                run["error"],
                run["requester"],
                run["deadline"],
                "yes" if run["overdue"] else "no",
            )
            for run in doc["runs"]
        ],
    )
    return "\n".join(view.lines) + "\n"
