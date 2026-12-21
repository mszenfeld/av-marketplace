"""Build the single decision document consumed by text, HTML and readiness clients."""

from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from eval_adapters import read_source
from eval_contract import ARMS, Invalid, digest, document, loads, require, timestamp, validate_bundle, validate_frozen
from eval_evidence import load_evidence, proof_key, reconcile, unit
from eval_metrics import cost_totals, duration, measure, summarize, unavailable


def _matrix(plan: dict) -> dict:
    return {(arm, case['case_id'], case['case_version'], rep): (case, scope)
            for group in ('cases', 'calibration') for case in plan[group]
            for scope in [case['scope'] if group == 'cases' else 'calibration']
            for arm in ARMS for rep in case['repetition_ids']}


def _check_attempt(row: dict, case: dict, plan: dict, series: dict) -> None:
    require(row['quality_baseline_id'] == plan['quality_baseline_id'], 'quality_baseline_id', 'baseline_mismatch')
    require(row['series_id'] == plan['series_id'] and row['plan_sha256'] == plan['plan_sha256'],
            'plan_sha256', 'plan_mismatch')
    start = timestamp(row['started_at'], 'started_at')
    require(start >= timestamp(plan['frozen_at'], 'frozen_at') and start >= timestamp(series['started_at'], 'started_at'),
            'started_at', 'plan_mismatch')
    if series.get('ended_at'):
        end = timestamp(series['ended_at'], 'ended_at')
        for key in ('started_at', 'ended_at', 'visible_at'):
            if row[key]:
                require(timestamp(row[key], key) <= end, key, 'plan_mismatch')
    expected = plan['candidate'] if row['arm'] == 'candidate' else plan['profile']['baseline']
    observed = dict(row['observed'])
    for key in ('initial_sha', 'initial_state_sha256', 'tools', 'limits', 'input_sha256'):
        require(observed.pop(key, None) == case.get(key), key, 'plan_mismatch')
    observed['roles'] = [{k: v for k, v in role.items() if k != 'actual_models'} for role in observed['roles']]
    require(row['model_status'] != 'substituted', 'actual_models', 'model_substituted')
    require(observed['revision'] == expected['revision'], 'revision', 'stale_sha')
    require(digest(observed) == plan['arm_sha256'][row['arm']], 'observed', 'plan_mismatch')
    if row['execution_status'] == 'completed' and not row['issues']:
        profile = plan['metric_profile']
        require(row.get('criterion_id') == profile['criterion_id'], 'criterion_id', 'invalid_judgment')
        for metric, value in row['observations'].items():
            spec = profile['metrics'].get(metric)
            if spec:
                ratio = spec.get('aggregation', profile['aggregation']) == 'ratio'
                require(ratio == isinstance(value, dict), 'observations', 'invalid_metric')
    if row['scope'] == 'calibration':
        require(all(c['scope'] == 'calibration' for c in row['charges']), 'charges.scope', 'plan_mismatch')


def _limits(plan: dict, series: dict, attempts: list[dict], elapsed: Decimal | None) -> list[dict]:
    limits = plan['stop']
    problems = []
    if series.get('stop_reason'):
        problems.append(dict(code='stopped', field='stop_reason'))
    if limits['time'] is not None:
        limit = limits['time']['amount']
        if elapsed is None or elapsed > limit:
            problems.append(dict(code='time_limit' if elapsed is not None else 'missing_time', field='stop.time'))
        for row in attempts:
            if (duration(series.get('started_at'), row.get('started_at')) or 0) > limit:
                problems.append(dict(code='after_stop', attempt_id=row['attempt_id']))
    cost = limits['cost']
    if cost is not None:
        spent = Decimal(0)
        seen = set()
        for row in sorted(attempts, key=lambda a: a.get('started_at') or ''):
            if spent >= cost['amount'] and seen:
                problems.append(dict(code='after_stop', attempt_id=row['attempt_id']))
            charges = [c for c in row['charges'] if (c['basis'], c['unit']) == (cost['basis'], cost['unit'])]
            if not charges:
                problems.append(dict(code='missing_cost', attempt_id=row['attempt_id']))
            for charge in charges:
                if charge['charge_id'] not in seen:
                    spent += charge['amount']
                    seen.add(charge['charge_id'])
        if spent > cost['amount']:
            problems.append(dict(code='cost_limit', field='stop.cost'))
    return problems


def _collect(series: dict, roots: dict, profile: dict | None) -> dict:
    sid = series['series_id']
    issues, rows = [], []
    plan = None
    if series.get('frozen_plan') is not None:
        try:
            lock = loads(load_evidence(series['frozen_plan'], roots), 'frozen_plan')
            validate_frozen(lock)
            plan = lock
        except Invalid as error:
            issues.append(error.issue)
    else:
        issues.append(dict(code='missing_field', field='series.frozen_plan'))
    if profile is None:
        issues.append(dict(code='missing_baseline', field='profile'))
    elif plan:
        try:
            document(profile, 'profile')
            require(digest(profile) == plan['profile_sha256'], 'profile_sha256', 'baseline_mismatch')
        except Invalid as error:
            issues.append(error.issue)
    if plan:
        try:
            require(timestamp(plan['frozen_at'], 'frozen_at') <= timestamp(series.get('started_at'), 'started_at'),
                    'frozen_at', 'plan_mismatch')
        except Invalid as error:
            issues.append(error.issue)
        if plan['series_id'] != sid:
            issues.append(dict(code='plan_mismatch', field='series_id'))
        for key in ('git_base_sha', 'candidate_sha'):
            if series.get(key) != plan[key]:
                issues.append(dict(code='stale_sha', field=key))
    for index, source in enumerate(series['sources']):
        try:
            rows.extend(read_source(source, roots))
        except Invalid as error:
            issues.append(dict(error.issue, source=index))
    matrix = _matrix(plan) if plan else {}
    for row in rows:
        if 'adapter' in row:
            row['series_id'] = sid
            row['issues'].append(dict(code='missing_field', field='attempt.plan_sha256'))
        case, scope = matrix.get(unit(row)[1:], (None, 'unplanned'))
        row['scope'] = scope
        if plan and not case:
            row['issues'].append(dict(code='unexpected_repetition', field='repetition_id'))
        elif case and 'adapter' not in row:
            try:
                require(series.get('started_at'), 'series.started_at', 'missing_field')
                _check_attempt(row, case, plan, series)
            except Invalid as error:
                row['issues'].append(error.issue)
                row['functional_outcome'] = 'unknown'
    rows, conflicts = reconcile(rows, plan['stop']['max_attempts_per_repetition'] if plan else None)
    issues.extend(conflicts)
    remaining = set(matrix)
    for row in rows:
        if row['scope'] not in ('informational', 'calibration'):
            issues.extend(dict(issue, attempt_id=row['attempt_id']) for issue in row['issues'])
        if row['functional_outcome'] != 'unknown' and not row['issues']:
            remaining.discard(unit(row)[1:])
    missing = sorted(key for key in remaining if matrix[key][1] == 'required')
    if plan and not any(r['arm'] == 'baseline' for r in rows):
        issues.append(dict(code='missing_baseline', field='execution.baseline'))
    if missing:
        issues.append(dict(code='missing_repetition', field='execution.missing_required'))
    elapsed = None
    try:
        elapsed = duration(series.get('started_at'), series.get('ended_at'))
        if plan:
            issues.extend(_limits(plan, series, rows, elapsed))
            if elapsed is None:
                issues.append(dict(code='missing_field', field='series.duration'))
    except Invalid as error:
        issues.append(error.issue)
    execution = dict(attempts=rows, missing_required=missing, expected=len(matrix),
                     missing_informational=sorted(remaining.difference(missing)),
                     duration_s=measure(elapsed, int(elapsed is not None), 1),
                     started_at=series.get('started_at'), ended_at=series.get('ended_at'), stop_reason=series.get('stop_reason'))
    return dict(series_id=sid, plan=plan, differences=plan['differences'] if plan else [], execution=execution,
                reasons=issues, totals=cost_totals(rows), metrics=[], rule_results=[])


def _cross_checks(series: list[dict]) -> None:
    splits, evidence, charges = {}, {}, {}
    for entry in series:
        plan = entry['plan']
        if plan:
            for group in ('family_splits', 'input_splits'):
                for name, split in plan[group].items():
                    old, other = splits.setdefault((group,name), (split,entry))
                    if old != split:
                        for target in (entry, other):
                            target['reasons'].append(dict(code='split_conflict', field=group))
        for row in entry['execution']['attempts']:
            for cost in row['charges']:
                old, other = charges.setdefault(cost['charge_id'], (cost,entry))
                if old != cost:
                    for target in (entry, other):
                        target['reasons'].append(dict(code='identity_conflict', field='charge_id'))
            if not plan or 'adapter' in row or row['issues']:
                continue
            for role in ('execution', 'judgment'):
                if role not in row['evidence']:
                    continue
                key = proof_key(row['evidence'][role])
                prior, other = evidence.setdefault(key, (row,entry))
                if other is entry:
                    continue
                if not (prior['arm'] == row['arm'] == 'baseline' and unit(prior)[1:] == unit(row)[1:]
                        and prior['charges'] == row['charges'] and prior['observed'] == row['observed']):
                    for target in (entry, other):
                        target['reasons'].append(dict(code='evidence_reused', field=role))


def _compare(entry: dict, summaries: dict) -> None:
    plan = entry['plan']
    rules = {rule['metric']: rule for rule in plan['rules']}
    specs = plan['metric_profile']['metrics']
    for key in sorted(specs):
        if rules.get(key, {}).get('scope') == 'required' and any(
                summaries[arm]['metrics'][key]['state'] != 'measured' for arm in ARMS):
            entry['reasons'].append(dict(code='missing_metric', field=key))
    comparable = not entry['reasons']
    trends = set()
    for key in sorted(specs):
        spec = specs[key]
        rule = rules.get(key, {})
        required = rule.get('scope') == 'required'
        left, right = (summaries[arm]['metrics'][key] for arm in ARMS)
        metric = dict(metric=key, unit=spec['unit'], direction=spec['direction'], baseline=left, candidate=right,
                      delta=None, delta_pct=unavailable('not_comparable'), change='unknown',
                      attempts={arm:summaries[arm]['attempt_ids'] for arm in ARMS})
        result = dict(metric=key, scope=rule.get('scope','informational'), max_regression=rule.get('max_regression'),
                      decision='unknown' if required else 'informational', reason='not_comparable' if required else 'not_gated')
        if comparable and left['state'] == right['state'] == 'measured':
            base = left['value']
            delta = right['value'] - base
            metric.update(delta=delta, delta_pct=measure(100*delta/abs(base),1,1) if base else unavailable('zero_baseline'))
            if spec['direction'] != 'neutral':
                gain = delta if spec['direction'] == 'higher' else -delta
                metric['change'] = 'improved' if gain > 0 else 'regressed' if gain < 0 else 'unchanged'
                if required:
                    if gain:
                        trends.add(metric['change'])
                    fails = -gain > rule['max_regression']
                    result.update(decision='fail' if fails else 'pass',
                                  reason='regression' if fails else 'within_tolerance', adverse_delta=-gain)
        entry['metrics'].append(metric)
        entry['rule_results'].append(result)
    if comparable:
        entry['change'] = 'mixed' if len(trends)>1 else next(iter(trends), 'unchanged')
        entry['verdict'] = 'FAIL' if any(r['decision']=='fail' for r in entry['rule_results']) else 'PASS'


def _decide(entry: dict) -> None:
    plan, execution = entry['plan'], entry['execution']
    rows = execution['attempts']
    profile = plan['metric_profile'] if plan else {}
    groups = defaultdict(list)
    for row in rows:
        groups[row['arm']].append(row)
    entry['variants'] = {arm: summarize(group, profile if arm in ARMS else {}) for arm, group in sorted(groups.items())}
    entry.update(verdict='INCOMPLETE', change='unknown', release='undetermined')
    if plan:
        summaries = {arm: summarize([r for r in groups[arm] if r['scope']=='required'], profile) for arm in ARMS}
        _compare(entry, summaries)
        if plan['purpose'] == 'claude_control' or plan['split'] != 'holdout':
            entry.update(release='not_applicable', release_reason='control' if plan['purpose']=='claude_control' else plan['split'])
        elif entry['verdict'] != 'INCOMPLETE':
            entry['release'] = 'eligible' if entry['verdict']=='PASS' else 'blocked'
    entry['comparable'] = entry['verdict'] != 'INCOMPLETE'
    incomplete = not plan or execution['missing_required'] or any(
        issue['code'] in ('missing_metric','missing_field','evidence_missing','unsupported_version') for issue in entry['reasons'])
    entry['completeness'] = 'missing' if not rows else 'partial' if incomplete else 'complete'
    if entry['comparable']:
        for row in rows:
            if not row['issues'] and row['functional_outcome'] != 'unknown':
                row['attempt_verdict'] = 'PASS' if row['functional_outcome']=='success' else 'FAIL'


def build_result(bundle: dict, roots: dict[str, Path], profile: dict | None) -> dict:
    validate_bundle(bundle)
    series = [_collect(item, roots, profile) for item in sorted(bundle['series'], key=lambda s: s['series_id'])]
    _cross_checks(series)
    registry, rows = {}, []
    for entry in series:
        _decide(entry)
        for row in entry['execution']['attempts']:
            rows.append(row)
            invalid = {issue.get('proof') for issue in row['issues']}
            links = {}
            for key, ref in row['evidence'].items():
                if not isinstance(ref, dict):
                    continue
                evidence = {k:ref[k] for k in ('root','path','sha256','selector','provenance') if k in ref}
                evidence['verified'] = key not in invalid
                identity = digest(evidence)
                registry[identity] = evidence
                links[key] = identity
            row['evidence'] = links
    return dict(kind='result', schema_version=1, synthetic=bundle.get('synthetic', False), series=series,
                totals=cost_totals(rows), evidence=registry)
