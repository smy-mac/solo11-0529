from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

from compost_ledger import aeration, audit, blend, fixtures, handling, maturity, model, store
from compost_ledger.__main__ import main
from compost_ledger.fixtures import Shift, amounts
from compost_ledger.store import Ledger


ROOT = Path(__file__).resolve().parents[1]


class LedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for module in (store, model, blend, aeration, handling, maturity, audit, fixtures):
            print(module.__file__, flush=True)
            assert Path(module.__file__).resolve().is_relative_to(ROOT / 'compost_ledger')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'ledger.sqlite'
        with Ledger(self.path) as db:
            db.init()

    def test_independent_shifts(self):
        for name in fixtures.FIXTURES:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                with Ledger(Path(directory) / 'isolated.sqlite') as db:
                    db.init()
                    self.assertEqual(fixtures.run(db, name)['audit']['differences'], [])

    def test_cli_and_repeatable_demo(self):
        def commands(*args):
            output = StringIO()
            with redirect_stdout(output):
                if args == ('--help',):
                    with self.assertRaises(SystemExit) as exited:
                        main(args)
                    self.assertEqual(exited.exception.code, 0)
                else:
                    self.assertEqual(main(args), 0)
            return output.getvalue()

        self.assertIn('fixture', commands('--help'))
        db_args = ('--db', str(self.path))
        self.assertEqual(json.loads(commands(*db_args, 'init'))['decision'], 'accepted')
        first = json.loads(commands(*db_args, 'demo'))
        self.assertEqual(first, json.loads(commands(*db_args, 'demo')))
        self.assertEqual(first['audit']['differences'], [])
        self.assertIn('linked:dispatch', first['audit']['state']['product_dispatches'])
        self.assertEqual(json.loads(commands(*db_args, 'audit', '--as-of', '1'))['seq'], 1)
        with Ledger(self.path) as db:
            db.db.execute("UPDATE portions SET data='{}' WHERE id='linked:blend'")
            self.assertTrue(any(d['id'] == 'linked:blend' for d in audit.audit(db)['differences']))

    def feed(self):
        with Ledger(self.path) as db:
            return Shift(db, 'case').feed('feed', 100, '0.5', '0.4', '0.01')

    def charge(self, key, source, action=None):
        return dict(request_key=key, action_id=action or key, at=1, id=key,
                    sources=[source], position='bay', witness='floor scale')

    def test_real_sqlite_competition(self):
        source = self.feed()
        barrier = threading.Barrier(2)

        def attempt(key):
            with Ledger(self.path) as db:
                barrier.wait(timeout=5)
                return db.submit('blend charge', self.charge(key, source))

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(attempt, ['first', 'second']))
        self.assertCountEqual([r['decision'] for r in outcomes], ['restricted', 'rejected'])
        with Ledger(self.path) as db:
            self.assertEqual(model.mass(db.get('portions', source['id'])['parts']), 0)
            self.assertEqual(len(db.rows('blend_batches')), 1)
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_storage_rollback_after_debit_and_before_receipt(self):
        source = self.feed()
        data = self.charge('retry', source)
        for stage in ('blend_batches', 'receipt'):
            def fault(table):
                if table == stage:
                    raise sqlite3.OperationalError('test interruption')

            with Ledger(self.path, fault) as db:
                self.assertEqual(db.submit('blend charge', data)['decision'], 'retry')
            with Ledger(self.path) as db:
                self.assertEqual(db.db.execute('SELECT key FROM requests').fetchall(), [('case:feed',)])
                self.assertEqual(db.rows('blend_batches'), {})
                self.assertEqual(model.mass(db.get('portions', source['id'])['parts']), 100)
        with Ledger(self.path) as db:
            receipt = db.submit('blend charge', data)
            self.assertEqual(receipt['decision'], 'restricted')
            self.assertEqual(receipt, db.submit('blend charge', dict(reversed(list(data.items())))))
            ref = db.submit('blend charge', dict(data, request_key='copy'))
            self.assertEqual(ref['changes'], {'fact_seq': receipt['seq']})
            self.assertEqual(db.submit('blend charge', dict(data, request_key='copy2', at=2))['reasons'],
                             ['ACTION_CONFLICT'])
            self.assertEqual(db.submit('blend charge', dict(data, at=2))['reasons'], ['REQUEST_CONFLICT'])
            rejected = self.charge('empty', source)
            reject = db.submit('blend charge', rejected)
            self.assertEqual(reject['reasons'], ['INSUFFICIENT_BALANCE'])
            self.assertEqual(reject, db.submit('blend charge', rejected))
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_precision_and_zero_nitrogen(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'mix')
            zero = s.feed('zero', 100, '0.5', '0.4', 0)
            plan = s.do('plan', 'blend plan', 1, 'restricted', id='plan', sources=[zero], volume=1)
            self.assertIsNone(plan['formula']['cn'])
            self.assertFalse(plan['approved'])
            for bad in (True, 1.5, '1e0', '0.0000000001', 10**12 + 1, float('nan')):
                result = db.submit('blend charge', self.charge(str(bad), dict(zero, mass=bad)))
                self.assertEqual(result['decision'], 'rejected')
            self.assertEqual(model.mass(db.get('portions', zero['id'])['parts']), 100)
            self.assertEqual(store.number('0.123456789'), Fraction(123456789, 10**9))

    def test_late_wrong_generation_and_water_reconciliation(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'bench')
            portion = 'load'
            s.tunnel('bay', load=dict(id=portion, source='opening', volume=2,
                     amounts=amounts(500, 200, 700), c='0.4', n='0.01', witness='opening'))
            s.authorize('first', portion, 1, 10)
            bad = s.settle('bad', 'first', 10, 20, 10, expect='restricted', oxygen_segment='wrong',
                           water_override={'returned': dict(mass=1, witness='scale', reservoir='missing')})
            self.assertIn('OXYGEN_WRONG_SEGMENT', bad['interval']['reasons'])
            self.assertEqual(model.totals(bad['portion']['parts']), amounts(500, 200, 700))
            s.do('late', 'tunnel observe', 11, 'restricted', id='late', segment=s.id('first'),
                 observed=9, oxygen={'fraction': '0.2', 'out': 5}, witness='independent')
            s.do('fix', 'tunnel reconcile-water', 11, segment=s.id('first'), witness='signed correction',
                 water={'added': dict(mass=0, witness='scale'), 'returned': dict(mass=0, witness='scale'),
                        'evaporated': dict(mass=10, witness='scale', reservoir='drain')})
            self.assertEqual(db.get('exhaust_water', 'drain')['balance'], 10)
            self.assertEqual(model.totals(db.get('portions', portion)['parts']), amounts(500, 200, 690))
            s.do('stale', 'tunnel observe', 11, 'restricted', id='stale', tunnel=s.id('tunnel'),
                 portion=portion, observed=11, generation=1, temperature=30000, witness='temp')
            self.assertIsNone(db.get('tunnels', s.id('tunnel'))['temperature'])
            self.assertEqual(audit.audit(db)['unknown']['degradation'], [s.id('first')])

    def test_missing_oxygen_witness_preserves_actual_settlement(self):
        for label, supplied in (
            ('omitted', {}), ('null', {'witness': None}),
            ('empty', {'witness': ''}), ('blank', {'witness': ' \t'}),
        ):
            with self.subTest(witness=label), Ledger(self.path) as db:
                s = Shift(db, label)
                portion, segment = s.id('load'), s.id('first')
                s.tunnel(s.id('bay'), load=dict(id=portion, source=s.id('opening'), volume=2,
                         amounts=amounts(600, 180, 700), c='0.36', n='0.012', witness='opening'))
                s.authorize('first', portion, 1, 10)
                evidence = dict(id=s.id('oxygen'), segment=segment, fraction='0.2', out=5,
                                observed=10, **supplied)
                reservoir = s.id('drain')
                settled = s.do('settle', 'tunnel settle', 10, 'restricted', segment=segment,
                               status='complete', air=100, energy=12, heat_loss=10, degraded=20,
                               witness='fan meter', oxygen=evidence,
                               water=dict(added=dict(mass=0, witness='scale'),
                                          returned=dict(mass=0, witness='scale'),
                                          evaporated=dict(mass=10, witness='scale', reservoir=reservoir)))
                interval = db.get('aeration_intervals', segment)
                self.assertEqual((interval['end'], interval['air'], interval['energy']), (10, 100, 12))
                self.assertEqual(interval['reasons'], ['OXYGEN_WITNESS_MISSING', 'TEMPERATURE_UNKNOWN'])
                self.assertEqual(interval['oxygen']['claim'], 20)
                self.assertIsNone(interval['oxygen']['confirmed'])
                self.assertIsNone(interval['oxygen']['supported_max'])
                self.assertIsNone(db.get('gas_entries', segment, False))
                dispute = db.get('disputes', 'oxygen:' + segment)
                self.assertEqual(dispute['reason'], 'OXYGEN_WITNESS_MISSING')
                reading = db.get('oxygen_readings', evidence['id'])
                self.assertFalse(reading['usable'])
                self.assertEqual({key: reading[key] for key in evidence}, evidence)
                self.assertEqual('witness' in reading, 'witness' in supplied)
                self.assertEqual(db.get('exhaust_water', reservoir)['balance'], 10)
                self.assertEqual(model.totals(db.get('portions', portion)['parts']), amounts(600, 180, 690))
                balance = db.get('heat_moisture_balances', segment)
                self.assertEqual(balance['latent'], 20)
                for field in ('release', 'net', 'delta', 'temperature'):
                    self.assertIsNone(balance[field])
                self.assertTrue(db.get('authorizations', segment)['settled'])
                self.assertIsNone(db.get('portions', portion)['occupied'])
                tunnel = db.get('tunnels', s.id('tunnel'))
                self.assertIsNone(tunnel['occupied'])
                self.assertEqual((tunnel['at'], tunnel['air'], tunnel['energy']), (10, 100, 12))

                s.survey('new-structure', portion, 2, 10)
                s.do('new-temperature', 'tunnel observe', 10, id=s.id('new-temperature'),
                     tunnel=s.id('tunnel'), portion=portion, observed=10, temperature=30000,
                     generation=settled['portion']['generation'], witness='temperature meter')
                s.authorize('no-recovery', portion, 10, 20, 'rejected')
                self.assertEqual(s.receipts['no-recovery']['reasons'], ['RECOVERY_REQUIRED'])
                s.authorize('recovery', portion, 10, 20, recovery=True)
                recovery = s.settle('new-settle', 'recovery', 20, 20)
                self.assertEqual(recovery['interval']['oxygen']['confirmed'], 20)
                self.assertEqual(model.totals(recovery['portion']['parts']), amounts(580, 180, 690))
                self.assertEqual(db.get('aeration_intervals', segment), interval)
                replay = audit.audit(db)
                self.assertEqual(replay['differences'], [])
                self.assertIn(segment, replay['unknown']['degradation'])

    def test_configuration_boundary(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'rules')
            s.tunnel('bay', load=dict(id='load', source='opening', volume=2,
                     amounts=amounts(500, 200, 700), c='0.4', n='0.01', witness='opening'))
            s.do('future', 'tunnel register', 1, id='next', effective=10, rules={'heat_rate': 4})
            s.authorize('across', 'load', 1, 11, 'rejected')
            s.authorize('aligned', 'load', 1, 10)
            result = s.settle('settled', 'aligned', 10, 20, 10)
            self.assertEqual(result['balance']['release'], 60)
            self.assertEqual(s.receipts['settled']['version'], 'default')
            s.authorize('outdated', 'load', 10, 11, 'rejected')
            s.survey('new', 'load', 2, 10)
            s.authorize('next-segment', 'load', 10, 11)

    def test_temperature_and_oxygen_limits_are_independent(self):
        for key, rules, out, expected in (
            ('low', {'temperature': [30000, 80000]}, 5, 'TEMPERATURE_LOW'),
            ('high', {'temperature': [0, 35000]}, 5, 'TEMPERATURE_HIGH'),
            ('residual', {}, 4, 'OXYGEN_RESIDUAL_LOW'),
            ('unknown', {}, None, 'OXYGEN_MISSING'),
        ):
            with self.subTest(key=key), Ledger(':memory:') as db:
                db.init()
                s = Shift(db, key)
                s.do('configuration', 'tunnel register', id='limits', rules=rules)
                s.tunnel('bay', load=dict(id='load', source='opening', volume=2,
                         amounts=amounts(500, 200, 700), c='0.4', n='0.01', witness='scale'))
                s.authorize('run', 'load', 1, 10)
                result = s.settle('fact', 'run', 10, 0 if key == 'low' else 20,
                                  out=out, expect='restricted')
                self.assertIn(expected, result['interval']['reasons'])
                if out is not None:
                    self.assertIsNotNone(result['interval']['oxygen']['confirmed'])

    def test_rework_transfers_balance_and_retest_does_not_reopen_stock(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'rework')
            s.do('opening', 'product register', id='product', kind='product', source='product-source',
                 position='storage', amounts=amounts(70, 90, 170), c='0.36', n='0.012', witness='scale')
            self.assertEqual(s.test('lab', 'product', 1, 0, 60, '0.031', 'restricted')['uses'], ['rework'])
            transfer = dict(portion='product', recipient='配料班', amounts=amounts(70, 90, 170), witness='交接')
            s.do('invalid', 'product dispatch', 60, 'rejected', use='B', **transfer)
            s.do('move', 'product dispatch', 60, use='rework', id='reuse', position='mixing', **transfer)
            self.assertEqual(model.totals(db.get('portions', 'reuse')['parts']), amounts(70, 90, 170))
            s.test('retest', 'product', 2, 61, 60, '0.01')
            self.assertEqual(db.get('portions', 'product')['parts'], {})
            s.do('still-empty', 'product dispatch', 121, 'rejected', use='A', **transfer)

    def test_approved_plan_does_not_release_different_actual_recipe(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'recipe')
            s.do('config', 'blend register', id='recipe-rules', rules={'water': ['0.4', '0.45']})
            wet = s.feed('wet', 100, '0.6', '0.4', '0.02')
            dry = s.feed('dry', 100, '0.2', '0.4', '0.02')
            plan = s.do('plan', 'blend plan', 1, id='plan', sources=[wet, dry], volume=1)
            self.assertTrue(plan['approved'])
            actual = s.do('actual', 'blend charge', 1, 'restricted', id='charge', sources=[wet], volume=1,
                          plan_id='plan', position='bay', witness='scale')
            self.assertFalse(actual['structure']['formula']['water_ok'])
            self.assertEqual(model.mass(db.get('portions', dry['id'])['parts']), 100)

    def test_treatment_gate_keeps_certificate_after_first_screen(self):
        """First screen consumes part of a treated heap; the remainder must still
        be openable on the same keyed certificate even though its generation moved."""
        with Ledger(self.path) as db:
            fixtures.treatment_fixture(Shift(db, 'treatment'))
            heap = db.get('portions', 'treatment:kept:load')
            self.assertEqual(heap['generation'], 5)
            lot = db.get('screening_lots', 'treatment:kept:screen-part')
            self.assertEqual(lot['epoch'], 0)
            self.assertEqual(lot['signature'], 'conditional')
            self.assertEqual(lot['certificates'], ['treatment:kept:cert'])
            again = db.get('screening_lots', 'treatment:kept:screen-again')
            self.assertEqual(again['signature'], 'inherited')
            self.assertEqual(again['certificates'], ['treatment:kept:cert'])
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_turn_reopens_both_fresh_piles(self):
        """A real turn leaves a remainder and a new pile; both need fresh evidence,
        while a planned turnaround stays inert."""
        with Ledger(self.path) as db:
            fixtures.treatment_fixture(Shift(db, 'treatment'))
            turned = db.get('portions', 'treatment:kept:turned')
            left = db.get('portions', 'treatment:kept:load')
            self.assertEqual((turned['heat_epoch'], left['heat_epoch']), (1, 1))
            self.assertEqual(turned['generation'], 1)
            self.assertEqual(left['generation'], 5)
            self.assertEqual(left['screened_epoch'], None)
            self.assertTrue(db.get('turning_plans', 'treatment:kept:planned', False))
            self.assertEqual(sorted(db.rows('turning_receipts')), ['treatment:kept:turn'])
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_treatment_conflict_and_cut_are_not_unconditional_passes(self):
        with Ledger(self.path) as db:
            fixture = fixtures.treatment_fixture(Shift(db, 'case'))
            self.assertEqual(min(item['longest'] for item in
                                 fixture['noping']['relations']), 2)
            self.assertEqual(fixture['cut']['relations'][1]['windows'], [[4, 7]])
            self.assertEqual(fixture['cut']['status'], 'insufficient')
            self.assertEqual(fixture['noping']['status'], 'insufficient')

    def test_conflicting_pings_yield_clock_conflict(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'conflict')
            s.do('rules', 'tunnel register', 0, id=s.id('rules'),
                  rules=dict(treatment_temperature=55000, treatment_seconds=2))
            s.tunnel('bay', 0, load=dict(id='load', source='opening', volume=2,
                     amounts=amounts(600, 180, 700), c='0.36', n='0.012',
                     witness='台架秤', treatment=True))
            s.authorize('run', 'load', 0, 8)
            s.settle('wind', 'run', 8, 20,
                     fragments=[dict(recorder='A', start=0, end=2, minimum=56000, witness='a'),
                                 dict(recorder='B', start=2, end=4, minimum=56000, witness='b')])
            pieces = [dict(fragment=s.id('run') + ':A', offsets=[0, 4]),
                      dict(fragment=s.id('run') + ':B', offsets=[0, 4])]
            result = s.do('conflict-cert', 'tunnel treat', 8, 'restricted', portion='load',
                          claim=dict(temperature=55000, seconds=2), fragments=pieces,
                          pings=[dict(readings=dict(A=0, B=1), witness='相互打点')],
                          witness='见证员')
            certificate = result['certificate']
            self.assertEqual(certificate['status'], 'conflict')
            self.assertEqual(certificate['relations'], [])
            self.assertEqual(s.receipts['conflict-cert']['reasons'], ['TREATMENT_CONFLICT'])

    def test_treatment_rule_and_boundaries(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'bounds')
            s.do('rules', 'tunnel register', 0, id=s.id('rules'),
                  rules=dict(treatment_temperature=55000, treatment_seconds=2))
            self.assertEqual(db.submit('tunnel treat', dict(
                request_key='bad-claim', at=0, portion='missing',
                claim=dict(temperature=50000, seconds=2), fragments=[], witness='x'))['reasons'],
                ['UNKNOWN_PORTIONS'])
            s.tunnel('bay', 0, load=dict(id='load', source='opening', volume=2,
                     amounts=amounts(600, 180, 700), c='0.36', n='0.012',
                     witness='台架秤', treatment=True))
            s.authorize('run', 'load', 0, 8)
            s.settle('wind', 'run', 8, 20,
                     fragments=[dict(recorder='A', start=0, end=2, minimum=56000, witness='a')])
            for label, offsets in (('three', [0, 1, 2]), ('four', [0, 1, 2, 3])):
                result = db.submit('tunnel treat', dict(
                    request_key=label, at=8, portion='load',
                    claim=dict(temperature=55000, seconds=2), witness='x',
                    fragments=[dict(fragment=s.id('run') + ':A', offsets=offsets)]))
                if label == 'three':
                    self.assertEqual(result['decision'], 'accepted')
                else:
                    self.assertEqual(result['reasons'], ['TOO_MANY_OFFSETS'])
            conflict = db.submit('tunnel treat', dict(
                request_key='wrong-rule', at=8, portion='load',
                claim=dict(temperature=50000, seconds=2), witness='x',
                fragments=[dict(fragment=s.id('run') + ':A', offsets=[0])]))
            self.assertEqual(conflict['reasons'], ['TREATMENT_RULE_MISMATCH'])
            self.assertEqual(db.submit('tunnel treat', dict(
                request_key='no-evidence', at=8, portion='load',
                claim=dict(temperature=55000, seconds=2), witness='x',
                fragments=[]))['reasons'], ['TREATMENT_EVIDENCE_MISSING'])

    def test_unscreened_treated_pile_is_refused_at_the_door(self):
        with Ledger(self.path) as db:
            s = Shift(db, 'door')
            s.tunnel('bay', 0, load=dict(id='load', source='opening', volume=2,
                     amounts=amounts(600, 180, 700), c='0.36', n='0.012',
                     witness='台架秤', treatment=True))
            result = s.do('screen', 'product screen', 1, 'rejected', id='work', portion='load',
                          input=amounts(100, 20, 100),
                          outputs={key: dict(value, witness='分流称量') for key, value in
                                   zip(('product', 'return', 'loss'),
                                       (amounts(100, 20, 100), amounts(0, 0, 0),
                                        amounts(0, 0, 0)))})
            self.assertEqual(result, {})
            self.assertEqual(db.get('portions', 'load')['locked'], None)
            self.assertEqual(db.get('portions', 'load')['generation'], 1)
            # A physical turn itself needs no interruption qualification; it is
            # allowed, but each resulting heap begins a fresh heat epoch and so
            # must earn treatment evidence of its own before being screened.
            moved = s.do('turn', 'product turn', 1, id='moved', portion='load',
                         position='new', amounts=amounts(100, 20, 100), witness='转运实称')
            self.assertEqual(moved['remainder']['heat_epoch'], 1)
            self.assertEqual(moved['portion']['heat_epoch'], 1)
            for label, portion in (('after-move', 'load'), ('new-pile', 'moved')):
                refused = s.do(label, 'product screen', 1, 'rejected', id=label,
                               portion=portion, input=amounts(10, 1, 10),
                               outputs={key: dict(value, witness='分流称量') for key, value in
                                        zip(('product', 'return', 'loss'),
                                            (amounts(10, 1, 10), amounts(0, 0, 0),
                                             amounts(0, 0, 0)))})
                self.assertEqual(refused, {})
                self.assertEqual(db.get('portions', portion)['generation'],
                                 1 if portion == 'moved' else 2)

