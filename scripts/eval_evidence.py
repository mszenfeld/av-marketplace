"""Local evidence boundary, independent grading and logical work identity."""

import hashlib
from collections import defaultdict
from pathlib import Path

from eval_contract import (
    ARMS,
    BASES,
    Invalid,
    digest,
    document,
    fields,
    items,
    loads,
    normalize_arm,
    number,
    require,
    sha,
    strings,
    text,
    timestamp,
)

STATUSES = ("completed", "error", "timeout", "limit", "interrupted", "unobserved")
COST_SCOPES = ("work", "setup", "calibration", "judging")


def local_path(ref: dict, roots: dict[str, Path]) -> Path:
    strings(ref, "evidence", "root path")
    root = roots.get(ref["root"])
    name = ref["path"]
    require(
        root is not None
        and not Path(name).is_absolute()
        and ".." not in Path(name).parts
        and ":" not in name
        and "\x00" not in name,
        "evidence.path",
        "unsafe_path",
    )
    try:
        base = root.resolve(strict=True)
        resolved = (base / name).resolve()
    except (OSError, RuntimeError) as error:
        raise Invalid("evidence_missing", "evidence.path") from error
    require(resolved.is_relative_to(base), "evidence.path", "unsafe_path")
    return resolved


def read_local(ref: dict, roots: dict[str, Path]) -> bytes:
    path = local_path(ref, roots)
    try:
        require(path.is_file(), "evidence.path", "evidence_missing")
        return path.read_bytes()
    except OSError as error:
        raise Invalid("evidence_missing", "evidence.path") from error


def load_evidence(ref: dict, roots: dict[str, Path]) -> bytes:
    fields(ref, "evidence", "root path sha256", "selector")
    sha(ref["sha256"], "evidence.sha256")
    if "selector" in ref:
        text(ref["selector"], "evidence.selector")
    data = read_local(ref, roots)
    require(
        hashlib.sha256(data).hexdigest() == ref["sha256"],
        "evidence.sha256",
        "evidence_mismatch",
    )
    return data


def proof_key(ref: dict) -> tuple[str, str]:
    return ref["sha256"], ref.get("selector", "")


def unit(row: dict) -> tuple:
    return tuple(
        row.get(k)
        for k in ("series_id", "arm", "case_id", "case_version", "repetition_id")
    )


def _status(observed: dict) -> str:
    fields(
        observed,
        "observed",
        "edition harness_version revision plugins instructions_sha256 test_version "
        "grader_version roles uses_model config_sha256 tools limits input_sha256",
        "initial_sha initial_state_sha256",
    )
    arm = dict(observed)
    require(
        ("initial_sha" in arm) != ("initial_state_sha256" in arm),
        "observed.initial_sha",
    )
    for key in ("initial_sha", "initial_state_sha256", "input_sha256"):
        if key in arm:
            sha(arm.pop(key), "observed." + key, 40 if key == "initial_sha" else 64)
    for tool in items(arm.pop("tools"), "observed.tools", empty=True):
        text(tool, "observed.tools")
    limits = arm.pop("limits")
    require(isinstance(limits, dict), "observed.limits")
    for limit in limits.values():
        number(limit, "observed.limits")
    roles = items(observed["roles"], "observed.roles", empty=True)
    arm["roles"] = []
    status = "matched" if roles else "not_applicable"
    for role in roles:
        require(
            isinstance(role, dict) and "actual_models" in role,
            "observed.roles.actual_models",
            "missing_field",
        )
        arm["roles"].append({k: v for k, v in role.items() if k != "actual_models"})
    normalize_arm(arm, "observed", arm["edition"])
    for role in roles:
        turns = items(role["actual_models"], "actual_models", empty=True)
        if not turns and status == "matched":
            status = "unknown"
        for turn in turns:
            fields(turn, "actual_models", "model reasoning")
            strings(turn, "actual_models", "model reasoning")
            if (
                turn["model"] != role["requested_model"]
                or turn["reasoning"] != role["reasoning"]
            ):
                status = "substituted"
    return status


def _grade(row: dict, data: bytes) -> None:
    grade = loads(data, "judgment")
    fields(
        grade,
        "judgment",
        "attempt_id output_sha256 grader_version criterion_id outcome metrics",
    )
    require(
        grade["attempt_id"] == row["attempt_id"]
        and grade["outcome"] in ("success", "failure")
        and grade["output_sha256"] == row["evidence"]["output"]["sha256"]
        and grade["grader_version"] == row["observed"]["grader_version"]
        and isinstance(grade["metrics"], dict),
        "judgment",
        "invalid_judgment",
    )
    text(grade["criterion_id"], "judgment.criterion_id")
    for value in grade["metrics"].values():
        if isinstance(value, dict):
            fields(value, "judgment.metrics", "numerator denominator")
            for part in value.values():
                number(part, "judgment.metrics")
        else:
            number(value, "judgment.metrics")
    require(
        row["observations"] == grade["metrics"], "judgment.metrics", "invalid_judgment"
    )
    row.update(criterion_id=grade["criterion_id"], functional_outcome=grade["outcome"])


def native(record: dict, roots: dict[str, Path], *, linked: bool = False) -> dict:
    document(record, "attempt")
    names = "series_id arm case_id case_version repetition_id attempt_id"
    fields(
        record,
        "attempt",
        names
        + " schema_version kind plan_sha256 retry_of started_at ended_at visible_at "
        "queue_s human_wait_s human_active_s observed usage charges observations evidence execution_status",
        "quality_baseline_id",
    )
    strings(record, "attempt", names)
    if "quality_baseline_id" in record:
        text(record["quality_baseline_id"], "attempt.quality_baseline_id")
    require(record["arm"] in ARMS, "attempt.arm")
    sha(record["plan_sha256"], "attempt.plan_sha256")
    if record["retry_of"] is not None:
        text(record["retry_of"], "attempt.retry_of")
    start = timestamp(record["started_at"], "attempt.started_at")
    for key in ("ended_at", "visible_at"):
        if record[key] is not None:
            require(timestamp(record[key], key) >= start, key, "reversed_interval")
    for key in ("queue_s", "human_wait_s", "human_active_s"):
        if record[key] is not None:
            number(record[key], key)
    require(record["execution_status"] in STATUSES, "attempt.execution_status")
    model = _status(record["observed"])
    row = dict(
        record,
        model_status=model,
        functional_outcome="unknown",
        issues=[],
        attempt_verdict="INCOMPLETE",
    )
    if model == "unknown":
        row["issues"].append({"code": "missing_field", "field": "actual_models"})
    if row["execution_status"] == "completed" and row["ended_at"] is None:
        row["issues"].append({"code": "missing_field", "field": "attempt.ended_at"})
    if model == "not_applicable":
        require(row["usage"] is None, "attempt.usage")
        row["usage"] = {"state": "not_applicable", "reason": "no_model"}
    else:
        fields(row["usage"], "attempt.usage", "input output cache_read cache_write")
        for count in row["usage"].values():
            require(count is None or type(count) is int and count >= 0, "attempt.usage")
    require(isinstance(row["observations"], dict), "attempt.observations")
    for value in row["observations"].values():
        if isinstance(value, dict):
            fields(value, "attempt.observations", "numerator denominator")
            for part in value.values():
                number(part, "attempt.observations")
        else:
            number(value, "attempt.observations")
    charges = []
    for cost in items(row["charges"], "charges", empty=True):
        fields(
            cost,
            "charges",
            "charge_id scope basis amount unit billing_source evidence",
            "tariff_version window",
        )
        strings(cost, "charges", "charge_id unit billing_source evidence")
        require(cost["basis"] in BASES and cost["scope"] in COST_SCOPES, "charges")
        if cost["basis"] == "quota" or "window" in cost:
            text(cost.get("window"), "charges.window")
        if cost["basis"] == "tariff" and not cost.get("tariff_version"):
            cost = dict(cost, historical=True)
        if cost.get("tariff_version") is not None:
            text(cost["tariff_version"], "charges.tariff_version")
        number(cost["amount"], "charges.amount")
        charges.append(cost)
    row["charges"] = charges
    proof = row["evidence"]
    fields(proof, "attempt.evidence", "", "input execution output judgment billing audit")
    required = {"input", "execution"} | {c["evidence"] for c in row["charges"]}
    if row["execution_status"] == "completed":
        required.update(("output", "judgment"))
    artifacts = set()
    for key in sorted(
        required | proof.keys(), key=lambda name: (name == "judgment", name)
    ):
        try:
            require(key in proof, "evidence." + key, "evidence_missing")
            data = load_evidence(proof[key], roots)
            require(
                "selector" not in proof[key] or linked and key == "execution",
                "evidence.selector",
            )
            if key in ("execution", "output", "judgment", "audit"):
                identity = proof_key(proof[key])
                require(identity not in artifacts, "evidence." + key, "evidence_reused")
                artifacts.add(identity)
            if key == "input":
                require(
                    proof[key]["sha256"] == row["observed"]["input_sha256"],
                    "input_sha256",
                    "evidence_mismatch",
                )
            if (
                key == "judgment"
                and row["execution_status"] == "completed"
                and not any(issue.get("proof") == "output" for issue in row["issues"])
            ):
                _grade(row, data)
        except Invalid as error:
            row["issues"].append(dict(error.issue, proof=key))
    if row["issues"] or model == "substituted":
        row["functional_outcome"] = "unknown"
    return row


def attempt_facts(row: dict, *, across_series: bool = False) -> dict:
    """Compare facts, not file locations or the enclosing comparison's identity."""
    excluded = ("series_id", "plan_sha256", "scope", "consent") if across_series else ()
    facts = {k: v for k, v in row.items() if k not in excluded}
    facts["evidence"] = {
        k: proof_key(v)
        for k, v in row["evidence"].items()
        if k != "record" and isinstance(v, dict) and "sha256" in v
    }
    return facts


def _completes(before: dict, after: dict) -> bool:
    if (
        before["execution_status"] != "interrupted"
        or before.get("ended_at") is not None
    ):
        return False
    for key, value in before.items():
        if key == "evidence":
            if any(after[key].get(role) != ref for role, ref in value.items()):
                return False
        elif key not in (
            "execution_status",
            "functional_outcome",
            "visible_at",
            "ended_at",
        ) and value != after.get(key):
            return False
    return before.get("visible_at") is None or before["visible_at"] == after.get(
        "visible_at"
    )


def _retry_chain(group: list[dict]) -> list[dict] | None:
    # IDs determine succession. Coarse clocks can give several retries the same timestamp.
    following = {row["retry_of"]: row for row in group}
    if len(following) != len(group):
        return None
    chain = []
    parent = None
    while parent in following:
        row = following.pop(parent)
        if chain:
            prior = chain[-1]
            if (
                prior["execution_status"] == "completed"
                or not prior["ended_at"]
                or timestamp(prior["ended_at"], "ended_at")
                > timestamp(row["started_at"], "started_at")
            ):
                return None
        chain.append(row)
        parent = row["attempt_id"]
    return None if following else chain


def reconcile(
    records: list[dict], maximum: int | None
) -> tuple[list[dict], list[dict]]:
    """Normalize copies before grouping; quarantine ambiguous identities, never pick a winner."""
    problems = []
    by_id = {}
    disputed = set()
    for row in sorted(records, key=lambda a: (a["attempt_id"], digest(a["evidence"]))):
        aid = row["attempt_id"]
        if aid not in by_id:
            by_id[aid] = row
            continue
        old, new = attempt_facts(by_id[aid]), attempt_facts(row)
        if old == new or _completes(new, old):
            continue
        if _completes(old, new):
            by_id[aid] = row
        else:
            disputed.add(aid)
            problems.append(
                {"code": "identity_conflict", "field": "attempt_id", "attempt_id": aid}
            )
    proofs, charges = {}, {}
    bad_charges = set()
    for aid, row in by_id.items():
        for key in ("execution", "judgment"):
            ref = row["evidence"].get(key)
            if (
                isinstance(ref, dict)
                and isinstance(ref.get("sha256"), str)
                and isinstance(ref.get("selector", ""), str)
            ):
                owner = proofs.setdefault(proof_key(ref), aid)
                if owner != aid:
                    disputed.add(aid)
                    problems.append(
                        {"code": "evidence_reused", "field": key, "attempt_id": aid}
                    )
        for charge in row["charges"]:
            cid = charge["charge_id"]
            if charges.setdefault(cid, charge) != charge:
                bad_charges.add(cid)
                problems.append(
                    {
                        "code": "identity_conflict",
                        "field": "charge_id",
                        "attempt_id": aid,
                    }
                )
    groups = defaultdict(list)
    for aid, row in by_id.items():
        if aid not in disputed:
            if bad_charges:
                row = dict(
                    row,
                    charges=[
                        c for c in row["charges"] if c["charge_id"] not in bad_charges
                    ],
                )
            groups[unit(row)].append(row)
    result = []
    for key in sorted(groups, key=lambda group: tuple(v or "" for v in group)):
        group = groups[key]
        if any("adapter" in row for row in group):
            group.sort(
                key=lambda r: (
                    r.get("attempt_number", r.get("ledger_order", 0)),
                    r.get("started_at") or "",
                    r["attempt_id"],
                )
            )
        elif maximum is not None:
            chain = _retry_chain(group)
            if chain is None:
                problems.append(
                    {"code": "invalid_retry", "attempt_id": group[0]["attempt_id"]}
                )
                group = [dict(row, functional_outcome="unknown") for row in group]
            else:
                group = chain
            if len(group) > maximum:
                problems.append(
                    {
                        "code": "attempt_limit",
                        "attempt_id": group[maximum]["attempt_id"],
                    }
                )
        result.extend(group)
    return result, problems
