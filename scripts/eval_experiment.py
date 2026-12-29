"""Offline experiment policy and replayable model-response audits."""

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date

from eval_contract import (
    AGENT_ROLES,
    EXECUTION_MODES,
    QA_PLANNER,
    QA_REVIEWER,
    Invalid,
    arms,
    digest,
    document,
    field_changes,
    fields,
    items,
    normalize_arm,
    require,
    strings,
    text,
    timestamp,
)

# Inference endpoints only: never send inference credentials to OAuth, discovery,
# or user-configured URLs. These names come from the OMP provider catalog.
_PROVIDERS = {
    "anthropic": (frozenset({"api.anthropic.com"}), frozenset({"anthropic"})),
    "openai-codex": (frozenset({"chatgpt.com"}), frozenset({"openai"})),
    "openrouter": (frozenset({"openrouter.ai"}), frozenset({"anthropic", "openai", "google"})),
    "google-ai-ultra": (frozenset({"generativelanguage.googleapis.com"}), frozenset({"google"})),
    "kimi-code": (frozenset({"api.kimi.com"}), frozenset({"moonshot"})),
    "kimi-code-global": (frozenset({"api.kimi.ai"}), frozenset({"moonshot"})),
}
_KIMI = frozenset({"kimi-code", "kimi-code-global"})
_PUBLIC_ONLY = _KIMI | {"google-ai-ultra"}
_MODELS = {
    "claude-fable-5-2": "anthropic",
    "claude-haiku-5-5": "anthropic",
    "claude-opus-5-5": "anthropic",
    "claude-opus-5-6": "anthropic",
    "claude-sonnet-5-6": "anthropic",
    "gpt-6.2-sol": "openai",
    "gpt-6.2-astra": "openai",
    "gpt-6.3-astra": "openai",
    "gpt-6-luna": "openai",
    "gemini-4-neon": "google",
    "gemini-4-carbon": "google",
    "gemini-helium": "google",
    "k3.1-pro": "moonshot",
    "k3.2-flash": "moonshot",
}
_ALIASES = {
    "claude-fable-5.2": "claude-fable-5-2",
    "claude-haiku-5.5": "claude-haiku-5-5",
    "claude-opus-5.5": "claude-opus-5-5",
    "claude-opus-5.6": "claude-opus-5-6",
    "claude-sonnet-5.6": "claude-sonnet-5-6",
}
_KNOWN_ROLES = {
    "default", "smol", "slow", "commit", "judge", *AGENT_ROLES, *AGENT_ROLES.values(),
}
_BASE_FIELDS = ("edition", "harness_version", "session", "launch", "tools", "frozen_predecessors")
_RAW_FIELDS = ("processes", "requests", "responses")
_RESPONSE_SETTINGS = ("model", "reasoning", "host", "operator", "variant", "billing_source", "fallback")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _model(selector: str, path: str) -> tuple[str, str, str | None]:
    parts = selector.split("/")
    name = _ALIASES.get(parts[-1], parts[-1])
    producer = _MODELS.get(name)
    if producer is None:
        raise Invalid("unknown_model", path)
    if len(parts) == 1:
        return name, producer, None
    prefix = parts[0]
    if len(parts) == 2 and (prefix in _PROVIDERS or prefix == producer):
        return name, producer, prefix
    if len(parts) == 3 and prefix == "openrouter" and parts[1] == producer:
        return name, producer, prefix
    raise Invalid("unknown_model", path)


def _provider(provider: str, path: str) -> tuple[frozenset[str], frozenset[str]]:
    text(provider, path)
    if provider not in _PROVIDERS:
        raise Invalid("provider_mismatch", path)
    return _PROVIDERS[provider]


def _allows_model(provider: str, producer: str, prefix: str | None) -> bool:
    return producer in _PROVIDERS[provider][1] and (
        prefix is None or prefix == provider or (provider == "openrouter" and prefix == producer)
    )


def validate_endpoint(provider: str, host: str, model: str) -> None:
    """Reject requests outside the trusted inference table, before any outbound I/O."""
    hosts, _ = _provider(provider, "provider")
    require(isinstance(host, str) and host in hosts, "host", "host_not_allowed")
    text(model, "model")
    _, producer, prefix = _model(model, "model")
    require(_allows_model(provider, producer, prefix), "model", "provider_mismatch")


def _evidence(value: dict, path: str, *, policy: bool = False) -> date:
    names = "date source policy" if policy else "date source"
    fields(value, path, names)
    strings(value, path, names)
    if policy:
        require(value["policy"].strip().casefold() not in ("unknown", "unconfirmed"), path + ".policy")
    try:
        parsed = date.fromisoformat(value["date"])
    except ValueError as error:
        raise Invalid("invalid_field", path + ".date") from error
    require(parsed.isoformat() == value["date"], path + ".date")
    return parsed


def _route(route: dict, path: str, unattended: bool, as_of: date | None) -> None:
    provider = route.get("provider") if isinstance(route, dict) else None
    # The provider policy applies regardless of any profile-supplied flags.
    if unattended and isinstance(provider, str) and provider in _KIMI:
        require(route.get("automation_consent"), path + ".automation_consent", "automation_not_permitted")
    required = "provider hosts operator variant billing_source retention data_scope"
    router = provider == "openrouter"
    fields(route, path, required + (" fallback" if router else ""),
           "automation_consent" if router else "automation_consent fallback")
    hosts, _ = _provider(route["provider"], path + ".provider")
    declared = items(route["hosts"], path + ".hosts")
    for host in declared:
        require(isinstance(host, str) and host in hosts, path + ".hosts", "host_not_allowed")
    require(len(declared) == len(set(declared)), path + ".hosts", "duplicate_id")

    strings(route, path, "operator variant billing_source")
    require(route.get("fallback", False) is False, path + ".fallback", "fallback")
    scope = route["data_scope"]
    require(scope in ("public_only", "approved_cases"), path + ".data_scope")
    require(route["provider"] not in _PUBLIC_ONLY or scope == "public_only",
            path + ".data_scope", "data_scope_not_allowed")
    if router:
        for key in ("operator", "variant"):
            value = route[key]
            require(_TOKEN.fullmatch(value) and value.casefold() not in ("any", "auto"),
                    f"{path}.{key}")
    retention = route["retention"]
    if router or isinstance(retention, dict):
        _evidence(retention, path + ".retention", policy=True)
    else:
        text(retention, path + ".retention")
    if "automation_consent" in route:
        consent_path = path + ".automation_consent"
        consent_date = _evidence(route["automation_consent"], consent_path)
        require(as_of is None or consent_date <= as_of,
                consent_path + ".date", "automation_not_permitted")


def _agent_binding(profile: dict, agent: str) -> str:
    if agent in profile["agents"] or agent in profile["roles"]:
        return agent
    return AGENT_ROLES.get(agent, agent)


def _pairs(profile: dict) -> list[tuple[str, str]]:
    groups = {role: [role] for role in profile["roles"]}
    for agent, role in AGENT_ROLES.items():
        # The QA planner and its reviewer have their own pair of effective bindings.
        if agent not in (QA_PLANNER, QA_REVIEWER) and (
            agent in profile["agents"] or agent in profile["roles"]
        ):
            groups.setdefault(role, []).append(agent)
    launch = profile["launch"]
    pairs: set[tuple[str, str]] = set()
    for left, right in (
        ("plan", "advisor"), (launch["planning"], "advisor"),
        ("executor", "code_review"), ("code_review", "challenger"),
    ):
        pairs.update((a, b) for a in groups.get(left, ()) for b in groups.get(right, ()))
    for main in (profile["session"], launch["continue"]):
        pairs.update((main, b) for b in groups.get("challenger", ()))
    pairs.add((_agent_binding(profile, QA_PLANNER), _agent_binding(profile, QA_REVIEWER)))
    return sorted(pairs)


def check(profile: dict, *, unattended: bool = False, as_of: date | None = None) -> dict:
    """Validate the experiment, including restrictions that apply to every configured route."""
    document(profile, "experiment")
    fields(profile, "experiment", "kind schema_version experiment_id edition harness_version "
           "session launch roles agents frozen_predecessors tools routes")
    strings(profile, "experiment", "experiment_id harness_version session")
    require(profile["edition"] in ("omp", "claude"), "experiment.edition")
    for key in ("frozen_predecessors", "tools", "roles", "agents", "routes"):
        require(isinstance(profile[key], dict), f"experiment.{key}")
    fields(profile["launch"], "experiment.launch", "planning continue")
    strings(profile["launch"], "experiment.launch", "planning continue")
    for label, role in (("session", profile["session"]),
                        ("launch.planning", profile["launch"]["planning"]),
                        ("launch.continue", profile["launch"]["continue"])):
        require(role in profile["roles"], f"experiment.{label}")

    routes = profile["routes"]
    for name, route in routes.items():
        text(name, "experiment.routes")
        _route(route, f"experiment.routes.{name}", unattended, as_of)

    producers = {}
    for group in ("roles", "agents"):
        for name, setting in profile[group].items():
            path = f"experiment.{group}.{name}"
            text(name, f"experiment.{group}")
            if group == "agents":
                require(name in AGENT_ROLES, path, "unknown_agent")
                require(name not in profile["roles"], "experiment.agents", "duplicate_id")
            else:
                require(name in _KNOWN_ROLES, path, "unknown_role")
            fields(setting, path, "model reasoning producer route")
            strings(setting, path, "model reasoning producer route")
            route = routes.get(setting["route"])
            require(route is not None, path + ".route")
            _, producer, prefix = _model(setting["model"], path + ".model")
            require(setting["producer"] == producer, path + ".producer", "producer_mismatch")
            require(_allows_model(route["provider"], producer, prefix), path + ".model", "provider_mismatch")
            producers[name] = producer

    for left, right in _pairs(profile):
        if left in producers and producers[left] == producers.get(right):
            raise Invalid("same_producer", f"experiment.{left}/{right}")
    return profile


def experiment_sha256(profile: dict) -> str:
    """Fingerprint every experiment setting, including routes not used by a short trial."""
    return digest(profile)


def base_sha256(profile: dict) -> str:
    """Fingerprint the shared environment, leaving model and route settings out."""
    return digest({key: profile[key] for key in _BASE_FIELDS})


def single_change(base: dict, candidate: dict) -> dict:
    """Identify the one role or override whose settings or effective route changed."""
    check(base)
    check(candidate)
    return _single_change(base, candidate)


def _single_change(base: dict, candidate: dict) -> dict:
    require(
        all(base[key] == candidate[key] for key in _BASE_FIELDS),
        "experiment", "second_variable",
    )
    old_routes, new_routes = base["routes"], candidate["routes"]
    target = None
    for group in ("roles", "agents"):
        before, after = base[group], candidate[group]
        require(before.keys() == after.keys(), f"experiment.{group}", "second_variable")
        for name, left in before.items():
            right = after[name]
            if left != right or old_routes[left["route"]] != new_routes[right["route"]]:
                require(target is None, f"experiment.{group}.{name}", "second_variable")
                target = group, name, left, right

    changed_routes = sorted(
        name for name in old_routes.keys() | new_routes.keys()
        if old_routes.get(name) != new_routes.get(name)
    )
    require(target is not None or not changed_routes, "experiment.routes", "second_variable")
    if target is None:
        raise Invalid("no_change", "experiment")
    group, name, before, after = target
    require(all(route in (before["route"], after["route"]) for route in changed_routes),
            "experiment.routes", "second_variable")
    changes = field_changes(f"{group}.{name}", before, after)
    changes.extend(
        {"path": f"routes.{route}", "before": old_routes.get(route), "after": new_routes.get(route)}
        for route in changed_routes
    )
    return {"group": group, "name": name, "changes": changes}


def resolve_uses(profile: dict, uses: list[str]) -> dict[str, dict]:
    """Project a checked profile onto the unique role/override names a trial expects."""
    bindings = {}
    for name in items(uses, "uses", empty=True):
        text(name, "uses")
        setting = profile["roles"].get(name) or profile["agents"].get(name)
        require(setting is not None, f"uses.{name}", "unexpected_role")
        require(name not in bindings, f"uses.{name}", "duplicate_id")
        bindings[name] = setting
    return bindings


def _project_roles(profile: dict, bindings: dict[str, dict]) -> dict[str, dict]:
    roles = {}
    for name, setting in bindings.items():
        route = profile["routes"][setting["route"]]
        roles[name] = {
            "role": name,
            "requested_model": setting["model"],
            "reasoning": setting["reasoning"],
            "producer": setting["producer"],
            "operator": route["operator"],
            "billing_source": route["billing_source"],
        }
    return roles


def to_arm(
    profile: dict, uses: list[str], *, revision: str, plugins: dict,
    instructions_sha256: str, test_version: str, grader_version: str,
) -> dict:
    """Build the legacy arm shape while keeping the full experiment identity separate."""
    check(profile)
    roles = _project_roles(profile, resolve_uses(profile, uses))
    arm = {
        "edition": profile["edition"],
        "harness_version": profile["harness_version"],
        "revision": revision,
        "plugins": plugins,
        "instructions_sha256": instructions_sha256,
        "test_version": test_version,
        "grader_version": grader_version,
        "roles": list(roles.values()),
        "uses_model": bool(roles),
        "config_sha256": base_sha256(profile),
    }
    normalize_arm(arm, "arm", profile["edition"])
    return arm


def _require_unrestricted_roles(roles: list[dict]) -> None:
    # Legacy selectors can be unqualified and need not be in the model catalog.
    for role in roles:
        model = role["requested_model"]
        require(
            model.partition("/")[0] not in _PUBLIC_ONLY
            and _MODELS.get(model.rpartition("/")[2]) != "moonshot",
            "plan.experiments",
            "missing_experiment",
        )


def validate_plan(
    frozen: dict, *, as_of: date | None = None, judging_roles: list[dict] | None = None,
) -> None:
    """Validate experiment policies, dating consent against the freeze unless overridden.

    At pricing, also bind any model-backed judging configuration to its own policy.
    """
    experiments = frozen.get("experiments")
    single = frozen["purpose"] == "single_arm"
    execution = frozen.get("execution")
    if execution is not None:
        require(experiments is not None, "plan.experiments", "missing_experiment")
    if judging_roles is not None and (single or experiments is not None):
        require(
            experiments is not None and "judging" in experiments,
            "plan.experiments.judging",
            "missing_experiment",
        )
    if experiments is None:
        for arm in arms(frozen):
            config = frozen["profile"]["baseline"] if arm == "baseline" else frozen[arm]
            _require_unrestricted_roles(config["roles"])
        if judging_roles is not None:
            _require_unrestricted_roles(judging_roles)
        return

    private_case = next(
        (
            f"plan.{group}.{case['case_id']}.consent"
            for group in ("cases", "calibration")
            for case in frozen.get(group, ())
            if case["consent"] != "public"
        ),
        None,
    )
    if as_of is None:
        as_of = timestamp(frozen["frozen_at"], "frozen_at").date()
    for name, entry in experiments.items():
        path = f"plan.experiments.{name}"
        profile = check(entry["profile"], unattended=True, as_of=as_of)
        bindings = resolve_uses(profile, entry["uses"])
        if private_case is not None:
            # Uses declares expected calls but does not disable other bindings.
            require(
                all(
                    profile["routes"][setting["route"]]["data_scope"] != "public_only"
                    for group in ("roles", "agents")
                    for setting in profile[group].values()
                ),
                private_case,
                "private_input",
            )
        projected = _project_roles(profile, bindings)
        if name == "judging":
            require(projected, path + ".uses")
            if judging_roles is not None:
                require(
                    projected == {role["role"]: role for role in judging_roles},
                    "budget.judging.roles",
                    "experiment_mismatch",
                )
        else:
            arm = frozen["profile"]["baseline"] if name == "baseline" else frozen[name]
            if execution is not None:
                require(
                    _agent_binding(profile, execution["agent"]) in bindings,
                    path + ".uses",
                    "target_mismatch",
                )
            require(
                arm["edition"] == profile["edition"]
                and arm["harness_version"] == profile["harness_version"]
                and arm["config_sha256"] == base_sha256(profile)
                and projected == {role["role"]: role for role in arm["roles"]},
                path,
                "experiment_mismatch",
            )

    if not single:
        before, after = (experiments[arm] for arm in arms(frozen))
        variable = frozen["variable"]
        kind = variable["kind"]
        require(before["uses"] == after["uses"], "plan.experiments.uses", "second_variable")
        left, right = before["profile"], after["profile"]
        if kind == "plugin":
            require(left == right, "plan.experiments", "second_variable")
        elif kind == "harness":
            require(
                all(
                    left[key] == right[key]
                    for key in left
                    if key not in ("harness_version", "experiment_id")
                ),
                "plan.experiments",
                "second_variable",
            )
        elif kind == "configuration":
            require(
                all(left[key] == right[key] for key in _BASE_FIELDS),
                "plan.experiments",
                "second_variable",
            )
            for group in ("roles", "agents"):
                require(
                    left[group].keys() == right[group].keys(),
                    f"plan.experiments.{group}",
                    "second_variable",
                )
        else:
            change = _single_change(left, right)
            name = variable["name"]
            require(change["name"] == name, "plan.variable.name", "second_variable")
            if kind == "model":
                group = change["group"]
                old_route = left["routes"][left[group][name]["route"]]
                new_route = right["routes"][right[group][name]["route"]]
                require(
                    all(
                        old_route.get(key) == new_route.get(key)
                        for key in old_route.keys() | new_route.keys()
                        if key not in ("operator", "billing_source")
                    ),
                    "experiment.routes",
                    "second_variable",
                )


def _process(row: dict, path: str) -> None:
    fields(row, path, "process_id parent_id agent resumed", "no_model")
    text(row["process_id"], path + ".process_id")
    for key in ("parent_id", "agent"):
        if row[key] is not None:
            text(row[key], f"{path}.{key}")
    require(type(row["resumed"]) is bool, path + ".resumed")
    require(type(row.get("no_model", False)) is bool, path + ".no_model")


def _request(row: dict, path: str) -> None:
    fields(row, path, "request_id process_id")
    strings(row, path, "request_id process_id")


def _response(row: dict, path: str) -> None:
    settings = " ".join(_RESPONSE_SETTINGS)
    fields(row, path, "request_id", settings + " error")
    text(row["request_id"], path + ".request_id")
    error = row.get("error")
    if error is not None:
        text(error, path + ".error")
    for key in _RESPONSE_SETTINGS:
        value = row.get(key)
        if error is not None and value is None:
            continue
        if key == "fallback":
            require(type(value) is bool, path + ".fallback")
        else:
            text(value, f"{path}.{key}")


def _records(
    rows: list, group: str, id_field: str, validate: Callable[[dict, str], None],
    deviations: list[dict],
) -> dict[str, dict]:
    index = {}
    for position, row in enumerate(items(rows, group, empty=True)):
        path = f"{group}.{position}"
        validate(row, path)
        identity = row[id_field]
        if identity in index:
            deviations.append({"code": "uncorrelated", "field": f"{path}.{id_field}"})
        else:
            index[identity] = row
    return index


def _check_parent_links(processes: dict[str, dict], deviations: list[dict]) -> None:
    visited = set()
    for pid in processes:
        current, chain = pid, set()
        while current is not None and current not in visited:
            if current in chain or current not in processes:
                deviations.append({"code": "uncorrelated", "field": f"processes.{pid}.parent_id"})
                break
            chain.add(current)
            current = processes[current]["parent_id"]
        visited.update(chain)


def _process_binding(profile: dict, process: dict, processes: dict[str, dict]) -> str | None:
    agent = process["agent"]
    if agent is not None:
        return _agent_binding(profile, agent)

    session = profile["session"]
    launch = profile["launch"]
    if process["parent_id"] is None:
        return launch["continue"] if process["resumed"] else session

    current = process
    seen = set()
    while current["parent_id"] is not None:
        pid = current["process_id"]
        if pid in seen or not current["resumed"] or current["agent"] is not None:
            return None
        seen.add(pid)
        parent = processes.get(current["parent_id"])
        if parent is None:
            return None
        current = parent

    if current["agent"] in (None, session, *launch.values()):
        return launch["continue"]
    return None


def _audit_response(
    expected_model: str, reasoning: str, route: dict, response: dict, deviations: list[dict],
) -> str | None:
    request_id = response["request_id"]
    path = f"responses.{request_id}"
    model = response.get("model")
    producer = None
    if model is not None:
        try:
            actual, producer, prefix = _model(model, path + ".model")
        except Invalid as error:
            deviations.append(error.issue)
        else:
            if actual != expected_model:
                deviations.append({"code": "model_mismatch", "field": path + ".model"})
            if not _allows_model(route["provider"], producer, prefix):
                deviations.append({"code": "provider_mismatch", "field": path + ".model"})

    host = response.get("host")
    if host is not None and host not in route["hosts"]:
        deviations.append({"code": "host_not_allowed", "field": path + ".host"})
    if response.get("fallback") is True:
        deviations.append({"code": "fallback", "field": path + ".fallback"})
    for key, expected_value in (
        ("reasoning", reasoning), ("operator", route["operator"]),
        ("variant", route["variant"]), ("billing_source", route["billing_source"]),
    ):
        actual_value = response.get(key)
        if actual_value is not None and actual_value != expected_value:
            deviations.append({"code": f"{key}_mismatch", "field": f"{path}.{key}"})
    return producer


def _deviations(profile: dict, bindings: dict[str, dict], telemetry: dict) -> list[dict]:
    fields(telemetry, "telemetry", " ".join(_RAW_FIELDS), "execution_mode")
    if "execution_mode" in telemetry:
        require(telemetry["execution_mode"] in EXECUTION_MODES, "telemetry.execution_mode")
    deviations: list[dict] = []
    processes = _records(telemetry["processes"], "processes", "process_id", _process, deviations)
    requests = _records(telemetry["requests"], "requests", "request_id", _request, deviations)
    responses = _records(telemetry["responses"], "responses", "request_id", _response, deviations)
    _check_parent_links(processes, deviations)
    if not processes:
        deviations.append({"code": "missing_request", "field": "processes"})
    for rid in responses:
        if rid not in requests:
            deviations.append({"code": "uncorrelated", "field": f"responses.{rid}"})

    expected = {
        name: (_model(setting["model"], "model")[0], setting["reasoning"], profile["routes"][setting["route"]])
        for name, setting in bindings.items()
    }
    process_bindings = {
        pid: _process_binding(profile, process, processes) for pid, process in processes.items()
    }
    active = set()
    responded = set()
    producers: dict[str, set[str]] = defaultdict(set)
    for rid, request in requests.items():
        pid = request["process_id"]
        process = processes.get(pid)
        if process is None or process.get("no_model"):
            deviations.append({"code": "uncorrelated", "field": f"requests.{rid}.process_id"})
        active.add(pid)
        response = responses.get(rid)
        if response is None:
            deviations.append({"code": "missing_response", "field": f"requests.{rid}"})
        if process is None:
            continue
        binding = process_bindings[pid]
        if binding is None or binding not in expected:
            deviations.append({"code": "unexpected_role", "field": f"processes.{pid}.agent"})
        elif response is not None:
            producer = _audit_response(*expected[binding], response, deviations)
            if response.get("error") is None:
                responded.add(binding)
                if producer is not None:
                    producers[binding].add(producer)

    for pid, process in processes.items():
        if pid not in active and not process.get("no_model"):
            deviations.append({"code": "missing_request", "field": f"processes.{pid}"})
    for name in bindings:
        if name not in responded:
            deviations.append({"code": "missing_response", "field": f"uses.{name}"})
    for left, right in _pairs(profile):
        if left in producers and right in producers and producers[left] & producers[right]:
            deviations.append({"code": "same_producer", "field": f"experiment.{left}/{right}"})
    return deviations


_PRICE_NEUTRAL = frozenset({"same_producer"})
_INCOMPLETE_PRICE_NEUTRAL = _PRICE_NEUTRAL | {"missing_request", "missing_response"}


def leaves_price_unknown(deviations: list[dict], *, completed: bool) -> bool:
    """Treat new deviations as price-relevant unless explicitly exempted."""
    # An interrupted run may never make a planned request or receive its response.
    neutral = _PRICE_NEUTRAL if completed else _INCOMPLETE_PRICE_NEUTRAL
    return any(issue["code"] not in neutral for issue in deviations)


def audit(profile: dict, uses: list[str], telemetry: dict, *, run_id: str, attempt_id: str) -> dict:
    """Bind raw telemetry and a computed verdict to a granted run and attempt.

    A root with no agent uses the configured session role, or the continue
    role when resumed. An explicit agent or role name resolves to its binding
    in any process, and responses are allowed only for bindings in uses.
    """
    text(run_id, "experiment_audit.run_id")
    text(attempt_id, "experiment_audit.attempt_id")
    check(profile)
    deviations = _deviations(profile, resolve_uses(profile, uses), telemetry)
    return {
        "kind": "experiment_audit",
        "schema_version": 1,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "experiment_sha256": experiment_sha256(profile),
        "uses": uses,
        **telemetry,
        "deviations": deviations,
        "quality": "disqualified" if deviations else "accepted",
    }


def audited_execution(
    profile: dict, checked: dict, expected: dict, *, completed: bool,
) -> dict:
    """Check runner evidence before resolving sibling agents to the same role."""
    mode = checked.get("execution_mode")
    require(mode == expected["mode"], "experiment_audit.execution_mode", "execution_mismatch")
    agent = expected["agent"]
    binding = _agent_binding(profile, agent)
    processes = set()
    for process in checked["processes"]:
        name = process["agent"]
        if name is not None and _agent_binding(profile, name) == binding:
            require(name == agent, "experiment_audit.processes.agent", "execution_mismatch")
            processes.add(process["process_id"])

    if completed:
        requests = {
            request["request_id"] for request in checked["requests"]
            if request["process_id"] in processes
        }
        require(
            any(
                response["request_id"] in requests and response.get("error") is None
                for response in checked["responses"]
            ),
            "experiment_audit.processes.agent",
            "execution_mismatch",
        )

    return {"agent": agent if processes else None, "mode": mode}


def replay_audit(
    profile: dict, uses: list[str], recorded: dict, *, run_id: str, attempt_id: str,
) -> dict:
    """Recompute the evidence against the expected identity, never the claimed verdict."""
    document(recorded, "experiment_audit")
    fields(recorded, "experiment_audit", "kind schema_version run_id attempt_id "
           "experiment_sha256 uses quality deviations " + " ".join(_RAW_FIELDS), "execution_mode")
    for key, expected in (("run_id", run_id), ("attempt_id", attempt_id), ("uses", uses)):
        require(recorded[key] == expected, f"experiment_audit.{key}", "identity_conflict")
    telemetry = {key: recorded[key] for key in _RAW_FIELDS}
    if "execution_mode" in recorded:
        telemetry["execution_mode"] = recorded["execution_mode"]
    result = audit(profile, uses, telemetry, run_id=run_id, attempt_id=attempt_id)
    require(recorded["experiment_sha256"] == result["experiment_sha256"],
            "experiment_audit.experiment_sha256", "identity_conflict")
    return result
