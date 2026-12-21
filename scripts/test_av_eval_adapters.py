import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from eval_adapters import read_source
from eval_contract import Invalid, encode, freeze
from eval_result import build_result
from test_av_eval_contract import STAMP, inputs
from test_av_eval_evidence import save, trial


class ArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for path in ('cases', 'results/a', 'results/b', 'results/c', 'results/d'):
            (self.root/path).mkdir(parents=True)

    def read(self, adapter: str, path: str, **extra: object) -> list[dict]:
        source = dict(adapter=adapter, path=path, root='r', consent='local_only', **extra)
        return read_source(source, {'r': self.root})

    def meta(self, run: str = 'a', **extra: object) -> None:
        save(self.root, f'results/{run}/meta.json', dict(dict(run_id=run, case='test', rep=1,
             arm=dict(sha='b'*40, plugin_version='1'), cost_usd=1, wall_s=7, started=STAMP), **extra))

    def test_old_review_and_ungraded_omp(self) -> None:
        save(self.root, 'cases/test.json', dict(id='test', base='a'*40, request='PRIVATE'))
        self.meta(claude='1', is_error=False)
        save(self.root, 'results/a/judged.json', dict(run_id='a', important_found=['x'], important_total=2))
        row, = self.read('review', 'results/a')
        self.assertEqual(row['observed']['edition'], 'claude')
        self.assertEqual(row['observations']['important_found'], 1)
        self.assertNotIn(b'PRIVATE', encode(row))
        self.meta('b', harness=dict(name='omp', version='1'))
        other, = self.read('review', 'results/b')
        self.assertTrue(other['issues'])
        self.assertEqual(other['functional_outcome'], 'unknown')

    def test_plan_and_pilot(self) -> None:
        save(self.root, 'cases/test.json', dict(id='test', plan_sha256='e'*64, plans={'b'*40: 'c'*64}))
        self.meta(review={'kind': 'timeout'}, facts={'harness': {'name':'omp'}})
        save(self.root, 'results/a/judged.json', dict(run_id='a', defect_found=['d'], defect_refs=2))
        row, = self.read('plan_reviewer', 'results/a')
        self.assertEqual((row['execution_status'], row['observations']['defect_found']), ('timeout', 1))
        self.meta('b', run_kind='completed', delivery_completed=False, tasks_missing=[1], summary={'verification':{'fail':1}})
        pilot, = self.read('delivery', 'results/b')
        self.assertEqual(pilot['observed']['input_sha256'], 'c'*64)
        self.assertFalse(pilot['observations']['delivery_completed'])
        self.assertEqual(pilot['functional_outcome'], 'unknown')

    def test_replay_pairs_segments_without_copying_text(self) -> None:
        save(self.root, 'replay', dict(arms=[dict(name='base', sha='a'), dict(name='head', sha='b')],
             verdict='PASS', results={arm:[dict(id='s', rounds=[dict(outcome='approve', text='PRIVATE')])]
                                     for arm in ('head','base')}))
        rows = self.read('plan_replay', 'replay')
        self.assertEqual([r['case_id'] for r in rows], ['s', 's'])
        self.assertNotIn(b'PRIVATE', encode(rows))
        self.assertEqual(rows[0]['observations']['rounds'], 1)
        self.assertTrue(rows[0]['issues'])

    def test_debug_includes_non_selected_ledger_attempts(self) -> None:
        events = []
        for key in 'abcd':
            self.meta(key, scenario='debug', rep=1 if key == 'a' else 2, run_kind='completed' if key in 'ad' else 'harness-error')
            events.extend([dict(run_id=key, event='start', at=STAMP), dict(run_id=key, event='end', cost_usd=1)])
        (self.root/'ledger').write_bytes(b'\n'.join(map(encode, events)))
        fp = dict(inputs_sha256='i', brief_sha256='b', packet_sha256='p')
        save(self.root, 'results/scenario', dict(sha='b'*40, scenario='debug', delivery_version='1', reps=2,
             runs=[dict(run_id=key, rep=1 if key == 'a' else 2, passed=False, criteria={}, **fp) for key in 'ad']))
        for key in 'ad':
            save(self.root, f'results/{key}/judge.json', dict(cost_usd=0.25, **fp))
        rows = self.read('debug', 'results/scenario', ledger='ledger')
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(c['amount'] for r in rows for c in r['charges']), Decimal('4.5'))
        self.assertEqual(sum(r['execution_status']=='error' for r in rows), 2)

    def test_missing_retry_directory_uses_only_unambiguous_ledger_identity(self) -> None:
        events = []
        for i, prefix in enumerate(('unknown', 'debug__arm__r2', 'debug__arm__r2'), 1):
            run = f'{prefix}__20260101-00000{i}'
            events.extend([dict(run_id=run, event='start', at=STAMP),
                           dict(run_id=run, event='end', cost_usd=1)])
        (self.root/'ledger').write_bytes(b'\n'.join(map(encode, events)))
        run = events[-1]['run_id']
        (self.root/'results'/run).mkdir()
        self.meta(run, scenario='debug', rep=2, run_kind='completed')
        save(self.root, 'results/scenario', dict(sha='b'*40, scenario='debug', reps=[2], runs=[]))
        source = dict(adapter='debug', path='results/scenario', root='r', ledger='ledger', consent='local_only')
        bundle = dict(kind='bundle', schema_version=1, series=[dict(series_id='archive', sources=[source])])
        entry, = build_result(bundle, {'r': self.root}, None)['series']
        group = entry['variants']['b'*40]
        self.assertEqual(group['counts']['retries'], 1)
        self.assertEqual(group['counts']['unfinished_units'], 0)
        self.assertEqual(group['costs'][0]['per_unit']['value'], 2)
        self.assertEqual(entry['variants']['unassigned']['counts']['units'], 0)
        self.assertEqual(entry['totals'][0]['total'], 3)
        self.assertIn('debug.meta.json', [i.get('field') for i in entry['reasons']])

    def test_archived_points_use_selected_attempts_by_agent(self) -> None:
        data = [dict(agent=agent, selector='model', n=1, k=k, accepted=selected, points=points, cost_usd=1)
                for agent, k, selected, points in [('be',2,True,10),('fe',1,True,20),('be',1,False,4)]]
        (self.root/'attempts').write_bytes(b'\n'.join(map(encode, data)))
        source = dict(adapter='qa', path='attempts', root='r', consent='public')
        bundle = dict(kind='bundle', schema_version=1, series=[dict(series_id='qa', sources=[source])])
        entry, = build_result(bundle, {'r':self.root}, None)['series']
        variant = entry['variants']['model']
        self.assertEqual(variant['points']['be']['value'], 10)
        self.assertEqual(variant['points']['fe']['value'], 20)
        self.assertEqual(variant['counts']['successes'], 0)
        self.assertEqual(variant['costs'][0]['total'], 3)

    def test_qa_attempt_and_linked_native_pair(self) -> None:
        plan = freeze(*inputs(), STAMP)
        for arm, model in [('baseline','a'), ('candidate','b')]:
            row = dict(agent='be', selector=model, n=1, k=1, model_ok=True, resolved_model=model, points=16,
                       cost_usd=1, accepted=True, invalid=None, timeout=False, format_ok=True, disqualified=False)
            ref = save(self.root, arm+'.jsonl', row)
            record = trial(self.root, plan, arm)
            record['evidence']['execution'] = dict(ref, selector='line:1')
            link = save(self.root, arm, record)
            linked, = self.read('qa', ref['path'], attempt_ref=link)
            self.assertEqual(linked['attempt_id'], arm+'-1')
            self.assertEqual(linked['functional_outcome'], 'success')
            ref = save(self.root, arm+'.jsonl', dict(row, resolved_model='other'))
            record['evidence']['execution'] = dict(ref, selector='line:1')
            with self.assertRaisesRegex(Invalid, 'source_mismatch'):
                self.read('qa', ref['path'], attempt_ref=save(self.root, arm, record))
        save(self.root, 'invalid', dict(row, model_ok=False, invalid='model fallback to PRIVATE mid-run'))
        bad, = self.read('qa', 'invalid')
        self.assertEqual(bad['model_status'], 'substituted')
        self.assertNotIn(b'PRIVATE', encode(bad))
        self.assertIn('qa.wall_s', [i['field'] for i in bad['issues']])

    def test_bench_minutes_and_card_cost(self) -> None:
        (self.root/'csv').write_text('task,arm,rep,attempt,valid,cost_total_usd,wall_min,planted_found,accepted\n'
                                    'fixture,arm,1,1,True,0.07,1.5,2,False\n')
        for adapter in ('plan_bench', 'slow_bench'):
            row, = self.read(adapter, 'csv')
            self.assertEqual(row['wall_s'], 90)
            self.assertEqual(row['charges'][0]['amount'], Decimal('0.07'))
            self.assertTrue(row['issues'])
        save(self.root, 'plan_cost.json', [dict(card='a', plan={'cost':1}, impl={'cost':2}, raw_cost=9,
                                              dup_cost=6, review_wall_min=2)])
        save(self.root, 'timeline.json', [dict(card='a', wall_total_min=3), dict(card='b')])
        card, orphan = self.read('cards', '.')
        self.assertEqual(card['wall_s'], 180)
        self.assertEqual([c['amount'] for c in card['charges']], [3, Decimal('1.02')])
        self.assertTrue(orphan['issues'])

    def test_consent_before_path_resolution(self) -> None:
        with self.assertRaisesRegex(Invalid, 'consent_denied'):
            read_source(dict(adapter='qa', path='missing', root='r', consent='denied'), {})
