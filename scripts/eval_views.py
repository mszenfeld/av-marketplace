"""Text and script-free HTML share cells. Neither renderer evaluates a rule."""

import os
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import quote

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
        return encode(value).decode()
    return str(value).replace("\t", " ").replace("\n", " ").replace("\r", " ")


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
    def __init__(self) -> None:
        self.html = [
            '<!doctype html><html lang="en"><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>AV Harness evaluation</title><style>",
            STYLE,
            "</style><body><main>",
        ]
        self.lines = []

    def title(self, line: str, tag: str = "h2") -> None:
        self.lines.append(_fmt(line))
        self.html.append(f"<{tag}>{escape(line)}</{tag}>")

    def table(
        self, title: str, headings: str, rows: list, links: dict | None = None
    ) -> None:
        if not rows:
            return
        self.title(title, "h3")
        cols = headings.split("|")
        self.lines.append("\t".join(cols))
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
