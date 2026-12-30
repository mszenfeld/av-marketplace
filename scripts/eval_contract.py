"""Version 1 of the offline evaluation contract. No environment-derived defaults."""

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from typing import NoReturn

SPLITS = ("work", "calibration", "holdout")
SCOPES = ("required", "informational")
DIRECTIONS = ("higher", "lower", "neutral")
BASES = ("paid", "quota", "tariff", "forecast")
ARMS = ("baseline", "candidate")
BLOCKING_METRICS = {"success_rate": "higher", "unfinished_rate": "lower"}
EXECUTION_MODES = ("manual", "automated")
QA_PLANNER = "qa:test-planner"
QA_REVIEWER = "qa:test-plan-reviewer"
AGENT_ROLES = {
    QA_PLANNER: "plan",
    QA_REVIEWER: "advisor",
    "qa:config-author": "plan",
    "qa:be-tester": "tester",
    "qa:fe-tester": "tester",
    "qa:desktop-tester": "tester",
    "code-review:security-auditor": "code_review",
    "code-review:code-quality-auditor": "code_review",
    "code-review:documentation-auditor": "code_review",
    "code-review:challenger": "challenger",
    "code-review:cross-verifier": "challenger",
    "code-review:overview-reader": "challenger",
    "code-review:composition-analyst": "analyst",
    "code-review:decision-analyst": "analyst",
    "code-review:feedback-analyzer": "analyst",
    "code-review:fix-auto": "executor",
    "delivery:implementer": "executor",
    "delivery:task-reviewer": "code_review",
    "python-developer:developer": "executor",
    "frontend-developer:developer": "executor",
    "php-developer:developer": "executor",
    "rust-developer:developer": "executor",
}


def arms(plan: dict) -> tuple[str, ...]:
    """Return the work arms required by this plan."""
    return ("candidate",) if plan.get("purpose") == "single_arm" else ARMS


class Invalid(ValueError):
    def __init__(self, code: str, field: str) -> None:
        super().__init__(f"{code}: {field}")
        self.issue = {"code": code, "field": field}


def require(ok: object, field: str, code: str = "invalid_field") -> None:
    if not ok:
        raise Invalid(code, field)


def loads(data: bytes | str, name: str = "json") -> object:
    def unique(pairs: list[tuple]) -> dict:
        result = dict(pairs)
        require(len(result) == len(pairs), name, "duplicate_key")
        return result

    def reject(_: str) -> NoReturn:
        raise Invalid("non_finite", name)

    try:
        return json.loads(
            data, object_pairs_hook=unique, parse_float=Decimal, parse_constant=reject
        )
    except Invalid:
        raise
    except (ValueError, RecursionError) as error:
        raise Invalid("invalid_json", name) from error


def encode(value: object) -> bytes:
    """Canonical JSON including exact decimal numbers, without conversion to binary floats."""

    def emit(item: object) -> str:
        if isinstance(item, dict):
            return (
                "{"
                + ",".join(emit(k) + ":" + emit(item[k]) for k in sorted(item))
                + "}"
            )
        if isinstance(item, (list, tuple)):
            return "[" + ",".join(map(emit, item)) + "]"
        if isinstance(item, Decimal):
            require(item.is_finite(), "number", "non_finite")
            return str(item)
        return json.dumps(item, ensure_ascii=False, allow_nan=False)

    return emit(value).encode("utf-8")


def digest(value: object) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def case_sha256(case: dict) -> str:
    """Identify an expanded catalog case independently of its selection."""
    return digest({key: value for key, value in case.items() if key not in ("repetition_ids", "scope")})


def repetition_order(repetition_id: str) -> tuple[int, int, str, str]:
    """Sort numbered repeats numerically without changing legacy named repeats."""
    if repetition_id.isascii() and repetition_id.isdigit():
        digits = repetition_id.lstrip("0")
        return (0, len(digits), digits, repetition_id)

    return (1, 0, repetition_id, repetition_id)


def fields(obj: dict, path: str, required: str, optional: str = "") -> None:
    require(isinstance(obj, dict), path)
    for key in required.split():
        require(key in obj, f"{path}.{key}", "missing_field")
    require(
        not obj.keys() - set((required + " " + optional).split()),
        path,
        "unexpected_field",
    )


def document(obj: dict, kind: str) -> None:
    require(isinstance(obj, dict), kind)
    require("schema_version" in obj, kind + ".schema_version", "missing_field")
    require(
        type(obj["schema_version"]) is int and obj["schema_version"] == 1,
        kind + ".schema_version",
        "unsupported_version",
    )
    require(obj.get("kind") == kind, kind + ".kind")


def text(value: object, path: str) -> None:
    require(isinstance(value, str) and value.strip(), path)


def strings(obj: dict, path: str, names: str) -> None:
    for key in names.split():
        text(obj.get(key), f"{path}.{key}")


def items(value: list, path: str, *, empty: bool = False) -> list:
    require(isinstance(value, list) and (empty or value), path)
    return value


def positive(value: int, path: str) -> None:
    require(type(value) is int and value > 0, path)


def number(value: object, path: str) -> Decimal:
    require(type(value) in (int, float, Decimal), path)
    result = Decimal(str(value))
    require(result.is_finite() and result >= 0, path)
    return result


def sha(value: str, path: str, size: int = 64) -> None:
    require(
        isinstance(value, str)
        and len(value) == size
        and re.fullmatch("[a-f0-9]+", value),
        path,
    )


def timestamp(value: str, path: str) -> datetime:
    text(value, path)
    try:
        date = datetime.fromisoformat(value)
    except ValueError as error:
        raise Invalid("invalid_timestamp", path) from error
    require(date.tzinfo is not None, path)
    return date


def _index(catalog: dict) -> tuple[dict, dict, dict]:
    document(catalog, "catalog")
    fields(catalog, "catalog", "kind schema_version catalog_version families cases")
    text(catalog["catalog_version"], "catalog.catalog_version")
    families, inputs, cases = {}, {}, {}
    for family in items(catalog["families"], "catalog.families"):
        fields(family, "catalog.families", "family_id split")
        fid = family["family_id"]
        text(fid, "catalog.family_id")
        require(fid not in families, "catalog.family_id", "split_conflict")
        require(family["split"] in SPLITS, "catalog.split")
        families[fid] = family["split"]
    names = "task_id task_version case_id case_version family_id family_version source_id expected does_not_prove"
    for i, case in enumerate(items(catalog["cases"], "catalog.cases")):
        path = f"catalog.cases[{i}]"
        fields(
            case,
            path,
            names + " consent input_sha256 tools limits",
            "initial_sha initial_state_sha256",
        )
        strings(case, path, names)
        require(
            case["consent"] in ("public", "local_only", "denied"), path + ".consent"
        )
        require(
            ("initial_sha" in case) != ("initial_state_sha256" in case),
            path + ".initial_sha",
        )
        for key in ("initial_sha", "initial_state_sha256", "input_sha256"):
            if key in case:
                sha(case[key], path + "." + key, 40 if key == "initial_sha" else 64)
        for tool in items(case["tools"], path + ".tools", empty=True):
            text(tool, path + ".tools")
        require(len(set(case["tools"])) == len(case["tools"]), path + ".tools")
        require(isinstance(case["limits"], dict), path + ".limits")
        for limit in case["limits"].values():
            number(limit, path + ".limits")
        require(case["family_id"] in families, path + ".family_id")
        split = families[case["family_id"]]
        require(
            inputs.setdefault(case["input_sha256"], split) == split,
            path + ".input_sha256",
            "split_conflict",
        )
        identity = case["case_id"], case["case_version"]
        require(identity not in cases, path + ".case_id", "duplicate_id")
        cases[identity] = case
    return families, inputs, cases


def normalize_arm(arm: dict, path: str, edition: str) -> dict:
    """Validate the same allowlist for planned and actually observed settings."""
    fields(
        arm,
        path,
        "edition harness_version revision plugins instructions_sha256 test_version grader_version "
        "roles uses_model config_sha256",
    )
    strings(arm, path, "harness_version test_version grader_version")
    require(
        edition in ("omp", "claude") and arm["edition"] == edition,
        path + ".edition",
        "edition_mismatch",
    )
    sha(arm["revision"], path + ".revision", 40)
    for key in ("instructions_sha256", "config_sha256"):
        sha(arm[key], path + "." + key)
    require(isinstance(arm["plugins"], dict), path + ".plugins")
    for name, plugin in arm["plugins"].items():
        text(name, path + ".plugins")
        fields(plugin, path + ".plugins", "version sha256", "instructions_sha256")
        text(plugin["version"], path + ".plugins.version")
        sha(plugin["sha256"], path + ".plugins.sha256")
        if "instructions_sha256" in plugin:
            sha(plugin["instructions_sha256"], path + ".plugins.instructions_sha256")
    roles = {}
    for role in items(arm["roles"], path + ".roles", empty=True):
        names = "role requested_model reasoning producer operator billing_source"
        fields(role, path + ".roles", names)
        strings(role, path + ".roles", names)
        require(role["role"] not in roles, path + ".roles", "duplicate_id")
        roles[role["role"]] = role
    require(arm["uses_model"] is bool(roles), path + ".uses_model")
    return dict(arm, roles=roles)


def field_changes(prefix: str, before: dict, after: dict) -> list[dict]:
    """Record changed, added and removed fields in canonical order."""
    return [
        {"path": f"{prefix}.{key}", "before": before.get(key), "after": after.get(key)}
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    ]


def _experiment_fields(plan: dict, *, required: bool) -> None:
    if "experiments" not in plan:
        require(not required, "plan.experiments", "missing_experiment")
        return

    entries = plan["experiments"]
    active_arms = arms(plan)
    require(isinstance(entries, dict), "plan.experiments")
    for arm in active_arms:
        require(arm in entries, f"plan.experiments.{arm}", "missing_experiment")
    fields(entries, "plan.experiments", " ".join(active_arms), "judging")
    for arm, entry in entries.items():
        path = f"plan.experiments.{arm}"
        fields(entry, path, "profile uses")
        require(isinstance(entry["profile"], dict), path + ".profile")
        for name in items(entry["uses"], path + ".uses", empty=True):
            text(name, path + ".uses")


def _experiment_changes(plan: dict, name: str | None = None) -> list[dict]:
    before, after = (plan["experiments"][arm]["profile"] for arm in ARMS)
    changes = []
    for group in ("roles", "agents", "routes"):
        left, right = before.get(group), after.get(group)
        path = f"plan.experiments.profile.{group}"
        require(isinstance(left, dict) and isinstance(right, dict), path)
        if group == "routes":
            changes.extend(field_changes(group, left, right))
        else:
            names = sorted(left.keys() | right.keys()) if name is None else (name,)
            for key in names:
                old, new = left.get(key, {}), right.get(key, {})
                require(isinstance(old, dict) and isinstance(new, dict), f"{path}.{key}")
                changes.extend(field_changes(f"{group}.{key}", old, new))
    return changes


def _compare(plan: dict, profile: dict) -> tuple[list, str]:
    variable = plan["variable"]
    kind = variable["kind"]
    edition = "omp" if plan["purpose"] == "omp_quality" else "claude"
    profile_comparison = kind in ("harness", "configuration")
    require(
        kind in ("plugin", "model", "role") or (profile_comparison and edition == "omp"),
        "plan.variable.kind",
    )
    name = variable["name"]
    text(name, "plan.variable.name")
    if profile_comparison:
        require(name == ("omp" if kind == "harness" else "roles"), "plan.variable.name")
    _experiment_fields(plan, required=kind == "role" or profile_comparison)
    left = normalize_arm(profile["baseline"], "profile.baseline", edition)
    right = normalize_arm(plan["candidate"], "plan.candidate", edition)
    require(
        right["revision"] == plan["candidate_sha"], "plan.candidate_sha", "stale_sha"
    )
    if profile_comparison:
        if kind == "harness":
            before, after = left.pop("harness_version"), right.pop("harness_version")
            # The shared experiment fingerprint includes the harness version.
            del left["config_sha256"], right["config_sha256"]
            changes = (
                [{"path": "harness_version", "before": before, "after": after}]
                if before != after else []
            )
        else:
            require(
                left.pop("roles").keys() == right.pop("roles").keys(),
                "plan.candidate.roles",
                "second_variable",
            )
            changes = _experiment_changes(plan)
        require(left == right, "plan.candidate", "second_variable")
        require(changes, "plan.variable", "no_change")
        return changes, digest(left)

    plugin = kind == "plugin"
    group = "plugins" if plugin else "roles"
    require(name in left[group] and name in right[group], "plan.variable.name")
    if kind == "role":
        changes = _experiment_changes(plan, name)
    else:
        changes = field_changes(f"{group}.{name}", left[group][name], right[group][name])
        if kind == "model":
            require(
                left[group][name]["reasoning"] == right[group][name]["reasoning"],
                "plan.candidate.reasoning",
                "second_variable",
            )
            require(
                left[group][name]["requested_model"] != right[group][name]["requested_model"],
                "plan.variable",
                "no_change",
            )
    require(changes, "plan.variable", "no_change")
    if plugin and left["revision"] != right["revision"]:
        changes.append(
            {"path": "revision", "before": left["revision"], "after": right["revision"]}
        )
    for arm in (left, right):
        if plugin:
            arm[group] = {k: v for k, v in arm[group].items() if k != name}
            del arm["revision"]
        elif kind == "model":
            arm[group][name] = {"reasoning": arm[group][name]["reasoning"]}
        else:
            del arm[group][name]
    require(left == right, "plan.candidate", "second_variable")
    return changes, digest(left)


def validate_metric_profile(metrics: dict, path: str) -> None:
    fields(
        metrics,
        path,
        "version work_unit start_event end_event criterion_id p95_min_n aggregation metrics",
    )
    strings(metrics, path, "version work_unit criterion_id")
    require(
        metrics["start_event"] == "started_at" and metrics["end_event"] == "visible_at",
        path + ".events",
    )
    positive(metrics["p95_min_n"], path + ".p95_min_n")
    require(metrics["p95_min_n"] >= 2, path + ".p95_min_n")
    aggregations = ("sum", "ratio", "distribution")
    require(metrics["aggregation"] in aggregations, path + ".aggregation")
    definitions = metrics["metrics"]
    require(isinstance(definitions, dict) and definitions, path + ".metrics")
    for key, spec in definitions.items():
        text(key, path + ".metrics")
        fields(spec, path, "direction unit category", "aggregation basis")
        text(spec["unit"], path + ".unit")
        require(
            spec["direction"] in DIRECTIONS
            and spec["category"] in ("quality", "cost", "time"),
            path,
        )
        aggregation = spec.get("aggregation", metrics["aggregation"])
        require(aggregation in aggregations, path + ".aggregation")
        if key in BLOCKING_METRICS:
            require(
                spec["category"] == "quality"
                and aggregation == "ratio"
                and spec["direction"] == BLOCKING_METRICS[key]
                and spec["unit"] == "fraction",
                f"{path}.{key}",
            )
        elif key in ("cost", "cost_per_unit", "cost_per_success"):
            require(spec["category"] == "cost", path + ".category")
        elif key in (
            "wait_s",
            "attempt_s",
            "queue_s",
            "human_wait_s",
            "human_active_s",
            "wall_s",
            "elapsed_s",
            "wait_p95_s",
        ):
            require(
                spec["category"] == "time" and spec["unit"] == "s", path + ".category"
            )
        if spec["category"] == "cost":
            require(spec.get("basis") in BASES, path + ".basis")


def _rules(plan: dict, profile: dict, metrics: dict) -> None:
    definitions = metrics["metrics"]
    seen = set()
    quality = False
    for rule in items(plan["rules"], "plan.rules"):
        fields(
            rule, "plan.rules", "metric scope direction unit", "max_regression source"
        )
        key = rule["metric"]
        text(key, "plan.rules.metric")
        require(key in definitions and key not in seen, "plan.rules.metric")
        seen.add(key)
        spec = definitions[key]
        require(
            rule["scope"] in SCOPES
            and all(rule[k] == spec[k] for k in ("direction", "unit")),
            "plan.rules",
        )
        if rule["scope"] == "required":
            require(
                rule["direction"] != "neutral"
                and rule.get("max_regression") is not None,
                "plan.rules.threshold",
            )
            quality |= spec["category"] == "quality"
        if rule.get("max_regression") is not None:
            number(rule["max_regression"], "plan.rules.max_regression")
            source = {
                "edition": profile["baseline"]["edition"],
                "quality_baseline_id": profile["quality_baseline_id"],
                "metric_profile_id": plan["metric_profile_id"],
            }
            require(
                rule.get("source") == source, "plan.rules.source", "threshold_mismatch"
            )
    require(quality, "plan.rules.quality")


def validate_execution(execution: dict, target: str, path: str) -> None:
    """Bind the metric-profile target to a concrete agent, not its model role."""
    fields(execution, path, "agent mode")
    require(execution["mode"] in EXECUTION_MODES, path + ".mode")
    family, _, name = target.partition(":")
    plugin = {
        "qa-scenario": "qa",
        "fix-hidden-tests": "code-review",
        "role-decisions": "code-review",
    }.get(family)
    expected = f"{plugin}:{name}" if plugin and name else target
    require(expected in AGENT_ROLES, path + ".agent", "unsupported_target")
    require(execution["agent"] == expected, path + ".agent", "target_mismatch")


def validate_stop(stop: dict, path: str) -> None:
    fields(stop, path, "max_attempts_per_repetition time cost")
    positive(stop["max_attempts_per_repetition"], path + ".max_attempts_per_repetition")
    for key in ("time", "cost"):
        limit = stop[key]
        if limit is not None:
            field = f"{path}.{key}"
            fields(limit, field, "amount unit" if key == "time" else "amount unit basis")
            text(limit["unit"], field + ".unit")
            number(limit["amount"], field + ".amount")
            require(
                limit["unit"] == "s" if key == "time" else limit["basis"] in BASES, field
            )


def freeze(catalog: dict, profile: dict, plan: dict, frozen_at: str) -> dict:
    families, inputs, cases = _index(catalog)
    document(plan, "plan")
    plan = {"purpose": "omp_quality", **plan}
    require(plan["purpose"] in ("omp_quality", "claude_control", "single_arm"), "plan.purpose")
    single = plan["purpose"] == "single_arm"
    baseline_id = "" if single else " quality_baseline_id"
    names = "series_id goal candidate_id metric_profile_id" + baseline_id
    fields(
        plan,
        "plan",
        names + " kind schema_version level git_base_sha candidate_sha candidate split cases stop"
        + ("" if single else " variable rules"),
        "purpose experiments execution" + (" baseline_gates_sha256" if single else " calibration"),
    )
    strings(plan, "plan", names)
    document(profile, "profile")
    fields(
        profile,
        "profile",
        "kind schema_version profile_version approved baseline metric_profiles" + baseline_id,
    )
    strings(profile, "profile", "profile_version" + baseline_id)
    require(plan["level"] in ("L0", "L1", "L2", "L3"), "plan.level")
    require(plan["split"] in SPLITS, "plan.split")
    sha(plan["git_base_sha"], "plan.git_base_sha", 40)
    sha(plan["candidate_sha"], "plan.candidate_sha", 40)
    profiles = profile["metric_profiles"]
    mid = plan["metric_profile_id"]
    require(isinstance(profiles, dict) and mid in profiles, "plan.metric_profile_id")
    metrics = profiles[mid]
    validate_metric_profile(metrics, "profile.metric_profiles")
    if "execution" in plan:
        validate_execution(plan["execution"], mid, "plan.execution")
    if single:
        require(profile["approved"] is False, "profile.approved")
        require(profile["baseline"] is None, "profile.baseline")
        require(plan["split"] in ("calibration", "holdout"), "plan.split", "split_conflict")
        if "baseline_gates_sha256" in plan:
            require(plan["split"] == "holdout", "plan.baseline_gates_sha256", "split_conflict")
            sha(plan["baseline_gates_sha256"], "plan.baseline_gates_sha256")
        candidate = plan["candidate"]
        require(isinstance(candidate, dict), "plan.candidate")
        arm = normalize_arm(candidate, "plan.candidate", candidate.get("edition"))
        require(arm["revision"] == plan["candidate_sha"], "plan.candidate_sha", "stale_sha")
        _experiment_fields(plan, required=arm["edition"] == "omp")
        changes, common = [], digest(arm)
    else:
        require(profile["approved"] is True, "profile.approved", "unapproved")
        require(
            plan["quality_baseline_id"] == profile["quality_baseline_id"],
            "plan.quality_baseline_id",
            "baseline_mismatch",
        )
        fields(plan["variable"], "plan.variable", "kind name")
        changes, common = _compare(plan, profile)
        _rules(plan, profile, metrics)
    validate_stop(plan["stop"], "plan.stop")
    selected = set()
    for group in ("cases",) if single else ("cases", "calibration"):
        expanded = []
        for entry in items(
            plan.get(group, []), "plan." + group, empty=group == "calibration"
        ):
            fields(entry, "plan." + group, "case_id case_version repetition_ids scope")
            strings(entry, "plan." + group, "case_id case_version")
            identity = entry["case_id"], entry["case_version"]
            require(
                identity in cases and identity not in selected,
                "plan." + group + ".case_id",
            )
            selected.add(identity)
            case = cases[identity]
            require(case["consent"] != "denied", "catalog.consent", "consent_denied")
            split = plan["split"] if group == "cases" else "calibration"
            require(
                families[case["family_id"]] == split, "plan." + group, "split_conflict"
            )
            require(
                entry["scope"] in SCOPES
                and (not single or entry["scope"] == "required")
                and (group == "cases" or entry["scope"] == "informational"),
                "plan.scope",
            )
            reps = items(entry["repetition_ids"], "plan.repetition_ids")
            for rep in reps:
                text(rep, "plan.repetition_ids")
            require(len(reps) == len(set(reps)), "plan.repetition_ids", "duplicate_id")
            expanded.append(case | entry)
        plan[group] = expanded
    require(any(c["scope"] == "required" for c in plan["cases"]), "plan.cases.required")
    require(not timestamp(frozen_at, "frozen_at").utcoffset(), "frozen_at")
    frozen = dict(
        plan,
        kind="frozen_plan",
        frozen_at=frozen_at,
        profile=profile,
        metric_profile=metrics,
        catalog_sha256=digest(catalog),
        profile_sha256=digest(profile),
        family_splits=families,
        input_splits=inputs,
        differences=changes,
        common_sha256=common,
        arm_sha256={
            k: digest(profile[k] if k == "baseline" else plan[k]) for k in arms(plan)
        },
    )
    return deepcopy(dict(frozen, plan_sha256=digest(frozen)))


def validate_frozen(frozen: dict) -> None:
    """Revalidate the selected catalog projection without disclosing unused case content."""
    document(frozen, "frozen_plan")
    extra = [
        "profile",
        "metric_profile",
        "catalog_sha256",
        "profile_sha256",
        "family_splits",
        "input_splits",
        "differences",
        "common_sha256",
        "arm_sha256",
        "plan_sha256",
        "frozen_at",
    ]
    for key in extra:
        require(key in frozen, "frozen_plan." + key, "missing_field")
    sha(frozen["catalog_sha256"], "frozen_plan.catalog_sha256")
    plan = {k: v for k, v in frozen.items() if k not in extra}
    plan["kind"] = "plan"
    catalog = {
        "kind": "catalog",
        "schema_version": 1,
        "catalog_version": "projection",
        "families": [],
        "cases": [],
    }
    for key in ("family_splits", "input_splits"):
        require(isinstance(frozen[key], dict), "frozen_plan." + key)
        for name, split in frozen[key].items():
            require(split in SPLITS, "frozen_plan." + key)
            if key == "family_splits":
                catalog["families"].append({"family_id": name, "split": split})
            else:
                sha(name, "frozen_plan.input_splits")
    groups = ("cases",) if plan.get("purpose") == "single_arm" else ("cases", "calibration")
    for group in groups:
        plan[group] = []
        for entry in items(frozen.get(group), group, empty=True):
            require(isinstance(entry, dict), group)
            catalog["cases"].append(
                {k: v for k, v in entry.items() if k not in ("repetition_ids", "scope")}
            )
            plan[group].append(
                {
                    k: entry.get(k)
                    for k in ("case_id", "case_version", "repetition_ids", "scope")
                }
            )
    rebuilt = freeze(catalog, frozen["profile"], plan, frozen["frozen_at"])
    require(
        rebuilt["input_splits"].items() <= frozen["input_splits"].items(),
        "input_splits",
        "split_conflict",
    )
    for key in ("catalog_sha256", "input_splits"):
        rebuilt[key] = frozen[key]
    del rebuilt["plan_sha256"]
    require(
        digest(rebuilt) == frozen["plan_sha256"]
        and rebuilt == {k: v for k, v in frozen.items() if k != "plan_sha256"},
        "frozen_plan.plan_sha256",
        "plan_mismatch",
    )


def validate_bundle(bundle: dict) -> None:
    document(bundle, "bundle")
    fields(bundle, "bundle", "kind schema_version series", "synthetic")
    require(type(bundle.get("synthetic", False)) is bool, "bundle.synthetic")
    seen = set()
    for series in items(bundle["series"], "bundle.series"):
        fields(
            series,
            "bundle.series",
            "series_id sources",
            "frozen_plan git_base_sha candidate_sha started_at ended_at stop_reason",
        )
        key = series["series_id"]
        text(key, "bundle.series_id")
        require(key not in seen, "bundle.series_id", "duplicate_id")
        seen.add(key)
        items(series["sources"], "bundle.sources", empty=True)
        if series.get("stop_reason") is not None:
            text(series["stop_reason"], "bundle.stop_reason")
