import unittest
from copy import deepcopy

from eval_contract import Invalid, digest, normalize_arm
from eval_experiment import (
    audit,
    base_sha256,
    check,
    experiment_sha256,
    replay_audit,
    single_change,
    to_arm,
    validate_endpoint,
)

OPUS = "anthropic/claude-opus-5-6"
SOL = "openai-codex/gpt-6.2-sol"
ASTRA = "openai-codex/gpt-6.3-astra"
NEON = "google-ai-ultra/gemini-4-neon"
KIMI = "kimi-code/k3.1-pro"
QA_PLANNER = "qa:test-planner"
QA_REVIEWER = "qa:test-plan-reviewer"
PROOF = {"date": "2026-12-29", "source": "provider confirmation"}


def role(model: str, producer: str, route_id: str, reasoning: str = "high") -> dict:
    return {"model": model, "producer": producer, "route": route_id, "reasoning": reasoning}


def route(provider: str, host: str, operator: str, **settings: object) -> dict:
    return {
        "provider": provider,
        "hosts": [host],
        "operator": operator,
        "variant": "standard",
        "billing_source": "subscription",
        "retention": "unknown",
        "data_scope": "approved_cases",
        **settings,
    }


def profile() -> dict:
    opus = role(OPUS, "anthropic", "claude")
    return {
        "kind": "experiment",
        "schema_version": 1,
        "experiment_id": "test-series",
        "edition": "omp",
        "harness_version": "19.4.0",
        "session": "default",
        "launch": {"planning": "plan", "continue": "default"},
        "roles": {
            "default": opus.copy(),
            "plan": dict(opus, reasoning="max"),
            "advisor": role(ASTRA, "openai", "codex"),
            "executor": role(SOL, "openai", "codex"),
            "code_review": opus.copy(),
            "challenger": role(SOL, "openai", "codex"),
        },
        "agents": {},
        "frozen_predecessors": {"baseline": "b" * 40},
        "tools": {"read": True},
        "routes": {
            "claude": route("anthropic", "api.anthropic.com", "anthropic"),
            "codex": route("openai-codex", "chatgpt.com", "openai"),
        },
    }


def openrouter() -> dict:
    return route(
        "openrouter", "openrouter.ai", "anthropic", fallback=False,
        retention=dict(PROOF, policy="zero_data_retention"), billing_source="payg",
    )


def google() -> dict:
    return route(
        "google-ai-ultra", "generativelanguage.googleapis.com", "google",
        data_scope="public_only",
    )


def telemetry(settings: dict, *processes: dict) -> dict:
    result: dict[str, list[dict]] = {"processes": [], "requests": [], "responses": []}
    for number, process in enumerate(processes, 1):
        process_id = process["process_id"]
        result["processes"].append(process)
        if process.get("no_model"):
            continue
        agent = process["agent"]
        name = agent if agent is not None else (
            settings["launch"]["continue"] if process["resumed"] else settings["session"]
        )
        configured = settings["agents"].get(name) or settings["roles"][name]
        channel = settings["routes"][configured["route"]]
        request_id = str(number)
        result["requests"].append({"request_id": request_id, "process_id": process_id})
        result["responses"].append({
            "request_id": request_id,
            "model": configured["model"],
            "reasoning": configured["reasoning"],
            "host": channel["hosts"][0],
            "operator": channel["operator"],
            "variant": channel["variant"],
            "billing_source": channel["billing_source"],
            "fallback": False,
            "error": None,
        })
    return result


def proc(
    process_id: str = "root", agent: str | None = None, parent_id: str | None = None,
    *, resumed: bool = False, no_model: bool = False,
) -> dict:
    return {
        "process_id": process_id, "agent": agent, "parent_id": parent_id,
        "resumed": resumed, "no_model": no_model,
    }


def run(settings: dict, uses: list[str], records: dict) -> dict:
    return audit(settings, uses, records, run_id="run-1", attempt_id="attempt-1")


class ExperimentTest(unittest.TestCase):
    def assert_invalid(self, error: Invalid, code: str) -> None:
        self.assertEqual(error.issue["code"], code)

    def test_sol_and_astra_are_not_independent_for_any_pair(self) -> None:
        for left, right in (
            ("plan", "advisor"), ("executor", "code_review"),
            ("code_review", "challenger"), ("default", "challenger"),
            (QA_PLANNER, QA_REVIEWER),
        ):
            with self.subTest(left=left, right=right):
                settings = profile()
                settings["routes"]["google"] = google()
                if left == "executor":
                    settings["roles"]["challenger"] = role(NEON, "google", "google")
                elif left == "code_review":
                    settings["roles"]["executor"] = role(NEON, "google", "google")
                for name, model in ((left, SOL), (right, ASTRA)):
                    config = role(model, "openai", "codex")
                    group = "agents" if name.startswith("qa:") else "roles"
                    settings[group][name] = config
                with self.assertRaises(Invalid) as error:
                    check(settings)
                self.assert_invalid(error.exception, "same_producer")
                self.assertEqual(error.exception.issue["field"], f"experiment.{left}/{right}")

    def test_qa_overrides_are_paired_with_one_another_not_with_the_generic_plan_roles(self) -> None:
        settings = profile()
        settings["routes"]["google"] = google()
        settings["agents"][QA_PLANNER] = role(NEON, "google", "google")
        settings["agents"][QA_REVIEWER] = role(OPUS, "anthropic", "claude")
        self.assertEqual(check(settings), settings)

    def test_same_anthropic_model_through_different_gateways_is_not_independent(self) -> None:
        settings = profile()
        settings["routes"]["router"] = openrouter()
        settings["roles"]["advisor"] = role(
            "openrouter/anthropic/claude-opus-5.6", "anthropic", "router",
        )
        with self.assertRaises(Invalid) as error:
            check(settings)
        self.assert_invalid(error.exception, "same_producer")

    def test_agent_override_is_checked_against_the_role_it_reviews(self) -> None:
        settings = profile()
        settings["agents"]["code-review:challenger"] = role(OPUS, "anthropic", "claude")
        with self.assertRaises(Invalid) as error:
            check(settings)
        self.assert_invalid(error.exception, "same_producer")

    def test_misspelled_review_role_cannot_bypass_producer_check(self) -> None:
        settings = profile()
        roles = settings["roles"]
        del roles["code_review"]
        roles["code-review"] = roles["executor"].copy()
        with self.assertRaises(Invalid) as error:
            check(settings, unattended=True)
        self.assertEqual(error.exception.issue, {
            "code": "unknown_role", "field": "experiment.roles.code-review",
        })

    def test_misspelled_agent_override_is_rejected(self) -> None:
        settings = profile()
        settings["agents"]["code-review:chalenger"] = role(OPUS, "anthropic", "claude")
        with self.assertRaises(Invalid) as error:
            check(settings)
        self.assert_invalid(error.exception, "unknown_agent")
        self.assertEqual(error.exception.issue["field"], "experiment.agents.code-review:chalenger")

    def test_model_producer_and_route_are_checked_independently(self) -> None:
        self.assertEqual(check(profile(), unattended=True)["session"], "default")
        for edit, expected in (
            ({"model": "openai-codex/gpt-does-not-exist"}, "unknown_model"),
            ({"producer": "openrouter"}, "producer_mismatch"),
            ({"route": "claude"}, "provider_mismatch"),
        ):
            with self.subTest(edit=edit):
                settings = profile()
                settings["roles"]["advisor"].update(edit)
                with self.assertRaises(Invalid) as error:
                    check(settings)
                self.assert_invalid(error.exception, expected)

    def test_route_hosts_are_exact_and_cannot_expand_trusted_endpoints(self) -> None:
        for host in ("evil.example", "api.anthropic.com.evil.example", "https://api.anthropic.com"):
            with self.subTest(host=host):
                settings = profile()
                settings["routes"]["claude"]["hosts"].append(host)
                with self.assertRaises(Invalid) as error:
                    check(settings)
                self.assert_invalid(error.exception, "host_not_allowed")

    def test_trusted_endpoint_preflight_refuses_invalid_requests_before_transport(self) -> None:
        sent = []

        def send(provider: str, host: str, model: str) -> None:
            validate_endpoint(provider, host, model)
            sent.append((provider, host, model))

        trusted_host = "api.anthropic.com"
        for host, model, expected in (
            ("evil.example", OPUS, "host_not_allowed"),
            (trusted_host, SOL, "provider_mismatch"),
        ):
            with self.subTest(host=host, model=model):
                with self.assertRaises(Invalid) as error:
                    send("anthropic", host, model)
                self.assert_invalid(error.exception, expected)
                self.assertEqual(sent, [])
        send("anthropic", trusted_host, OPUS)
        self.assertEqual(sent, [("anthropic", trusted_host, OPUS)])

    def test_router_requires_a_pinned_operator_variant_and_retention(self) -> None:
        for key, value, expected in (
            ("operator", None, "missing_field"),
            ("operator", ["anthropic", "another"], "invalid_field"),
            ("variant", "auto", "invalid_field"),
            ("fallback", True, "fallback"),
            ("retention", "unknown", "invalid_field"),
        ):
            with self.subTest(key=key, value=value):
                settings = profile()
                channel = openrouter()
                if value is None:
                    del channel[key]
                else:
                    channel[key] = value
                settings["routes"]["router"] = channel
                with self.assertRaises(Invalid) as error:
                    check(settings)
                self.assert_invalid(error.exception, expected)

    def test_kimi_cannot_opt_out_of_permission_and_public_scope(self) -> None:
        for provider, host, selector in (
            ("kimi-code", "api.kimi.com", KIMI),
            ("kimi-code-global", "api.kimi.ai", "kimi-code-global/k3.2-flash"),
        ):
            with self.subTest(provider=provider):
                settings = profile()
                channel = route(provider, host, "moonshot", data_scope="public_only")
                settings["routes"]["kimi"] = channel
                settings["roles"]["plan"] = role(selector, "moonshot", "kimi")
                check(settings)
                channel["automation_allowed"] = True
                with self.assertRaises(Invalid) as error:
                    check(settings, unattended=True)
                self.assert_invalid(error.exception, "automation_not_permitted")
                del channel["automation_allowed"]
                channel["automation_consent"] = PROOF.copy()
                check(settings, unattended=True)
                channel["data_scope"] = "approved_cases"
                with self.assertRaises(Invalid) as error:
                    check(settings, unattended=True)
                self.assert_invalid(error.exception, "data_scope_not_allowed")

    def test_google_is_public_only(self) -> None:
        settings = profile()
        settings["routes"]["google"] = google()
        settings["roles"]["plan"] = role(NEON, "google", "google", "xhigh")
        check(settings, unattended=True)
        settings["routes"]["google"]["data_scope"] = "approved_cases"
        with self.assertRaises(Invalid) as error:
            check(settings, unattended=True)
        self.assert_invalid(error.exception, "data_scope_not_allowed")

    def test_one_role_can_change_model_reasoning_and_route_without_changing_base(self) -> None:
        start = profile()
        end = deepcopy(start)
        end["routes"]["google"] = google()
        end["roles"]["plan"] = role(NEON, "google", "google", "xhigh")
        result = single_change(start, end)
        self.assertEqual((result["group"], result["name"]), ("roles", "plan"))
        self.assertIn("roles.plan.reasoning", {entry["path"] for entry in result["changes"]})
        self.assertEqual(base_sha256(start), base_sha256(end))
        self.assertNotEqual(experiment_sha256(start), experiment_sha256(end))

        for second in ("role", "shared route", "unused route", "session"):
            with self.subTest(second=second):
                changed = deepcopy(end)
                if second == "role":
                    changed["roles"]["advisor"]["reasoning"] = "low"
                elif second == "shared route":
                    changed["routes"]["codex"]["variant"] = "fast"
                elif second == "unused route":
                    changed["routes"]["router"] = openrouter()
                else:
                    changed["session"] = "plan"
                with self.assertRaises(Invalid) as error:
                    single_change(start, changed)
                self.assert_invalid(error.exception, "second_variable")

    def test_role_change_can_be_compared_across_profile_ids(self) -> None:
        start = profile()
        end = deepcopy(start)
        end["experiment_id"] = "candidate-series"
        end["roles"]["plan"]["reasoning"] = "high"

        self.assertEqual(single_change(start, end), {
            "group": "roles",
            "name": "plan",
            "changes": [{"path": "roles.plan.reasoning", "before": "max", "after": "high"}],
        })
        self.assertEqual(base_sha256(start), base_sha256(end))

    def test_variant_only_change_is_bound_to_the_experiment_not_the_base(self) -> None:
        start = profile()
        start["roles"]["plan"] = role("openrouter/anthropic/claude-opus-5.6", "anthropic", "router")
        start["routes"]["router"] = openrouter()
        end = deepcopy(start)
        end["routes"]["router"]["variant"] = "turbo"
        self.assertEqual(single_change(start, end)["name"], "plan")
        self.assertNotEqual(experiment_sha256(start), experiment_sha256(end))
        self.assertEqual(base_sha256(start), base_sha256(end))

    def test_launch_bindings_must_name_roles_and_preserve_independence(self) -> None:
        for location, key, new_role, expected in (
            (None, "session", "unknown", "invalid_field"),
            ("launch", "planning", "unknown", "invalid_field"),
            ("launch", "planning", "executor", "same_producer"),
            ("launch", "continue", "executor", "same_producer"),
        ):
            with self.subTest(key=key, new_role=new_role):
                settings = profile()
                target = settings if location is None else settings[location]
                target[key] = new_role
                with self.assertRaises(Invalid) as error:
                    check(settings)
                self.assert_invalid(error.exception, expected)

    def test_the_main_session_role_can_be_the_experiment_variable(self) -> None:
        start = profile()
        end = deepcopy(start)
        end["roles"]["default"]["reasoning"] = "low"
        self.assertEqual(single_change(start, end)["name"], "default")
        self.assertEqual(base_sha256(start), base_sha256(end))
        self.assertNotEqual(experiment_sha256(start), experiment_sha256(end))

    def test_reasoning_only_changes_experiment_identity(self) -> None:
        start = profile()
        end = deepcopy(start)
        end["agents"][QA_PLANNER] = role(OPUS, "anthropic", "claude")
        start["agents"][QA_PLANNER] = dict(end["agents"][QA_PLANNER], reasoning="max")
        self.assertNotEqual(experiment_sha256(start), experiment_sha256(end))
        self.assertEqual(base_sha256(start), base_sha256(end))
        self.assertEqual(single_change(start, end)["name"], QA_PLANNER)

    def test_arm_projects_only_used_bindings_and_keeps_base_identity(self) -> None:
        settings = profile()
        settings["agents"][QA_PLANNER] = role(OPUS, "anthropic", "claude", "low")
        arm = to_arm(
            settings, ["advisor", QA_PLANNER], revision="a" * 40, plugins={},
            instructions_sha256="e" * 64, test_version="1", grader_version="1",
        )
        projected = normalize_arm(arm, "arm", "omp")
        self.assertEqual(set(projected["roles"]), {"advisor", QA_PLANNER})
        self.assertEqual(projected["roles"][QA_PLANNER], {
            "role": QA_PLANNER, "requested_model": OPUS, "producer": "anthropic",
            "reasoning": "low", "operator": "anthropic", "billing_source": "subscription",
        })
        self.assertEqual(projected["config_sha256"], base_sha256(settings))
        self.assertEqual(experiment_sha256(settings), digest(settings))


class AuditTest(unittest.TestCase):
    def assert_deviation(self, result: dict, code: str) -> None:
        self.assertEqual(result["quality"], "disqualified")
        self.assertIn(code, {item["code"] for item in result["deviations"]})

    def test_canonical_model_alias_and_explicit_no_model_parent(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(no_model=True), proc("child", "plan", "root"))
        data["responses"][0]["model"] = "claude-opus-5.6"
        self.assertEqual(run(settings, ["plan"], data)["quality"], "accepted")

    def test_helper_models_and_openrouter_aliases_are_recognized(self) -> None:
        settings = profile()
        settings["routes"]["router"] = openrouter()
        for selector, response, producer, route_id in (
            ("openrouter/anthropic/claude-haiku-5.5", "claude-haiku-5-5", "anthropic", "router"),
            ("openrouter/anthropic/claude-sonnet-5.6", "claude-sonnet-5-6", "anthropic", "router"),
            ("openrouter/anthropic/claude-fable-5.2", "claude-fable-5-2", "anthropic", "router"),
            ("openai-codex/gpt-6-luna", "gpt-6-luna", "openai", "codex"),
        ):
            with self.subTest(selector=selector):
                settings["roles"]["smol"] = role(selector, producer, route_id)
                data = telemetry(settings, proc(no_model=True), proc("child", "smol", "root"))
                data["responses"][0]["model"] = response
                self.assertEqual(run(settings, ["smol"], data)["quality"], "accepted")

    def test_explicit_root_can_serve_as_the_only_role_in_a_trial(self) -> None:
        settings = profile()
        for binding, agent, resumed in (
            ("executor", "executor", False),
            ("code_review", "code_review", False),
            ("plan", "plan", True),
            ("executor", "python-developer:developer", True),
            ("executor", "rust-developer:developer", True),
        ):
            with self.subTest(agent=agent, resumed=resumed):
                data = telemetry(settings, proc(agent=binding, resumed=resumed))
                data["processes"][0]["agent"] = agent
                self.assertEqual(run(settings, [binding], data)["quality"], "accepted")

    def test_explicit_root_outside_uses_is_unexpected(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(agent="executor"))
        result = run(settings, ["default"], data)

        self.assertEqual(result["quality"], "disqualified")
        self.assertIn({"code": "unexpected_role", "field": "processes.root.agent"}, result["deviations"])

    def test_router_accepts_its_model_namespace_and_checks_pinned_operator_variant(self) -> None:
        settings = profile()
        settings["routes"]["router"] = openrouter()
        settings["roles"]["default"] = role("openrouter/anthropic/claude-opus-5.6", "anthropic", "router")
        data = telemetry(settings, proc())
        data["responses"][0]["model"] = "anthropic/claude-opus-5.6"
        self.assertEqual(run(settings, ["default"], data)["quality"], "accepted")
        data["responses"][0]["variant"] = "turbo"
        self.assert_deviation(run(settings, ["default"], data), "variant_mismatch")

    def test_model_change_in_subagent_or_resumed_process_is_disqualified(self) -> None:
        settings = profile()
        for changed, uses in (
            (proc("resumed", resumed=True), ["default"]),
            (proc("child", "plan", "root"), ["default", "plan"]),
        ):
            with self.subTest(process_id=changed["process_id"]):
                data = telemetry(settings, proc(), changed)
                data["responses"][1]["model"] = "gpt-6.2-sol"
                self.assert_deviation(run(settings, uses, data), "model_mismatch")

    def test_initial_and_continued_processes_follow_their_launch_roles(self) -> None:
        settings = profile()
        settings["launch"]["continue"] = "code_review"
        data = telemetry(
            settings, proc(agent="plan"), proc("resumed", parent_id="root", resumed=True),
        )
        self.assertEqual(run(settings, ["plan", "code_review"], data)["quality"], "accepted")

    def test_resumes_cannot_inherit_the_main_session_through_an_agent(self) -> None:
        settings = profile()
        data = telemetry(
            settings,
            proc(),
            proc("c", "executor", "root"),
            proc("r", parent_id="c", resumed=True, no_model=True),
            proc("r2", parent_id="r", resumed=True),
        )
        result = run(settings, ["default", "executor"], data)
        self.assertEqual(result["quality"], "disqualified")
        self.assertIn(
            {"code": "unexpected_role", "field": "processes.r2.agent"},
            result["deviations"],
        )

    def test_repeated_main_resumes_keep_the_continue_role(self) -> None:
        settings = profile()
        data = telemetry(
            settings, proc(),
            proc("r", parent_id="root", resumed=True),
            proc("r2", parent_id="r", resumed=True),
        )
        self.assertEqual(run(settings, ["default"], data)["quality"], "accepted")

    def test_cyclic_resume_chain_does_not_bind_to_the_continue_role(self) -> None:
        settings = profile()
        data = telemetry(
            settings, proc(),
            proc("r", parent_id="r2", resumed=True, no_model=True),
            proc("r2", parent_id="r", resumed=True),
        )
        result = run(settings, ["default"], data)
        self.assertIn(
            {"code": "unexpected_role", "field": "processes.r2.agent"},
            result["deviations"],
        )

    def test_actual_producers_are_evaluated_when_a_model_drifted(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(), proc("reviewer", "challenger", "root"))
        data["responses"][1]["model"] = OPUS
        self.assert_deviation(run(settings, ["default", "challenger"], data), "same_producer")

    def test_successful_parent_does_not_cover_missing_child_response_or_request(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(), proc("child", "plan", "root"))
        data["responses"].pop()
        self.assert_deviation(run(settings, ["default", "plan"], data), "missing_response")
        data["requests"].pop()
        self.assert_deviation(run(settings, ["default"], data), "missing_request")

    def test_only_declared_roles_can_respond(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(), proc("child", "plan", "root"))
        self.assert_deviation(run(settings, ["default"], data), "unexpected_role")
        data = telemetry(settings, proc())
        self.assert_deviation(run(settings, ["default", "plan"], data), "missing_response")

    def test_route_and_reasoning_deviations_disqualify_an_otherwise_matching_response(self) -> None:
        settings = profile()
        for field, value, code in (
            ("host", "evil.example", "host_not_allowed"),
            ("operator", "other", "operator_mismatch"),
            ("billing_source", "payg", "billing_source_mismatch"),
            ("reasoning", "low", "reasoning_mismatch"),
            ("fallback", True, "fallback"),
        ):
            with self.subTest(field=field):
                data = telemetry(settings, proc())
                data["responses"][0][field] = value
                self.assert_deviation(run(settings, ["default"], data), code)

    def test_empty_telemetry_never_passes_and_orphan_records_are_rejected(self) -> None:
        settings = profile()
        self.assert_deviation(run(settings, ["default"], telemetry(settings)), "missing_request")
        data = telemetry(settings, proc())
        data["responses"].append(dict(data["responses"][0], request_id="orphan"))
        self.assert_deviation(run(settings, ["default"], data), "uncorrelated")
        data = telemetry(settings, proc())
        data["requests"].append({"request_id": "2", "process_id": "missing"})
        self.assert_deviation(run(settings, ["default"], data), "uncorrelated")

    def test_duplicate_records_or_a_cyclic_process_graph_cannot_hide_work(self) -> None:
        settings = profile()
        data = telemetry(settings, proc(parent_id="child"), proc("child", "plan", "root"))
        self.assert_deviation(run(settings, ["default", "plan"], data), "uncorrelated")
        data = telemetry(settings, proc())
        data["responses"].append(data["responses"][0].copy())
        self.assert_deviation(run(settings, ["default"], data), "uncorrelated")

    def test_error_accounts_for_a_request_but_not_for_a_roles_success(self) -> None:
        settings = profile()
        data = telemetry(settings, proc())
        success = data["responses"][0].copy()
        data["responses"][0] = {"request_id": "1", "error": "429"}
        self.assert_deviation(run(settings, ["default"], data), "missing_response")
        data["requests"].append({"request_id": "retry", "process_id": "root"})
        data["responses"].append(dict(success, request_id="retry"))
        self.assertEqual(run(settings, ["default"], data)["quality"], "accepted")

    def test_replay_recomputes_forged_quality_and_rejects_another_run_or_attempt(self) -> None:
        settings = profile()
        uses = ["default"]
        data = telemetry(settings, proc())
        data["responses"][0]["fallback"] = True
        recorded = run(settings, uses, data)
        self.assertEqual(recorded["kind"], "experiment_audit")
        self.assertEqual(recorded["processes"], data["processes"])
        self.assertEqual(recorded["requests"], data["requests"])
        self.assertEqual(recorded["responses"], data["responses"])
        self.assertEqual(recorded["experiment_sha256"], experiment_sha256(settings))
        recorded.update(quality="accepted", deviations=[])
        replayed = replay_audit(settings, uses, recorded, run_id="run-1", attempt_id="attempt-1")
        self.assert_deviation(replayed, "fallback")
        for change in ({"run_id": "run-2"}, {"attempt_id": "attempt-2"}):
            with self.subTest(change=change), self.assertRaises(Invalid) as error:
                replay_audit(settings, uses, dict(recorded, **change),
                             run_id="run-1", attempt_id="attempt-1")
            self.assertEqual(error.exception.issue["code"], "identity_conflict")
