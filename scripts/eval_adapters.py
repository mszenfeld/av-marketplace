"""Translate explicitly selected local records. Never execute archive code or interpret reports."""

import csv
import hashlib
import io
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from eval_contract import (
    Invalid,
    digest,
    fields,
    items,
    loads,
    number,
    require,
    strings,
    text,
    timestamp,
)
from eval_evidence import load_evidence, native, proof_key, read_local


def _read(source: dict, roots: dict, path: Path) -> tuple[bytes, dict]:
    ref = {"root": source["root"], "path": str(path)}
    data = read_local(ref, roots)
    return data, dict(
        ref, sha256=hashlib.sha256(data).hexdigest(), provenance="imported"
    )


def _json(source: dict, roots: dict, path: Path) -> tuple[dict, dict]:
    data, ref = _read(source, roots, path)
    value = loads(data, source["adapter"])
    require(isinstance(value, dict), source["adapter"])
    return value, ref


def _row(
    source: dict, case: str, variant: str, rep: object, key: object, ref: dict
) -> dict:
    for value in (case, variant):
        text(value, source["adapter"] + ".identity")
    require(
        type(rep) in (str, int) and str(rep),
        source["adapter"] + ".rep",
        "missing_field",
    )
    adapter = source["adapter"]
    # CSVs from different benchmark sets can have exactly the same run IDs.
    namespace = (
        source.get("source_id", adapter)
        if adapter in ("plan_bench", "slow_bench")
        else adapter
    )
    return {
        "adapter": adapter,
        "source_id": source.get("source_id", adapter),
        "case_id": case,
        "arm": variant,
        "case_version": None,
        "repetition_id": str(rep),
        "attempt_id": adapter + ":" + digest([namespace, key]),
        "evidence": {"execution": ref},
        "observations": {},
        "observed": {},
        "usage": {},
        "charges": [],
        "issues": [],
        "execution_status": "unobserved",
        "model_status": "unknown",
        "functional_outcome": "unknown",
        "attempt_verdict": "INCOMPLETE",
    }


def _missing(row: dict, key: str) -> None:
    row["issues"].append({"code": "missing_field", "field": row["adapter"] + "." + key})


def _pick(row: dict, raw: dict, names: str, prefix: str = "") -> dict:
    picked = {}
    for key in names.split():
        if key not in raw or raw[key] is None:
            _missing(row, prefix + key)
        elif isinstance(raw[key], (str, int, Decimal)):
            picked[key] = raw[key]
    return picked


def _cost(
    row: dict,
    amount: object,
    scope: str = "work",
    basis: str = "tariff",
    evidence: str = "execution",
    unit: str = "USD",
    window: str = "",
) -> None:
    if amount is None:
        _missing(row, evidence + ".cost_usd")
        return
    charge = {
        "charge_id": f"{row['attempt_id']}:{scope}:{basis}:{window}",
        "scope": scope,
        "basis": basis,
        "amount": number(amount, "amount"),
        "unit": unit,
        "billing_source": "historical",
        "evidence": evidence,
    }
    if window:
        charge["window"] = window
    if basis == "tariff":
        charge["historical"] = True
    row["charges"].append(charge)


def _qa(source: dict, roots: dict) -> list[dict]:
    data, ref = _read(source, roots, Path(source["path"]))
    rows = []
    for i, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        raw = loads(line, "qa")
        require(isinstance(raw, dict), "qa")
        key = [raw.get(k) for k in ("selector", "agent", "n", "k")]
        selector, agent, n, k = key
        require(
            agent in ("be", "fe")
            and type(n) is int
            and n >= 0
            and type(k) is int
            and k > 0,
            "qa.identity",
        )
        row = _row(source, agent, selector, n, key, dict(ref, selector=f"line:{i}"))
        row.update(attempt_number=k, preflight=n == 0)
        row.update(_pick(row, raw, "wall_s elapsed_s"))
        for field in ("wall_s", "elapsed_s"):
            if field in row:
                number(row[field], "qa." + field)
        row["observed"] = _pick(row, raw, "selector resolved_model model_ok")
        row["usage"] = _pick(row, raw, "tokens")
        row["observations"] = _pick(
            row, raw, "accepted timeout format_ok disqualified points"
        )
        if "points" in row["observations"]:
            number(row["observations"]["points"], "qa.points")
        # Invalid can contain a provider response. Keep a classification, never the message.
        invalid = raw.get("invalid")
        row["observations"]["invalid"] = bool(invalid)
        fallback = "fallback" in str(invalid) or raw.get("resolved_model") not in (
            selector,
            None,
        )
        if fallback:
            row["model_status"] = "substituted"
        elif raw.get("model_ok") is True:
            row["model_status"] = "matched"
        row["execution_status"] = (
            "timeout" if raw.get("timeout") else "error" if invalid else "completed"
        )
        _cost(row, raw.get("cost_usd"), "setup" if n == 0 else "work")
        rows.append(row)
    return rows


def _judge_entry(line: bytes) -> dict:
    try:
        entry = loads(line, "judge_session")
    except Invalid as error:
        code = error.issue["code"]
    else:
        require(isinstance(entry, dict), "judge_session")
        return entry
    # A chained decoder error can retain the original transcript line.
    raise Invalid(code, "judge_session")


def _judge_session(source: dict, roots: dict) -> list[dict]:
    data, ref = _read(source, roots, Path(source["path"]))
    session_id = started_at = ended_at = stop = None
    seen = set()
    responded = missing_cost = False
    usage: dict[str, dict[str, Decimal]] = {}
    counts = ("input", "output", "cacheRead", "cacheWrite")
    total = Decimal(0)
    for line in io.BytesIO(data):
        if not line.strip():
            continue
        entry = _judge_entry(line)
        kind = entry.get("type")
        if kind == "session":
            strings(entry, "judge_session.session", "id timestamp")
            require(
                session_id is None or session_id == entry["id"],
                "judge_session.session.id",
                "source_mismatch",
            )
            if session_id is None:
                session_id, started_at = entry["id"], entry["timestamp"]
                timestamp(started_at, "judge_session.session.timestamp")
            continue
        if kind == "message":
            record = entry.get("message")
            if not isinstance(record, dict) or record.get("role") != "assistant":
                continue
        elif kind == "model_usage":
            record = entry
        else:
            continue

        strings(entry, "judge_session.event", "id timestamp")
        key = entry["id"], entry["timestamp"]
        if key in seen:
            continue
        seen.add(key)
        if kind == "message":
            responded = True
            stop = record.get("stopReason")

        details = record.get("usage")
        if details is None:
            missing_cost = True
            continue
        require(isinstance(details, dict), "judge_session.usage")
        strings(record, "judge_session.usage", "provider model")
        model = f"{record['provider']}/{record['model']}"
        if model not in usage:
            usage[model] = dict.fromkeys(counts, Decimal(0))
        for name in counts:
            if name in details:
                usage[model][name] += number(
                    details[name], f"judge_session.usage.{name}"
                )
        ended_at = entry["timestamp"]
        timestamp(ended_at, "judge_session.event.timestamp")

        cost = details.get("cost")
        require(cost is None or isinstance(cost, dict), "judge_session.usage.cost")
        amount = cost.get("total") if cost is not None else None
        if amount is None:
            missing_cost = True
        else:
            total += number(amount, "judge_session.usage.cost.total")

    require(responded, "judge_session.usage", "missing_field")
    require(session_id is not None, "judge_session.session.id", "missing_field")
    row = _row(source, "unassigned", "judge", "judging", session_id, ref)
    row.update(
        repetition_id=None,
        observed={"edition": "omp"},
        usage=usage,
        started_at=started_at,
        ended_at=ended_at,
        execution_status=(
            "completed"
            if stop == "stop"
            else "error"
            if stop in ("error", "aborted")
            else "interrupted"
        ),
    )
    if missing_cost:
        _missing(row, "usage.cost.total")
    else:
        _cost(row, total, scope="judging")
    return [row]


def _csv_value(value: str) -> object:
    if value in ("True", "False"):
        return value == "True"
    try:
        return number(Decimal(value), "csv.number")
    except InvalidOperation as error:
        raise Invalid("invalid_field", "csv.number") from error


def _bench(source: dict, roots: dict) -> list[dict]:
    data, ref = _read(source, roots, Path(source["path"]))
    plan = source["adapter"] == "plan_bench"
    scores = (
        "accepted timeout rubric_mean truth_recall"
        if plan
        else "judged planted_found n_planted n_invalid"
    )
    usage = "totalTokens cacheRead cacheWrite" if plan else "totalTokens"
    rows = []
    for i, raw in enumerate(csv.DictReader(io.StringIO(data.decode("utf-8"))), 2):
        strings(raw, "csv", "task arm rep attempt")
        key = [raw[k] for k in ("task", "arm", "rep", "attempt")]
        row = _row(source, *key[:3], key, dict(ref, selector=f"row:{i}"))
        allowed = ("valid wall_min cost_total_usd " + scores + " " + usage).split()
        values = {k: _csv_value(raw[k]) for k in allowed if raw.get(k)}
        row["observations"] = _pick(row, values, "valid " + scores)
        row["usage"] = _pick(row, values, usage)
        row["attempt_number"] = int(raw["attempt"])
        if "wall_min" in values:
            row["wall_s"] = values["wall_min"] * 60
        else:
            _missing(row, "wall_min")
        row["execution_status"] = (
            "timeout"
            if values.get("timeout")
            else "completed"
            if values.get("valid")
            else "error"
        )
        _cost(row, values.get("cost_total_usd"))
        for field in ("quota_5h", "quota_7d", "quota_7d_fable"):
            if plan and raw.get(field):
                _cost(
                    row,
                    _csv_value(raw[field]),
                    basis="quota",
                    unit="percentage_points",
                    window=field,
                )
        rows.append(row)
    return rows


def _cards(source: dict, roots: dict) -> list[dict]:
    tables = []
    for filename in ("plan_cost.json", "timeline.json"):
        data, ref = _read(source, roots, Path(source["path"]) / filename)
        table = {}
        for i, record in enumerate(items(loads(data, filename), filename, empty=True)):
            require(isinstance(record, dict), filename)
            strings(record, filename, "card")
            require(
                record["card"] not in table, filename + ".card", "identity_conflict"
            )
            table[record["card"]] = record, dict(ref, selector=f"/{i}")
        tables.append(table)
    costs, spans = tables
    rows = []
    for key in sorted(costs.keys() | spans.keys()):
        pc, amount_ref = costs.get(key, ({}, None))
        tl, time_ref = spans.get(key, ({}, None))
        row = _row(source, key, "field", 1, key, amount_ref or time_ref)
        if time_ref:
            row["evidence"]["timeline"] = time_ref
        plan, impl = pc.get("plan", {}).get("cost"), pc.get("impl", {}).get("cost")
        if plan is not None and impl is not None:
            _cost(row, number(plan, "plan.cost") + number(impl, "impl.cost"))
        else:
            _missing(row, "plan.cost" if plan is None else "impl.cost")
        if pc.get("review_wall_min") is not None:
            _cost(
                row,
                number(pc["review_wall_min"], "review_wall_min") * Decimal("0.51"),
                basis="forecast",
            )
        if tl.get("wall_total_min") is not None:
            row["wall_s"] = number(tl["wall_total_min"], "wall_total_min") * 60
        else:
            _missing(row, "wall_total_min")
        roles = {
            role: {
                k: v
                for k, v in info.items()
                if k in ("served", "requested", "thinking")
            }
            for role, info in (pc.get("roles") or {}).items()
            if isinstance(info, dict)
        }
        versions = {
            k: v for k, v in (tl.get("versions") or {}).items() if isinstance(v, str)
        }
        row["observed"] = {"roles": roles, "versions": versions}
        quality = tl.get("quality") or {}
        scores = row["observations"]
        for field in ("dl_fix_rounds", "owner_remarks", "repair_auto", "repair_owner"):
            if field in quality:
                scores[field] = (
                    quality[field] if isinstance(quality[field], int) else None
                )
        for field, names in [
            ("cr_findings", ("CRITICAL", "HIGH", "MEDIUM", "LOW")),
            ("verification", ("fail", "total")),
        ]:
            if isinstance(quality.get(field), dict):
                scores[field] = {
                    k: v
                    for k, v in quality[field].items()
                    if k in names and isinstance(v, int)
                }
        result = (tl.get("qa") or {}).get("result")
        scores["qa_result"] = result if isinstance(result, str) else None
        rows.append(row)
    return rows


def _replay(source: dict, roots: dict) -> list[dict]:
    raw, ref = _json(source, roots, Path(source["path"]))
    rows = []
    arms = set()
    seen = defaultdict(set)
    for arm in items(raw.get("arms"), "replay.arms"):
        strings(arm, "replay.arm", "name sha")
        name = arm["name"]
        require(name not in arms, "replay.arm.name", "duplicate_id")
        arms.add(name)
        pointer = name.replace("~", "~0").replace("/", "~1")
        for i, segment in enumerate(
            items(raw.get("results", {}).get(name), "replay.segments")
        ):
            case = segment.get("id")
            row = _row(
                source,
                case,
                name,
                1,
                [arm["sha"], case, ref["sha256"]],
                dict(ref, selector=f"/results/{pointer}/{i}"),
            )
            require(name not in seen[case], "replay.segments.id", "duplicate_id")
            seen[case].add(name)
            rounds = items(segment.get("rounds"), "rounds", empty=True)
            row.update(
                source_level=1,
                model_status="not_applicable",
                execution_status="completed",
                usage={"state": "not_applicable", "reason": "no_model"},
            )
            row["observed"] = _pick(row, arm, "sha version", "arms.")
            row["observations"] = {
                "rounds": len(rounds),
                "gate_open": segment.get("gate_open"),
                "outcomes": [r.get("outcome") for r in rounds],
                "source_verdict": raw.get("verdict"),
            }
            rows.append(row)
    for row in rows:
        if seen[row["case_id"]] != arms:
            row["issues"].append(
                {"code": "unpaired_segment", "field": "replay.segments.id"}
            )
    return rows


def _metadata(row: dict, meta: dict, folder: Path, source: dict, roots: dict) -> None:
    adapter = row["adapter"]
    facts = meta.get("facts") or meta
    harness = facts.get("harness") or {}
    arm = meta.get("arm") or {}
    obs = row["observed"]
    obs.update(
        edition=harness.get("name") or ("claude" if meta.get("claude") else None),
        harness_version=harness.get("version")
        or meta.get("claude")
        or meta.get("omp_version"),
        revision=arm.get("sha"),
        config_sha256=facts.get("settings_sha256"),
        plugin_version=arm.get("plugin_version") or arm.get("delivery_version"),
        requested_model=meta.get("reviewer") or harness.get("session_model"),
        reasoning=harness.get("thinking"),
        roles={
            k: v for k, v in (harness.get("roles") or {}).items() if isinstance(v, str)
        }
        or None,
    )
    for key in ("edition", "harness_version", "revision", "plugin_version"):
        if not obs[key]:
            _missing(row, "meta." + key)
    aliases = {
        "inputTokens": "input",
        "outputTokens": "output",
        "cacheCreationInputTokens": "cacheWrite",
        "cacheReadInputTokens": "cacheRead",
    }
    row["usage"] = {
        model: {
            aliases.get(k, k): v
            for k, v in usage.items()
            if k in aliases or k in ("input", "output", "cacheWrite", "cacheRead")
        }
        for model, usage in (facts.get("model_usage") or {}).items()
    }
    row.update(_pick(row, meta, "started wall_s series", "meta."))
    if "wall_s" in row:
        number(row["wall_s"], "meta.wall_s")
    row["started_at"] = row.pop("started", None)
    kind = meta.get("run_kind") or (meta.get("review") or {}).get("kind")
    if adapter == "review":
        kind = meta.get("result_subtype")
        if meta.get("is_error") is False:
            kind = "completed"
    row["execution_status"] = {
        "completed": "completed",
        "findings": "completed",
        "timeout": "timeout",
        "cost-limit": "limit",
        "over-limit": "limit",
        "success": "completed",
    }.get(kind, "error")
    scores = row["observations"]
    scores["run_kind"] = kind
    if adapter == "debug":
        obs["input_sha256"] = meta.get("inputs_sha256")
        return
    try:
        case, ref = _json(
            source, roots, folder.parent.parent / "cases" / (row["case_id"] + ".json")
        )
        row["evidence"]["case"] = ref
        require(case.get("id") == row["case_id"], "case.id", "source_mismatch")
        obs.update(initial_sha=case.get("base"), head=case.get("head"))
        scores["case_kind"] = case.get("kind")
        if adapter == "delivery":
            obs["input_sha256"] = case.get("plans", {}).get(arm.get("sha"))
        if adapter == "plan_reviewer":
            obs["input_sha256"] = case.get("plan_sha256")
    except Invalid as error:
        row["issues"].append(dict(error.issue, proof="case"))
    if adapter == "delivery":
        scores.update(_pick(row, meta, "delivery_completed high_critical", "meta."))
        missing = meta.get("tasks_missing")
        scores["tasks_missing"] = (
            [n for n in missing if type(n) is int]
            if isinstance(missing, list)
            else missing
        )
        checks = (meta.get("summary") or {}).get("verification") or {}
        scores["verification"] = _pick(
            row, checks, "pass fail manual none", "meta.summary.verification."
        )
    else:
        if adapter == "plan_reviewer":
            row["source_level"] = 2
        try:
            grade, ref = _json(source, roots, folder / "judged.json")
            require(
                grade.get("run_id") == row["run_id"], "judged.run_id", "source_mismatch"
            )
            row["evidence"]["judgment"] = ref
            if adapter == "review":
                scalar, hits = (
                    "important_total km_found km_total false_alarms harmful_fix",
                    ("important_found",),
                )
            else:
                scalar, hits = (
                    "blocker_refs defect_refs false_blockers",
                    ("blocker_found", "defect_found"),
                )
            scores.update(_pick(row, grade, scalar, "judged."))
            for key in hits:
                if isinstance(grade.get(key), list):
                    scores[key] = len(grade[key])
                else:
                    _missing(row, "judged." + key)
        except Invalid as error:
            row["issues"].append(dict(error.issue, proof="judgment"))


def _bind_ledger_retries(rows: list[dict]) -> None:
    """A missing run directory can still have an exact, corroborated unit in this ledger."""
    identities = defaultdict(set)
    unmatched = []
    for row in rows:
        # Run IDs end in __rN__YYYYMMDD-HHMMSS. Never assign a unit from the timestamp alone.
        match = re.fullmatch(r"(.+__r([0-9]+))__[0-9]{8}-[0-9]{6}", row["run_id"])
        if not match:
            continue
        if row["repetition_id"] is None:
            unmatched.append((row, match[1]))
        elif row["repetition_id"] == match[2]:
            identities[match[1]].add((row["case_id"], row["arm"], row["repetition_id"]))
    for row, prefix in unmatched:
        if len(identities[prefix]) == 1:
            ((row["case_id"], row["arm"], row["repetition_id"]),) = identities[prefix]


def _runs(source: dict, roots: dict) -> list[dict]:
    path = Path(source["path"])
    debug = source["adapter"] == "debug"
    selected, events = {}, defaultdict(dict)
    if debug:
        scenario, scenario_ref = _json(source, roots, path)
        for i, run in enumerate(
            items(scenario.get("runs"), "scenario.runs", empty=True)
        ):
            strings(run, "scenario", "run_id")
            selected[run["run_id"]] = run, dict(scenario_ref, selector=f"/runs/{i}")
    else:
        selected[path.name] = None
    if source.get("ledger"):
        data, ledger = _read(source, roots, Path(source["ledger"]))
        for i, line in enumerate(data.splitlines(), 1):
            event = loads(line, "ledger")
            strings(event, "ledger", "run_id event")
            name = event["event"]
            require(name in ("start", "end"), "ledger.event")
            entry = events[event["run_id"]]
            require(
                name not in entry or entry[name][0] == event,
                "ledger.event",
                "identity_conflict",
            )
            entry[name] = event, dict(ledger, selector=f"line:{i}")
            if "at" in event:
                text(event["at"], "ledger.at")
    rows = []
    for key in sorted(selected.keys() | events.keys()):
        require(Path(key).name == key, "run_id", "unsafe_path")
        folder = path.parent / key
        event = events[key]
        try:
            meta, ref = _json(source, roots, folder / "meta.json")
        except Invalid as error:
            if not event or error.issue["code"] != "evidence_missing":
                raise
            # A start without metadata is a real expense risk, not an invented repetition.
            meta, ref = {}, next(iter(event.values()))[1]
        require(not meta or meta.get("run_id") == key, "meta.run_id", "source_mismatch")
        arm = meta.get("arm") or {}
        case = meta.get("scenario" if debug else "case")
        variant = meta.get("arm_name") or arm.get("sha")
        row = _row(
            source,
            case or "unassigned",
            variant or "unassigned",
            meta.get("rep", "unassigned"),
            key,
            ref,
        )
        row["run_id"] = key
        if meta:
            _metadata(row, meta, folder, source, roots)
        else:
            _missing(row, "meta.json")
            row["repetition_id"] = None
        if debug and key in selected:
            run, ref = selected[key]
            row["evidence"]["scenario"] = ref
            row["observations"].update(
                passed=run.get("passed"),
                reps=scenario.get("reps"),
                criteria={
                    k: v.get("verdict") for k, v in run.get("criteria", {}).items()
                },
            )
            row["observed"].update(
                scenario_sha=scenario.get("sha"),
                delivery_version=scenario.get("delivery_version"),
            )
            if (scenario.get("sha"), scenario.get("scenario"), run.get("rep")) != (
                arm.get("sha"),
                case,
                meta.get("rep"),
            ):
                row["issues"].append({"code": "source_mismatch", "field": "scenario"})
            try:
                judge, ref = _json(source, roots, folder / "judge.json")
                row["evidence"]["judge"] = ref
                row["observed"]["judge"] = _pick(row, judge, "model thinking", "judge.")
                row["judgment_hashes"] = _pick(
                    row, run, "inputs_sha256 packet_sha256 brief_sha256", "scenario."
                )
                if any(judge.get(k) != v for k, v in row["judgment_hashes"].items()):
                    row["issues"].append(
                        {"code": "invalid_judgment", "field": "debug.judge"}
                    )
                _cost(row, judge.get("cost_usd"), "judging", evidence="judge")
            except Invalid as error:
                row["issues"].append(dict(error.issue, proof="judge"))
        for name, (payload, ref) in event.items():
            row["evidence"][name] = ref
            if name == "start":
                row["ledger_order"] = int(ref["selector"].split(":")[1])
            if not meta and "at" in payload:
                row["ledger_" + name] = payload["at"]
        amount = meta.get("cost_usd")
        if "end" in event:
            recorded = event["end"][0].get("cost_usd")
            if (
                recorded is not None
                and amount is not None
                and abs(recorded - amount) > Decimal("0.00005")
            ):
                row["issues"].append(
                    {"code": "identity_conflict", "field": "ledger.cost_usd"}
                )
                amount = None
            elif recorded is not None:
                amount = recorded
        elif "start" in event:
            row["execution_status"] = "interrupted"
        _cost(row, amount, evidence="end" if "end" in event else "execution")
        rows.append(row)
    if events:
        _bind_ledger_retries(rows)
    return rows


def _link(rows: list[dict], ref: dict, roots: dict) -> None:
    attempt = native(loads(load_evidence(ref, roots), "attempt"), roots, linked=True)
    proof = attempt["evidence"].get("execution")
    require(
        isinstance(proof, dict) and "sha256" in proof,
        "attempt_ref.execution",
        "source_mismatch",
    )
    matches = [
        r for r in rows if proof_key(r["evidence"]["execution"]) == proof_key(proof)
    ]
    require(len(matches) == 1, "attempt_ref.execution", "source_mismatch")
    (row,) = matches
    require(
        not any(
            issue["code"]
            in (
                "identity_conflict",
                "invalid_judgment",
                "source_mismatch",
                "unpaired_segment",
            )
            for issue in row["issues"]
        ),
        "attempt_ref",
        "source_mismatch",
    )
    if attempt["execution_status"] == "completed":
        require(
            not row.get("preflight")
            and row["observations"].get("accepted") is not False
            and row["observed"].get("model_ok") is not False,
            "attempt_ref",
            "source_mismatch",
        )
    observed = attempt["observed"]
    expected = row["observed"]
    for key in (
        "revision",
        "edition",
        "harness_version",
        "initial_sha",
        "input_sha256",
        "config_sha256",
    ):
        require(
            expected.get(key) is None or expected[key] == observed.get(key),
            key,
            "source_mismatch",
        )
    for key in ("selector", "requested_model", "resolved_model"):
        if expected.get(key):
            require(
                any(r["requested_model"] == expected[key] for r in observed["roles"]),
                key,
                "source_mismatch",
            )
    require(
        row["execution_status"] == attempt["execution_status"]
        and row["model_status"] != "substituted"
        and row["repetition_id"] == attempt["repetition_id"],
        "attempt_ref",
        "source_mismatch",
    )
    for key in row["observations"].keys() & attempt["observations"].keys():
        require(
            row["observations"][key] == attempt["observations"][key],
            "observations",
            "source_mismatch",
        )
    if expected.get("plugin_version") and len(observed["plugins"]) == 1:
        (plugin,) = observed["plugins"].values()
        require(
            plugin["version"] == expected["plugin_version"],
            "plugin_version",
            "source_mismatch",
        )
    for charge in row["charges"]:
        amounts = [
            c["amount"]
            for c in attempt["charges"]
            if all(
                c.get(k) == charge.get(k) for k in ("basis", "unit", "scope", "window")
            )
        ]
        require(
            amounts and sum(amounts) == charge["amount"], "charges", "source_mismatch"
        )
    attempt["archive"] = {
        "adapter": row["adapter"],
        "observations": row["observations"],
        "observed": expected,
        "usage": row["usage"],
        "source_id": row["source_id"],
        "case_id": row["case_id"],
    }
    for key in ("wall_s", "elapsed_s", "source_level"):
        if key in row:
            attempt[key] = row[key]
    for key, evidence in row["evidence"].items():
        if key != "execution":
            attempt["evidence"]["archive_" + key] = evidence
    attempt["evidence"]["record"] = ref
    row.clear()
    row.update(attempt)


READERS = {
    "qa": _qa,
    "judge_session": _judge_session,
    "plan_bench": _bench,
    "slow_bench": _bench,
    "cards": _cards,
    "plan_replay": _replay,
    "review": _runs,
    "plan_reviewer": _runs,
    "delivery": _runs,
    "debug": _runs,
}


def read_source(source: dict, roots: dict[str, Path]) -> list[dict]:
    fields(
        source,
        "source",
        "adapter root path consent",
        "source_id ledger attempt_ref sha256",
    )
    require(
        source["consent"] in ("public", "local_only"),
        "source.consent",
        "consent_denied",
    )
    strings(source, "source", "adapter root path")
    if "source_id" in source:
        text(source["source_id"], "source.source_id")
    adapter = source["adapter"]
    if adapter == "native":
        ref = {k: source[k] for k in ("root", "path", "sha256") if k in source}
        row = native(loads(load_evidence(ref, roots), "attempt"), roots)
        row["evidence"]["record"] = ref
        rows = [row]
    else:
        require(adapter in READERS, "source.adapter", "unsupported_adapter")
        if "ledger" in source:
            text(source["ledger"], "source.ledger")
        try:
            rows = READERS[adapter](source, roots)
            if "attempt_ref" in source:
                _link(rows, source["attempt_ref"], roots)
        except Invalid:
            raise
        except (KeyError, AttributeError, TypeError, ValueError, csv.Error) as error:
            raise Invalid("invalid_record", adapter) from error
    for row in rows:
        row["consent"] = source["consent"]
    return rows
