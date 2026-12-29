"""Reserve evaluation budgets across processes before allowing paid work."""

import hashlib
import os
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Decimal
from functools import cached_property
from pathlib import Path
from typing import cast
from uuid import uuid4

from eval_budget import DIMENSIONS, add, build_quote, coverage, zero
from eval_contract import (
    Invalid,
    arms,
    digest,
    document,
    encode,
    fields,
    items,
    loads,
    number,
    require,
    sha,
    strings,
    text,
    timestamp,
)
from eval_experiment import leaves_price_unknown, replay_audit

_MONEY = ("api_usd", "plan_usd")
_USAGE = tuple(key for key in DIMENSIONS if key != "attempts")
_MAX_USAGE = 10**15
_PENDING = ("running", "ambiguous")
_ROUTE = "role model reasoning operator billing_source"
_STOP_PRIORITY = {
    "experiment_deviation": 0,
    "billing_switched": 1,
    "model_substituted": 2,
    "over_limit": 3,
    "payment_required": 4,
    "rate_limited": 5,
    "run_error": 6,
}
_SCHEMA = (
    """CREATE TABLE periods (
        period_id TEXT PRIMARY KEY, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
        limits BLOB NOT NULL, approval_ref TEXT NOT NULL
    )""",
    """CREATE TABLE series (
        series_id TEXT PRIMARY KEY, quote BLOB NOT NULL, policy BLOB NOT NULL,
        approved_api_usd BLOB NOT NULL, approved_plan_usd BLOB NOT NULL,
        approval_ref TEXT NOT NULL, state TEXT NOT NULL, stop_scope TEXT, stop_reason TEXT
    )""",
    """CREATE TABLE runs (
        run_id TEXT PRIMARY KEY, series_id TEXT NOT NULL REFERENCES series,
        trial_id TEXT NOT NULL, stage TEXT NOT NULL, arm TEXT NOT NULL,
        case_id TEXT NOT NULL, case_version TEXT NOT NULL, attempt INTEGER NOT NULL,
        retry_of TEXT REFERENCES runs, state TEXT NOT NULL, status TEXT, requester TEXT NOT NULL,
        started_at TEXT NOT NULL, deadline TEXT NOT NULL, ended_at TEXT,
        reserved BLOB NOT NULL, charged BLOB NOT NULL, unbounded INTEGER NOT NULL DEFAULT 0,
        inputs BLOB NOT NULL, settlement BLOB, result BLOB, execution_sha256 TEXT UNIQUE,
        UNIQUE (series_id, trial_id, attempt)
    )""",
    """CREATE UNIQUE INDEX one_unsettled_trial ON runs(trial_id)
        WHERE state IN ('running', 'ambiguous')""",
    """CREATE UNIQUE INDEX one_completed_trial ON runs(series_id, trial_id)
        WHERE state = 'completed'""",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
        series_id TEXT, run_id TEXT, detail BLOB NOT NULL
    )""",
)


def _time(date: datetime, *, storage: bool = True) -> str:
    return (
        date.astimezone(timezone.utc)
        .isoformat(timespec="microseconds" if storage else "auto")
        .replace("+00:00", "Z")
    )


def _at(value: str, field: str = "at") -> str:
    # Fixed-width UTC lets the SQL predicates compare even fractional timestamps.
    return _time(timestamp(value, field))


def _display(value: str | None) -> str | None:
    return _time(timestamp(value, "time"), storage=False) if value is not None else None


def _deadline(at: str, seconds: int | Decimal) -> str:
    micros = int(
        (Decimal(seconds) * 1_000_000).to_integral_value(rounding=ROUND_CEILING)
    )
    try:
        return _time(timestamp(at, "at") + timedelta(microseconds=micros))
    except OverflowError as error:
        raise Invalid("invalid_field", "seconds") from error


def _row(row: sqlite3.Row, *documents: str) -> dict:
    result = dict(row)
    for key in documents:
        if result[key] is not None:
            result[key] = loads(result[key], key)
    return result


def _series(row: sqlite3.Row) -> dict:
    return _row(row, "quote", "policy", "approved_api_usd", "approved_plan_usd")


def _run(row: sqlite3.Row) -> dict:
    return _row(row, "reserved", "charged", "inputs", "settlement", "result")


def _sum(vectors: Iterable[dict]) -> dict:
    total = zero()
    for vector in vectors:
        for name in DIMENSIONS:
            total[name] += vector[name]
    return total


def _fits(amount: dict, limits: dict) -> bool:
    return all(amount[key] <= limits[key] for key in DIMENSIONS)


def _case(trial: dict) -> tuple[str, str]:
    return trial["case_id"], trial["case_version"]


def _series_limits(series: dict) -> dict:
    limits = series["quote"]["limits"]["series"]
    return limits | {key: min(limits[key], series[f"approved_{key}"]) for key in _MONEY}


def _file_sha(path: Path) -> str | None:
    try:
        if path.is_file():
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None
    return None


def _evidence_ok(run: dict) -> bool:
    result = run["result"]
    return result is not None and all(
        _file_sha(Path(ref["path"])) == ref["sha256"]
        for ref in (result["execution"], result["output"])
    )


def _role_group(run: dict) -> str:
    return "judging" if run["stage"] == "judging" else run["arm"]


def _audit_deviations(result: dict, experiment: dict, run_id: str) -> list[dict]:
    field = "settlement.result.audit"
    ref = result.get("audit")
    require(ref is not None, field, "missing_audit")
    try:
        path = Path(ref["path"])
        data = path.read_bytes() if path.is_file() else None
        if data is None:
            # Preserve FileNotFoundError for reconciliation of already verified results.
            path.stat()
    except (OSError, ValueError) as error:
        raise Invalid("missing_audit", field) from error
    if data is None:
        raise Invalid("missing_audit", field)
    require(
        hashlib.sha256(data).hexdigest() == ref["sha256"],
        field + ".sha256", "evidence_mismatch",
    )

    return replay_audit(
        experiment["profile"], experiment["uses"], loads(data, field),
        run_id=run_id, attempt_id=result["attempt_id"],
    )["deviations"]


def _live(run: dict, at: str) -> bool:
    return run["state"] == "running" and at < run["deadline"]


def _not_retryable(attempts: Iterable[dict]) -> bool:
    return any(r["state"] == "failed" and r["status"] == "completed" for r in attempts)


def _decision(decision: str, reason: str) -> dict:
    return {"decision": decision, "reason": reason}


def _refuse(reason: str) -> dict:
    return _decision("refused", reason)


def _event(
    db: sqlite3.Connection,
    at: str,
    kind: str,
    detail: dict,
    *,
    series_id: str | None = None,
    run_id: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO events(at,kind,series_id,run_id,detail) VALUES (?,?,?,?,?)",
        (at, kind, series_id, run_id, encode(detail)),
    )


def _period(db: sqlite3.Connection, at: str) -> dict | None:
    row = db.execute(
        "SELECT * FROM periods WHERE starts_at <= ? AND ? < ends_at", (at, at)
    ).fetchone()
    return _row(row, "limits") if row is not None else None


def _in_period(run: dict, period: dict) -> bool:
    return period["starts_at"] <= run["started_at"] < period["ends_at"]


def _stop(
    db: sqlite3.Connection, series: dict, scope: str, reason: str, at: str
) -> None:
    previous_scope, previous_reason = series["stop_scope"], series["stop_reason"]
    if (previous_scope, previous_reason) == (scope, reason):
        return
    if previous_scope == "all":
        unranked = len(_STOP_PRIORITY)
        if _STOP_PRIORITY.get(previous_reason, unranked) <= _STOP_PRIORITY.get(
            reason, unranked
        ):
            return

    sid = series["series_id"]
    db.execute(
        "UPDATE series SET state=?, stop_scope=?, stop_reason=? WHERE series_id=?",
        ("closed" if series["state"] == "closed" else "stopped", scope, reason, sid),
    )
    _event(db, at, "stop", {"scope": scope, "reason": reason}, series_id=sid)


def _policy(frozen: dict, budget: dict) -> dict:
    roles = {
        arm: (frozen["profile"]["baseline"] if arm == "baseline" else frozen[arm])["roles"]
        for arm in arms(frozen)
    }
    if budget["judging"] is not None:
        roles["judging"] = budget["judging"]["roles"]

    return {
        "purpose": frozen["purpose"],
        "stop_cost": frozen["stop"]["cost"],
        "roles": roles,
        "experiments": frozen.get("experiments", {}),
    }


class _Book:
    """One transaction's facts and derived trial view, shared by every scope."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self.series = {
            row["series_id"]: _series(row) for row in db.execute("SELECT * FROM series")
        }
        self.by_series: dict[str, list[dict]] = defaultdict(list)
        self.attempts: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.pending: dict[str, dict] = {}
        self.completed: dict[str, list[dict]] = defaultdict(list)
        self.runs = []
        self.unbounded = False
        self._trials: dict[str, dict[str, dict]] = {}
        self._baseline_groups: dict[str, dict[str, list[str]]] = {}
        self._resolved: dict[tuple[str, str], dict | None] = {}
        self._verified_audits: dict[str, bool] = {}

        for row in db.execute("SELECT * FROM runs ORDER BY started_at, run_id"):
            sid, tid, state = row["series_id"], row["trial_id"], row["state"]
            run = _run(row)
            self.runs.append(run)
            self.by_series[sid].append(run)
            self.attempts[sid, tid].append(run)
            if state == "completed":
                self.completed[tid].append(run)
            elif state in _PENDING:
                self.pending[tid] = run
                self.unbounded |= bool(run["unbounded"])

    def trials(self, quote: dict) -> dict[str, dict]:
        key = quote["quote_sha256"]
        if key not in self._trials:
            self._trials[key] = {t["trial_id"]: t for t in quote["trials"]}
        return self._trials[key]

    def resolve(self, quote: dict, trial: dict) -> dict | None:
        key = quote["quote_sha256"], trial["trial_id"]
        if key not in self._resolved:
            self._resolved[key] = self._find_result(quote, trial)
        return self._resolved[key]

    def _audit_ok(self, run: dict, policy: dict) -> bool:
        experiment = policy.get("experiments", {}).get(_role_group(run))
        if experiment is None:
            return True

        rid = run["run_id"]
        if rid not in self._verified_audits:
            try:
                self._verified_audits[rid] = not _audit_deviations(run["result"], experiment, rid)
            except Invalid:
                self._verified_audits[rid] = False

        return self._verified_audits[rid]

    def evidence_ok(self, run: dict) -> bool:
        return _evidence_ok(run) and self._audit_ok(run, self.series[run["series_id"]]["policy"])

    def _matches_assessment(self, run: dict, trial: dict, frozen_at: str) -> bool:
        if (
            run["arm"] != "baseline"
            or run["stage"] != trial["stage"]
            or run["started_at"] < frozen_at
        ):
            return False
        owner = self.series[run["series_id"]]
        policy = owner["policy"]
        origin = self.trials(owner["quote"])[trial["trial_id"]]
        return (
            policy.get("purpose") != "single_arm"
            and origin["assessment_sha256"] == trial["assessment_sha256"]
            and origin.get("experiment_sha256") == trial.get("experiment_sha256")
            and origin.get("uses") == trial.get("uses")
            and self._audit_ok(run, policy)
        )

    @cached_property
    def _completion_sequences(self) -> dict[str, int]:
        # `ended_at` can predate reconciliation, when a result becomes reusable.
        return dict(
            self._db.execute(
                """SELECT events.run_id, MAX(events.seq)
                   FROM events JOIN runs USING (run_id)
                   WHERE events.kind IN ('settle', 'reconcile')
                     AND runs.state = 'completed' AND runs.stage = 'baseline'
                   GROUP BY events.run_id"""
            )
        )

    def _foreign_baseline(
        self, quote: dict, trial: dict, frozen_at: str
    ) -> dict | None:
        sid, tid, key = quote["series_id"], trial["trial_id"], quote["quote_sha256"]
        trials = self.trials(quote)
        if key not in self._baseline_groups:
            self._baseline_groups[key] = {
                dep: judge["depends_on"]
                for judge in trials.values()
                if judge["stage"] == "judging"
                and judge["arm"] == "baseline"
                and len(judge["depends_on"]) > 1
                for dep in judge["depends_on"]
            }

        group = self._baseline_groups[key].get(tid, (tid,))
        if any((sid, dep) in self.attempts for dep in group):
            return None

        # A case judgment covers the whole group; mixing batches would rejudge
        # a shared attempt. The first complete group stays selected as others finish.
        sources = []
        for anchor in self.completed.get(group[0], ()):
            src = anchor["series_id"]
            for dep in group:
                chain = self.attempts.get((src, dep), ())
                if len(chain) != 1:
                    break
                run = chain[0]
                if (
                    run["state"] != "completed"
                    or run["attempt"] != 1
                    or run["retry_of"] is not None
                    or not self._matches_assessment(run, trials[dep], frozen_at)
                ):
                    break
            else:
                sources.append(src)
                if len(group) == 1:
                    break

        source = sources[0] if sources else None
        if len(sources) > 1:
            sequences = self._completion_sequences
            source = min(
                sources,
                key=lambda src: max(
                    sequences[self.attempts[src, dep][0]["run_id"]] for dep in group
                ),
            )

        for dep in group:
            self._resolved[key, dep] = (
                self.attempts[source, dep][0] if source is not None else None
            )
        return self._resolved[key, tid]

    def _find_result(self, quote: dict, trial: dict) -> dict | None:
        sid, tid, stage = quote["series_id"], trial["trial_id"], trial["stage"]
        own = self.attempts.get((sid, tid), ())
        completed = next((run for run in own if run["state"] == "completed"), None)
        if completed is not None:
            return completed
        if trial["arm"] != "baseline" or stage not in ("baseline", "judging"):
            return None

        frozen_at = _at(quote["frozen_at"], "frozen_at")
        if stage == "baseline":
            return self._foreign_baseline(quote, trial, frozen_at)

        # The report includes work retry chains, but not judge runs.
        input_ids = None
        for run in self.completed.get(tid, ()):
            if not self._matches_assessment(run, trial, frozen_at):
                continue
            if input_ids is None:
                input_ids = []
                for dependency in trial["depends_on"]:
                    resolved = self.resolve(quote, self.trials(quote)[dependency])
                    if resolved is None:
                        return None
                    input_ids.append(resolved["run_id"])
            if run["inputs"] == input_ids:
                return run
        return None

    def held(self, series: dict, *, exclude: str | None = None) -> Iterator[dict]:
        if series["state"] == "closed":
            return
        sid, quote = series["series_id"], series["quote"]
        trials = self.trials(quote)
        for trial in trials.values():
            tid = trial["trial_id"]
            if (
                trial["stage"] != "judging"
                or tid == exclude
                or (sid, tid) in self.attempts
                or self.resolve(quote, trial) is not None
            ):
                continue
            for dependency in trial["depends_on"]:
                if self.resolve(quote, trials[dependency]) is not None:
                    continue
                attempts = self.attempts.get((sid, dependency), ())
                if _not_retryable(attempts) or (
                    len(attempts) >= quote["max_attempts"]
                    and all(a["state"] == "failed" for a in attempts)
                ):
                    break
            else:
                yield trial

    def period_held(self, *, exclude_series: str | None = None) -> dict:
        return _sum(
            trial["ceiling"]
            for sid, series in self.series.items()
            if sid != exclude_series
            for trial in self.held(series)
        )

    def reused(self, quote: dict) -> Iterator[dict]:
        sid = quote["series_id"]
        for trial in self.trials(quote).values():
            run = self.resolve(quote, trial)
            if run is not None and run["series_id"] != sid:
                yield run

    def relevant(self, quote: dict) -> list[dict]:
        sid = quote["series_id"]
        runs = list(self.by_series.get(sid, ()))
        runs.extend(
            run
            for tid in self.trials(quote)
            if (run := self.pending.get(tid)) is not None and run["series_id"] != sid
        )
        runs.extend(self.reused(quote))
        return sorted(runs, key=lambda run: (run["started_at"], run["run_id"]))


def _logical_cost(vector: dict, cost: dict) -> Decimal | int:
    return vector["api_usd"] + (vector["plan_usd"] if cost["basis"] == "tariff" else 0)


def _logical_fits(series: dict, obligations: dict, reused: Iterable[dict]) -> bool:
    cost = series["policy"]["stop_cost"]
    if cost is None:
        return True
    avoided = sum(_logical_cost(run["charged"], cost) for run in reused)
    return avoided + _logical_cost(obligations, cost) <= number(
        cost["amount"], "stop.cost.amount"
    )


def _scope_fits(
    runs: list[dict], required: dict, limits: dict, at: str
) -> tuple[bool, bool]:
    amount = add(required, _sum(run["charged"] for run in runs))
    if _fits(amount, limits):
        return True, True
    live = _sum(run["reserved"] for run in runs if _live(run, at))
    return False, _fits(add(amount, live, -1), limits)


def _permission(
    book: _Book,
    series: dict,
    trial: dict,
    period: dict,
    at: str,
    reused: list[dict],
) -> tuple[bool, bool]:
    sid, tid = series["series_id"], trial["trial_id"]
    own = book.by_series.get(sid, [])
    case = _case(trial)
    held = list(book.held(series, exclude=tid))
    need = trial["ceiling"]
    series_need = add(need, _sum(j["ceiling"] for j in held))
    case_need = add(need, _sum(j["ceiling"] for j in held if _case(j) == case))
    period_need = add(series_need, book.period_held(exclude_series=sid))
    scopes = (
        (own, series_need, _series_limits(series)),
        (
            [r for r in own if _case(r) == case],
            case_need,
            series["quote"]["limits"]["case"],
        ),
        (
            [r for r in book.runs if _in_period(r, period)],
            period_need,
            period["limits"],
        ),
    )
    fits = possible = True
    for runs, required, limits in scopes:
        now, later = _scope_fits(runs, required, limits, at)
        fits &= now
        possible &= later
    if series["policy"]["stop_cost"] is not None:
        amount = add(series_need, _sum(run["charged"] for run in own))
        if not _logical_fits(series, amount, reused):
            fits = False
            live = _sum(run["reserved"] for run in own if _live(run, at))
            possible &= _logical_fits(series, add(amount, live, -1), reused)
    return fits, possible


def _validate_approval(book: _Book, series: dict, period: dict) -> None:
    sid, quote = series["series_id"], series["quote"]
    held = list(book.held(series))
    own = book.by_series.get(sid, ())
    required = add(
        _sum(run["charged"] for run in own), _sum(t["ceiling"] for t in held)
    )
    require(_fits(required, _series_limits(series)), "limits.series", "limit_reached")
    if series["policy"]["stop_cost"] is not None:
        require(
            _logical_fits(series, required, book.reused(quote)),
            "stop.cost",
            "limit_reached",
        )
    cases: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for run in own:
        cases[_case(run)].append(run["charged"])
    for trial in held:
        cases[_case(trial)].append(trial["ceiling"])
    for vectors in cases.values():
        require(
            _fits(_sum(vectors), quote["limits"]["case"]),
            "limits.case",
            "limit_reached",
        )
    period_required = add(
        _sum(run["charged"] for run in book.runs if _in_period(run, period)),
        add(_sum(t["ceiling"] for t in held), book.period_held(exclude_series=sid)),
    )
    require(_fits(period_required, period["limits"]), "period.limits", "limit_reached")


def _validate_settlement(settlement: dict) -> None:
    document(settlement, "settlement")
    fields(
        settlement,
        "settlement",
        "kind schema_version run_id status error routes usage result",
    )
    text(settlement["run_id"], "settlement.run_id")
    require(
        settlement["status"]
        in ("completed", "error", "timeout", "limit", "interrupted"),
        "settlement.status",
    )
    require(
        settlement["error"]
        in (None, "payment_required", "rate_limited", "context_overflow", "other"),
        "settlement.error",
    )
    for route in items(settlement["routes"], "settlement.routes", empty=True):
        fields(route, "settlement.routes", _ROUTE)
        strings(route, "settlement.routes", _ROUTE)
    usage, result = settlement["usage"], settlement["result"]
    fields(usage, "settlement.usage", " ".join(_USAGE))
    for key in _USAGE:
        if usage[key] is not None:
            field = f"settlement.usage.{key}"
            require(number(usage[key], field) <= _MAX_USAGE, field)
    require(
        settlement["status"] != "completed" or result is not None, "settlement.result"
    )
    if result is not None:
        fields(result, "settlement.result", "attempt_id execution output", "audit")
        text(result["attempt_id"], "settlement.result.attempt_id")
        for key in ("execution", "output", "audit"):
            if key not in result:
                continue
            name = f"settlement.result.{key}"
            ref = result[key]
            fields(ref, name, "path sha256")
            text(ref["path"], f"{name}.path")
            require(Path(ref["path"]).is_absolute(), f"{name}.path")
            sha(ref["sha256"], f"{name}.sha256")


def _preserves(before: dict, after: dict) -> bool:
    return (
        before["status"] == after["status"]
        and before["error"] == after["error"]
        and all(route in after["routes"] for route in before["routes"])
        and (before["result"] is None or before["result"] == after["result"])
        and all(
            value is None or value == after["usage"][key]
            for key, value in before["usage"].items()
        )
    )


def _route_changes(roles: list[dict], routes: list[dict]) -> tuple[bool, bool]:
    expected = {role["role"]: role for role in roles}
    billings = {(role["operator"], role["billing_source"]) for role in roles}
    billing = model = False
    for actual in routes:
        role = expected.get(actual["role"])
        source = actual["operator"], actual["billing_source"]
        if role is None:
            model = True
            billing |= bool(billings) and source not in billings
        else:
            billing |= source != (role["operator"], role["billing_source"])
            model |= (actual["model"], actual["reasoning"]) != (
                role["requested_model"],
                role["reasoning"],
            )
    return billing, model


def _reconciliation(db: sqlite3.Connection, run_id: str) -> dict | None:
    row = db.execute(
        "SELECT detail FROM events WHERE run_id=? AND kind='reconcile'", (run_id,)
    ).fetchone()
    return cast(dict, loads(row["detail"])) if row is not None else None


def _settled(run: dict) -> dict:
    return {
        "run_id": run["run_id"],
        "state": run["state"],
        "status": run["status"],
        "error": run["settlement"]["error"],
        "charged": run["charged"],
        "unbounded": bool(run["unbounded"]),
        "result": run["result"],
    }


def _judging_inputs(
    book: _Book, quote: dict, trial: dict, at: str
) -> tuple[list[dict], dict | None]:
    resolved, missing = [], []
    for tid in trial["depends_on"]:
        run = book.resolve(quote, book.trials(quote)[tid])
        if run is None:
            missing.append(tid)
        else:
            resolved.append(run)
    if missing:
        waiting = any(
            tid in book.pending and _live(book.pending[tid], at) for tid in missing
        )
        return [], _decision("wait" if waiting else "refused", "not_ready")
    if not all(map(book.evidence_ok, resolved)):
        return [], _refuse("result_missing")
    return [
        {"run_id": r["run_id"], "output": r["result"]["output"]} for r in resolved
    ], None


def _present_run(run: dict, book: _Book) -> dict:
    return run | {
        "started_at": _display(run["started_at"]),
        "ended_at": _display(run["ended_at"]),
        "deadline": _display(run["deadline"]),
        "evidence_ok": book.evidence_ok(run),
    }


class Ledger:
    """A durable budget and execution ledger shared by all participating runners."""

    def __init__(self, path: Path) -> None:
        self.path = path.absolute()

    @contextmanager
    def _transaction(
        self, *, write: bool = False, create: bool = False
    ) -> Iterator[sqlite3.Connection | None]:
        if create:
            self._prepare_path()
        try:
            db = sqlite3.connect(
                self.path.as_uri() + "?mode=rw",
                uri=True,
                isolation_level=None,
                timeout=30,
            )
        except sqlite3.OperationalError:
            try:
                self.path.stat()
            except FileNotFoundError:
                if not create:
                    yield None
                    return
            raise

        with closing(db), db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA fullfsync=ON")
            db.execute("PRAGMA foreign_keys=ON")
            if not write:
                db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and create and self.path.stat().st_size == 0:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute("PRAGMA user_version=1")
            else:
                require(version == 1, "ledger.user_version", "unsupported_version")
            yield db

    def _prepare_path(self) -> None:
        absent = []
        directory = self.path.parent
        while not directory.exists():
            absent.append(directory)
            directory = directory.parent
        for directory in reversed(absent):
            directory.mkdir(mode=0o700, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return
        os.close(fd)

    def set_period(self, period: dict, at: str) -> None:
        """Set period limits without overlapping or reassigning existing periods."""
        at = _at(at)
        document(period, "period")
        fields(
            period,
            "period",
            "kind schema_version period_id starts_at ends_at limits approved approval_ref",
        )
        strings(period, "period", "period_id approval_ref")
        require(period["approved"] is True, "period.approved")
        start = _at(period["starts_at"], "period.starts_at")
        end = _at(period["ends_at"], "period.ends_at")
        require(start < end, "period.ends_at")
        fields(period["limits"], "period.limits", " ".join(DIMENSIONS))
        limits = {
            key: number(period["limits"][key], f"period.limits.{key}")
            for key in DIMENSIONS
        }
        pid, ref = period["period_id"], period["approval_ref"]

        with self._transaction(write=True, create=True) as db:
            assert db is not None
            old = db.execute(
                "SELECT * FROM periods WHERE period_id=?", (pid,)
            ).fetchone()
            require(
                old is None or (old["starts_at"], old["ends_at"]) == (start, end),
                "period.period_id",
                "identity_conflict",
            )
            overlap = db.execute(
                "SELECT 1 FROM periods WHERE period_id != ? AND starts_at < ? AND ends_at > ?",
                (pid, end, start),
            ).fetchone()
            require(overlap is None, "period", "period_overlap")
            book = _Book(db)
            spent = _sum(
                run["charged"] for run in book.runs if start <= run["started_at"] < end
            )
            require(
                _fits(add(spent, book.period_held()), limits),
                "period.limits",
                "limit_reached",
            )
            if (
                old is not None
                and loads(old["limits"], "limits") == limits
                and old["approval_ref"] == ref
            ):
                return
            db.execute(
                """INSERT INTO periods VALUES (?,?,?,?,?) ON CONFLICT(period_id) DO UPDATE
                   SET limits=excluded.limits, approval_ref=excluded.approval_ref""",
                (pid, start, end, encode(limits), ref),
            )
            _event(
                db,
                at,
                "period",
                {"period_id": pid, "limits": limits, "approval_ref": ref},
            )

    def approve(
        self,
        frozen: dict,
        budget: dict,
        tariff: dict,
        api_usd: Decimal,
        plan_usd: Decimal,
        approval_ref: str,
        at: str,
    ) -> dict:
        """Recalculate and authorize precisely the quoted monetary maxima."""
        quote = build_quote(frozen, budget, tariff, at)
        at = _at(at)
        if quote["refusals"]:
            issue = quote["refusals"][0]
            raise Invalid(issue["code"], issue["field"])
        cap = quote["totals"]["maximum"]
        text(approval_ref, "approval_ref")
        amounts = {
            "api_usd": number(api_usd, "api_usd"),
            "plan_usd": number(plan_usd, "plan_usd"),
        }
        sid = quote["series_id"]

        with self._transaction(write=True) as db:
            if db is None or (period := _period(db, at)) is None:
                raise Invalid("no_period", "period")
            for key, amount in amounts.items():
                require(amount == cap[key], key, "amount_mismatch")
            book = _Book(db)
            old = book.series.get(sid)
            if old is not None:
                require(old["state"] != "closed", "series", "closed")
                own = book.by_series.get(sid, ())
                require(
                    not any(run["state"] in _PENDING for run in own),
                    "series",
                    "unreconciled",
                )
                if own:
                    previous = old["quote"]
                    require(
                        previous["plan_sha256"] == quote["plan_sha256"]
                        and book.trials(previous).keys() == book.trials(quote).keys(),
                        "series",
                        "identity_conflict",
                    )
            series = {
                "series_id": sid,
                "quote": quote,
                "policy": _policy(frozen, budget),
                "approved_api_usd": amounts["api_usd"],
                "approved_plan_usd": amounts["plan_usd"],
                "approval_ref": approval_ref,
                "state": old["state"] if old else "approved",
            }
            _validate_approval(book, series, period)
            if (
                old is not None
                and old["quote"] == quote
                and old["approval_ref"] == approval_ref
            ):
                return quote
            db.execute(
                """INSERT INTO series(series_id,quote,policy,approved_api_usd,approved_plan_usd,approval_ref,state)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(series_id) DO UPDATE SET
                   quote=excluded.quote, policy=excluded.policy, approved_api_usd=excluded.approved_api_usd,
                   approved_plan_usd=excluded.approved_plan_usd, approval_ref=excluded.approval_ref""",
                (
                    sid,
                    encode(quote),
                    encode(series["policy"]),
                    encode(amounts["api_usd"]),
                    encode(amounts["plan_usd"]),
                    approval_ref,
                    series["state"],
                ),
            )
            _event(
                db,
                at,
                "approve",
                amounts
                | {"quote_sha256": quote["quote_sha256"], "approval_ref": approval_ref},
                series_id=sid,
            )
        return quote

    def claim(
        self,
        series_id: str,
        trial_id: str,
        config: dict,
        input_tokens: int,
        requester: str,
        at: str,
    ) -> dict:
        """Return a decision, atomically reserving the ceiling only on a grant."""
        at = _at(at)
        with self._transaction(write=True) as db:
            if db is None:
                return _refuse("no_approval")
            book = _Book(db)
            series = book.series.get(series_id)
            if series is None:
                return _refuse("no_approval")
            trial = book.trials(series["quote"]).get(trial_id)
            if trial is None:
                return _refuse("unknown_trial")
            return self._claim(
                db, book, series, trial, config, input_tokens, requester, at
            )

    def _claim(
        self,
        db: sqlite3.Connection,
        book: _Book,
        series: dict,
        trial: dict,
        config: dict,
        input_tokens: int,
        requester: str,
        at: str,
    ) -> dict:
        sid, tid, quote = series["series_id"], trial["trial_id"], series["quote"]
        audited = "experiment_sha256" in trial
        if audited and digest(config) != trial["config_sha256"]:
            return _refuse("config_mismatch")
        result = book.resolve(quote, trial)
        if result is not None:
            if not book.evidence_ok(result):
                return _refuse("result_missing")
            return {
                "decision": "reuse",
                "run_id": result["run_id"],
                "result": result["result"],
                "repetition_ids": trial["repetition_ids"],
                "cost": result["charged"],
            }
        pending = book.pending.get(tid)
        if pending is not None:
            if _live(pending, at):
                return {
                    "decision": "busy",
                    "run_id": pending["run_id"],
                    "requester": pending["requester"],
                    "deadline": _display(pending["deadline"]),
                }
            return _refuse("unreconciled")
        if series["state"] == "closed":
            return _refuse("closed")
        judging = trial["stage"] == "judging"
        if series["stop_scope"] == "all" or (
            series["stop_scope"] == "work" and not judging
        ):
            return dict(_refuse("stopped"), stop_reason=series["stop_reason"])
        if book.unbounded:
            return _refuse("unreconciled_charge")
        if not audited and digest(config) != trial["config_sha256"]:
            return _refuse("config_mismatch")
        require(type(input_tokens) is int and input_tokens >= 0, "input_tokens")
        if input_tokens > trial["run"]["context_tokens"]:
            return _refuse("context_too_large")
        if at < _at(quote["frozen_at"], "frozen_at"):
            return _refuse("not_frozen")
        reserve = trial["ceiling"]
        deadline = _deadline(at, reserve["seconds"])
        if at < _at(quote["tariff_valid_from"]) or deadline > _at(
            quote["tariff_valid_to"]
        ):
            return _refuse("stale_tariff")
        attempts = book.attempts.get((sid, tid), ())
        if len(attempts) >= quote["max_attempts"]:
            return _refuse("attempts_exhausted")
        if _not_retryable(attempts):
            return _refuse("not_retryable")
        inputs, refused = _judging_inputs(book, quote, trial, at)
        if refused is not None:
            return refused

        own = book.by_series.get(sid, ())
        reused = list(book.reused(quote))
        stop_time = quote["stop_time_s"]
        if stop_time is not None:
            start = min(
                (r["started_at"] for group in (own, reused) for r in group), default=at
            )
            if deadline > _deadline(min(at, start), stop_time):
                _stop(db, series, "all", "time_limit", at)
                return _refuse("time_limit")
        if sum(_live(run, at) for run in own) >= quote["parallel"]:
            return _decision("wait", "parallel")
        period = _period(db, at)
        if period is None:
            return _refuse("no_period")
        fits, can_wait = _permission(book, series, trial, period, at, reused)
        if not fits:
            if can_wait:
                return _decision("wait", "pool")
            # A retry cannot consume or strand the next judge's first-pass hold.
            if not (judging and attempts):
                _stop(db, series, "all" if judging else "work", "limit_reached", at)
            return _refuse("limit_reached")

        text(requester, "requester")
        last = max(attempts, key=lambda r: r["attempt"], default=None)
        if last is not None:
            require(at >= last["ended_at"], "at", "invalid_timestamp")
        run_id, attempt = str(uuid4()), len(attempts) + 1
        retry_of = last["run_id"] if last is not None else None
        vector = encode(reserve)
        db.execute(
            """INSERT INTO runs(run_id,series_id,trial_id,stage,arm,case_id,case_version,attempt,retry_of,
               state,requester,started_at,deadline,reserved,charged,inputs)
               VALUES(?,?,?,?,?,?,?,?,?,'running',?,?,?,?,?,?)""",
            (
                run_id,
                sid,
                tid,
                trial["stage"],
                trial["arm"],
                *_case(trial),
                attempt,
                retry_of,
                requester,
                at,
                deadline,
                vector,
                vector,
                encode([r["run_id"] for r in inputs]),
            ),
        )
        _event(
            db,
            at,
            "grant",
            {"trial_id": tid, "reserved": reserve, "requester": requester},
            series_id=sid,
            run_id=run_id,
        )
        grant = {
            "decision": "granted",
            "run_id": run_id,
            "attempt": attempt,
            "retry_of": retry_of,
            "deadline": _display(deadline),
            "run": trial["run"],
            "reserved": reserve,
        }
        if judging:
            grant["inputs"] = inputs
        return grant

    def settle(self, settlement: dict, at: str) -> dict:
        """Record execution facts and replace the reservation with measured charges."""
        return self._settle(settlement, _at(at), None)

    def reconcile(self, settlement: dict, evidence: Path, at: str) -> dict:
        """Resolve an ambiguous or overdue run with independently recorded evidence."""
        path = evidence.absolute()
        checksum = _file_sha(path)
        require(checksum is not None, "evidence", "evidence_missing")
        return self._settle(
            settlement, _at(at), {"path": str(path), "sha256": checksum}
        )

    def _settle(self, settlement: dict, at: str, evidence: dict | None) -> dict:
        _validate_settlement(settlement)
        # Normalize numeric inputs consistently with the stored canonical documents.
        settlement = cast(dict, loads(encode(settlement)))
        usage = settlement["usage"]
        ambiguous = any(usage[key] is None for key in _MONEY)
        if evidence is not None:
            require(not ambiguous, "settlement.usage", "unknown_charge")
        run_id = settlement["run_id"]

        with self._transaction(write=True) as db:
            if db is None:
                raise Invalid("unknown_run", "run_id")
            row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise Invalid("unknown_run", "run_id")
            run = _run(row)
            previous = run["settlement"]
            if evidence is None and previous is not None:
                if previous == settlement:
                    return _settled(run)
                recorded = _reconciliation(db, run_id)
                original = recorded.get("original") if recorded is not None else None
                if original is not None and original["settlement"] == settlement:
                    return original["reply"]
                raise Invalid("identity_conflict", "settlement")
            if evidence is not None:
                if run["state"] not in _PENDING:
                    recorded = _reconciliation(db, run_id)
                    require(
                        previous == settlement
                        and recorded is not None
                        and all(recorded[k] == evidence[k] for k in evidence),
                        "settlement",
                        "identity_conflict",
                    )
                    return _settled(run)
                require(not _live(run, at), "run_id", "still_running")
                require(
                    previous is None or _preserves(previous, settlement),
                    "settlement",
                    "identity_conflict",
                )
            require(
                at >= (run["ended_at"] or run["started_at"]), "at", "invalid_timestamp"
            )
            return self._record_settlement(db, run, settlement, at, evidence, ambiguous)

    def _record_settlement(
        self,
        db: sqlite3.Connection,
        run: dict,
        settlement: dict,
        at: str,
        evidence: dict | None,
        ambiguous: bool,
    ) -> dict:
        sid, run_id = run["series_id"], run["run_id"]
        series = _series(
            db.execute("SELECT * FROM series WHERE series_id=?", (sid,)).fetchone()
        )
        status, routes, usage = (
            settlement["status"],
            settlement["routes"],
            settlement["usage"],
        )
        reserve, result = run["reserved"], settlement["result"]
        execution = result["execution"]["sha256"] if result is not None else None
        # Lost artifacts must not prevent reconciling charges for an already verified result.
        if result is not None and result != run["result"]:
            require(
                _evidence_ok({"result": result}), "settlement.result", "result_missing"
            )
            duplicate = db.execute(
                "SELECT 1 FROM runs WHERE execution_sha256=? AND run_id != ?",
                (execution, run_id),
            ).fetchone()
            require(duplicate is None, "settlement.result.execution", "evidence_reused")

        role_group = _role_group(run)
        policy = series["policy"]
        roles = policy["roles"][role_group]
        experiment = policy.get("experiments", {}).get(role_group)
        completed = status == "completed"
        deviations = None
        if experiment is not None and result is not None and (completed or "audit" in result):
            try:
                deviations = _audit_deviations(result, experiment, run_id)
            except Invalid as error:
                if (
                    evidence is None
                    or result != run["result"]
                    or not isinstance(error.__cause__, FileNotFoundError)
                ):
                    raise
                # A lost audit can still support billing reconciliation, but not reuse.
                prior = db.execute(
                    "SELECT detail FROM events WHERE run_id=? AND kind='settle'", (run_id,)
                ).fetchone()
                if prior is None:
                    raise
                deviations = loads(prior["detail"]).get("experiment_deviations")
                if deviations is None:
                    raise

        price_deviated = deviations is not None and leaves_price_unknown(
            deviations, completed=completed
        )
        audit_deviated = price_deviated or (completed and bool(deviations))
        routes_unknown = False
        if roles and (ambiguous or completed):
            reported_roles = {route["role"] for route in routes}
            routes_unknown = any(role["role"] not in reported_roles for role in roles)
        require(
            ambiguous or not completed or audit_deviated or not routes_unknown,
            "settlement.routes",
            "unknown_route",
        )
        billing, model = _route_changes(roles, routes)
        charged = {"attempts": 1}
        for key in _USAGE:
            if usage[key] is None:
                charged[key] = reserve[key]
            elif ambiguous:
                charged[key] = max(reserve[key], usage[key])
            else:
                charged[key] = usage[key]
        unbounded = False
        if ambiguous:
            state = "ambiguous"
            unbounded = billing or model or routes_unknown or price_deviated
        elif completed and not (billing or model or audit_deviated):
            state = "completed"
        else:
            state = "failed"
        error = settlement["error"]
        stops = (
            (audit_deviated, "experiment_deviation"),
            (billing, "billing_switched"),
            (model, "model_substituted"),
            (not _fits(charged, reserve), "over_limit"),
            (error == "payment_required", "payment_required"),
            (error == "rate_limited", "rate_limited"),
            (status == "error", "run_error"),
        )
        reason = min(
            (name for condition, name in stops if condition),
            key=_STOP_PRIORITY.__getitem__,
            default=None,
        )
        db.execute(
            """UPDATE runs SET state=?,status=?,ended_at=?,charged=?,unbounded=?,settlement=?,result=?,execution_sha256=?
               WHERE run_id=?""",
            (
                state,
                status,
                run["ended_at"] or at,
                encode(charged),
                unbounded,
                encode(settlement),
                encode(result) if result is not None else None,
                execution,
                run_id,
            ),
        )
        if evidence is not None:
            kind, detail = "reconcile", dict(evidence)
            if run["settlement"] is not None:
                # A late duplicate of the original submission still gets its own receipt.
                detail["original"] = {
                    "settlement": run["settlement"],
                    "reply": _settled(run),
                }
        else:
            kind, detail = "settle", {"state": state, "charged": charged}
        if deviations is not None:
            detail["experiment_deviations"] = deviations
        _event(db, at, kind, detail, series_id=sid, run_id=run_id)
        if reason is not None:
            _stop(db, series, "all", reason, at)
        return _settled(
            run
            | {
                "state": state,
                "status": status,
                "settlement": settlement,
                "charged": charged,
                "unbounded": unbounded,
                "result": result,
            }
        )

    def resume(self, series_id: str, reason: str, at: str) -> None:
        """Clear a stop without changing approval, spending, or attempt limits."""
        self._change_series(series_id, reason, _at(at), close=False)

    def close(self, series_id: str, reason: str, at: str) -> None:
        """Permanently stop new grants and release unused judging reservations."""
        self._change_series(series_id, reason, _at(at), close=True)

    def _change_series(self, sid: str, reason: str, at: str, *, close: bool) -> None:
        text(reason, "reason")
        with self._transaction(write=True) as db:
            if db is None:
                raise Invalid("no_approval", "series")
            row = db.execute(
                "SELECT state,stop_reason FROM series WHERE series_id=?", (sid,)
            ).fetchone()
            if row is None:
                raise Invalid("no_approval", "series")
            if close:
                if row["state"] == "closed":
                    return
                running = db.execute(
                    "SELECT 1 FROM runs WHERE series_id=? AND state='running' AND deadline > ?",
                    (sid, at),
                ).fetchone()
                require(running is None, "series", "still_running")
                db.execute("UPDATE series SET state='closed' WHERE series_id=?", (sid,))
            else:
                require(row["state"] != "closed", "series", "closed")
                if row["state"] != "stopped":
                    return
                require(row["stop_reason"] != "experiment_deviation", "series", "not_retryable")
                db.execute(
                    "UPDATE series SET state='approved',stop_scope=NULL,stop_reason=NULL WHERE series_id=?",
                    (sid,),
                )
            _event(
                db,
                at,
                "close" if close else "resume",
                {"reason": reason},
                series_id=sid,
            )

    def runs(self, quote: dict) -> list[dict]:
        """Provide own runs, shared unfinished runs and eligible reusable evidence."""
        with self._transaction() as db:
            if db is None:
                return []
            book = _Book(db)
            return [_present_run(run, book) for run in book.relevant(quote)]

    def status(self, series_id: str, at: str) -> dict:
        """Report coverage, remaining capacity and the report bundle's stop reason."""
        at = _at(at)
        with self._transaction() as db:
            if db is None:
                raise Invalid("no_approval", "series")
            book = _Book(db)
            series = book.series.get(series_id)
            if series is None:
                raise Invalid("no_approval", "series")
            quote = series["quote"]
            rows = book.relevant(quote)
            for run in rows:
                run["evidence_ok"] = book.evidence_ok(run)
            summary = coverage(quote, rows)
            visible = [
                r
                for r in rows
                if r["series_id"] == series_id or r["state"] == "completed"
            ]
            start = min((r["started_at"] for r in visible), default=None)
            end = None
            if visible and not any(r["state"] in _PENDING for r in visible):
                end = max(r["ended_at"] for r in visible)
            held = _sum(t["ceiling"] for t in book.held(series))
            own = _sum(r["charged"] for r in book.by_series.get(series_id, ()))
            period = _period(db, at)
            period_left = (
                None
                if period is None
                else add(
                    period["limits"],
                    _sum(r["charged"] for r in book.runs if _in_period(r, period)),
                    -1,
                )
            )
            run_summary = []
            for row in rows:
                info = {
                    k: row[k]
                    for k in (
                        "series_id",
                        "run_id",
                        "trial_id",
                        "stage",
                        "arm",
                        "case_id",
                        "case_version",
                        "attempt",
                        "retry_of",
                        "state",
                        "status",
                        "requester",
                        "reserved",
                        "charged",
                    )
                }
                info.update(
                    {
                        key: _display(row[key])
                        for key in ("started_at", "ended_at", "deadline")
                    }
                )
                run_summary.append(
                    info
                    | {
                        "error": row["settlement"]["error"]
                        if row["settlement"]
                        else None,
                        "overdue": row["state"] == "running" and not _live(row, at),
                    }
                )
            stop_reason = series["stop_reason"]
            bundle_stop = stop_reason
            if bundle_stop is None:
                if not summary["complete"]:
                    bundle_stop = "incomplete"
                elif not _logical_fits(
                    series, own, (r for r in visible if r["series_id"] != series_id)
                ):
                    # A foreign baseline can settle after this series' last grant.
                    bundle_stop = "limit_reached"
            return {
                "kind": "budget_status",
                "schema_version": 1,
                "series_id": series_id,
                "state": series["state"],
                "stop_scope": series["stop_scope"],
                "stop_reason": stop_reason,
                "quote_sha256": quote["quote_sha256"],
                "started_at": _display(start),
                "ended_at": _display(end),
                "coverage": summary,
                "held_for_judging": held,
                "left": {
                    "series": add(_series_limits(series), own, -1),
                    "period": period_left,
                },
                "runs": run_summary,
                "bundle_stop_reason": bundle_stop,
            }
