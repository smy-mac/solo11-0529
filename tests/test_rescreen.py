import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from compost_ledger import audit, handling
from compost_ledger.model import mass, totals
from compost_ledger.store import Ledger


def vec(b, i=0, w=0):
    return dict(b=b, i=i, w=w)


def out(b, witness='分流称量', input_mass=100):
    return {'outputs': {'product': vec(b), 'return': vec(input_mass - b), 'loss': vec(0)},
            'uses': ['A', 'B'], 'witness': witness}


def zero_out(input_mass=100):
    return {'outputs': {'product': vec(0), 'return': vec(input_mass), 'loss': vec(0)},
            'uses': [], 'witness': '分流称量'}


class RescreenPlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'ledger.sqlite'
        with Ledger(self.path) as db:
            db.init()
            db.submit('product register', dict(
                request_key='open', action_id='open', at=0, id='pile', kind='pile',
                source='synthetic-100g', position='bay', amounts=vec(100),
                c='0.36', n='0.012', witness='开账称量'))

    def ledger(self):
        return Ledger(self.path)

    def plan_data(self, floor=40, plan_id='plan'):
        # Steady opening: 60 g A in every scenario, no further A on the 40 g overflow.
        steady = {grade: dict(first=out(60),
                              seconds={'coarse': zero_out(40), 'fine': zero_out(40)})
                  for grade in ('steady', 'trial')}
        trial = {}
        first = {'P': 20, 'Q': 20, 'R': 30}
        coarse = {'P': 70, 'Q': 20, 'R': 10}
        fine = {'P': 20, 'Q': 65, 'R': 50}
        for name in ('P', 'Q', 'R'):
            trial[name] = {}
            for grade, table in (('steady', steady),):
                trial[name][grade] = table[grade]
            overflow = 100 - first[name]
            trial[name]['trial'] = dict(
                first=out(first[name]),
                seconds={'coarse': out(coarse[name], input_mass=overflow),
                         'fine': out(fine[name], input_mass=overflow)})
        # A fourth trial where the pass-one product only earns B: it still unlocks
        # pass two as a valid verdict, but never counts toward A-class net yield.
        b_first = {'outputs': {'product': vec(20), 'return': vec(80), 'loss': vec(0)},
                   'uses': ['B'], 'witness': '分流称量'}
        trial['Bcase'] = {
            'steady': steady['steady'],
            'trial': dict(first=b_first,
                          seconds={'coarse': out(20, input_mass=80),
                                   'fine': out(65, input_mass=80)})}
        scenarios = [dict(name=name, passes=trial[name])
                     for name in ('P', 'Q', 'R', 'Bcase')]
        return dict(request_key='plan:' + plan_id, action_id='plan:' + plan_id, at=1,
                    id=plan_id, portion='pile', floor=floor, grades=['steady', 'trial'],
                    second_grades=['coarse', 'fine'],
                    scenarios=scenarios, witness='交班安排')

    def test_planning_evaluates_executable_arrangements(self):
        with self.ledger() as db:
            receipt = db.submit('product rescreen-plan', self.plan_data())
            self.assertEqual(receipt['decision'], 'accepted')
            plan = receipt['changes']['rescreen_plan']
            self.assertTrue(plan['signed'])
            # Default trade-off is maximin: the steady opening protects 60 g.
            self.assertEqual(plan['preferred_grade'], 'steady')
            steady = plan['arrangements']['steady']
            self.assertEqual(steady['guarantee'], 60)
            self.assertEqual(steady['best'], 60)
            chosen = plan['arrangements']['trial']
            # P and Q are indistinguishable after pass one, so they share one action.
            branches = {(b['observation']['product']['b'], tuple(b['observation']['uses']),
                         b['second_grade']) for b in chosen['actions']}
            self.assertEqual(branches, {
                (20, ('A', 'B'), 'coarse'), (30, ('A', 'B'), 'fine'),
                (20, ('B',), 'fine')})
            self.assertEqual(chosen['guarantee'], 40)
            self.assertEqual(chosen['best'], 90)
            self.assertEqual(plan['signable_grades'], ['steady', 'trial'])
            self.assertEqual(plan['best_guarantee'], 60)
            # Planning consumes nothing.
            self.assertEqual(mass(db.get('portions', 'pile')['parts']), 100)

    def test_floor_above_every_guarantee_signs_nothing_and_takes_no_material(self):
        with self.ledger() as db:
            receipt = db.submit('product rescreen-plan', self.plan_data(floor=61, plan_id='hopeless'))
            self.assertEqual(receipt['decision'], 'restricted')
            self.assertEqual(receipt['reasons'], ['RESCREEN_FLOOR_UNATTAINABLE'])
            self.assertEqual(receipt['changes']['rejection'],
                             dict(max_guarantee=Fraction(60), requested_floor=Fraction(61)))
            self.assertFalse(receipt['changes']['rescreen_plan']['signed'])
            self.assertEqual(db.rows('rescreen_plans'), {})
            self.assertEqual(mass(db.get('portions', 'pile')['parts']), 100)
            # Retrying the same request returns the same verdict, still no material moved.
            again = db.submit('product rescreen-plan', self.plan_data(floor=61, plan_id='hopeless'))
            self.assertEqual(again['reasons'], ['RESCREEN_FLOOR_UNATTAINABLE'])
            self.assertEqual(mass(db.get('portions', 'pile')['parts']), 100)

    def test_identical_pass_one_observations_cannot_be_split(self):
        # An arrangement that tried to send P to fine and Q to coarse would claim
        # 85 g+; the planner must keep them on the single observable branch.
        with self.ledger() as db:
            plan = db.submit('product rescreen-plan', self.plan_data())['changes']['rescreen_plan']
            trial = plan['arrangements']['trial']
            branch_20 = next(b for b in trial['actions']
                             if b['observation']['product']['b'] == 20)
            self.assertEqual(branch_20['scenarios'], ['P', 'Q'])
            self.assertEqual(branch_20['second_grade'], 'coarse')
            self.assertLessEqual(trial['guarantee'], 40)


class RescreenShiftTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'ledger.sqlite'
        with Ledger(self.path) as db:
            db.init()
            db.submit('product register', dict(
                request_key='open', action_id='open', at=0, id='pile', kind='pile',
                source='synthetic-100g', position='bay', amounts=vec(100),
                c='0.36', n='0.012', witness='开账称量'))
        RescreenPlanTests.plan_data(self, plan_id='plan')
        with self.ledger() as db:
            self.plan = db.submit('product rescreen-plan',
                                  RescreenPlanTests.plan_data(self, plan_id='plan'))['changes']['rescreen_plan']

    def ledger(self):
        return Ledger(self.path)

    def screen(self, db, grade, product_b, action='screen-1', at=2, expect='accepted', **extra):
        return db.submit('product screen', dict(
            request_key=action, action_id=action, at=at, id=action, portion='pile',
            plan='plan', grade=grade,
            outputs={'product': dict(vec(product_b), witness='成品秤'),
                     'return': dict(vec(100 - product_b), witness='返料秤'),
                     'loss': dict(vec(0), witness='落地秤')}, **extra))

    def test_walkthrough_q_branch_settles_forty_grams(self):
        with self.ledger() as db:
            # Pass one: 20 g product / 80 g overflow, weighing matches P and Q.
            first = self.screen(db, 'trial', 20)
            self.assertEqual(first['decision'], 'accepted')
            lot = first['changes']['screening']
            product, overflow = lot['destinations']['product'], lot['destinations']['return']
            self.assertEqual(mass(db.get('portions', overflow)['parts']), 80)
            self.assertIsNone(db.get('portions', product)['test'])

            # No second pass before a valid use ruling exists.
            blocked = db.submit('product rescreen', dict(
                request_key='early', action_id='early', at=3, id='rescreen-1',
                plan='plan', lot='screen-1', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(blocked['reasons'], ['RESCREEN_TEST_PENDING'])
            self.assertNotIn('plan', db.get('portions', overflow, False) or {})

            # A valid A-class report on the actual pass-one product unlocks pass two.
            test = self._test(db, 'test-1', product, 1, 100, '0.01')
            self.assertEqual(test['changes']['test']['rescreen'],
                             dict(plan='plan', lot='screen-1', grade='trial', pass_=1))
            self.assertEqual(test['changes']['test']['uses'], ['A', 'B'])

            # The fine grade is not the planned action for this observation.
            wrong_grade = db.submit('product rescreen', dict(
                request_key='wrong-grade', action_id='wrong-grade', at=200, id='rescreen-bad',
                plan='plan', lot='screen-1', grade='fine',
                outputs={'product': dict(vec(65), witness='成品秤'),
                         'return': dict(vec(15), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(wrong_grade['reasons'], ['RESCREEN_GRADE_NOT_PLANNED'])

            # Pass two consumes the whole 80 g; Q weighing yields 20 g new product.
            second = db.submit('product rescreen', dict(
                request_key='rescreen', action_id='rescreen', at=200, id='rescreen-1',
                plan='plan', lot='screen-1', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(second['decision'], 'accepted')
            row = second['changes']['rescreen']
            self.assertEqual(row['input'], vec(80))
            self.assertEqual(row['scenarios'], ['P', 'Q'])
            second_product = row['destinations']['product']
            self.assertEqual(mass(db.get('portions', overflow)['parts']), 60)

            # The same overflow cannot be claimed a second time.
            duplicate = db.submit('product rescreen', dict(
                request_key='again', action_id='again', at=201, id='rescreen-2',
                plan='plan', lot='screen-1', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(duplicate['reasons'], ['RESCREEN_ALREADY_TAKEN'])

            # Nor can the overflow be substituted through ordinary rework blending.
            swap = db.submit('blend charge', dict(
                request_key='swap', action_id='swap', at=202, id='new-blend',
                sources=[dict(id=overflow, mass=80)], position='other-bay', witness='调包'))
            self.assertEqual(swap['decision'], 'rejected')

            self._test(db, 'test-2', second_product, 1, 200, '0.01')
            status = db.submit('product rescreen-status',
                               dict(request_key='status', at=300, id='plan'))['changes']
            self.assertEqual(status['yield']['secured_a'], 40)
            self.assertEqual(status['yield']['pending'], 0)

            # Re-testing pass one afterwards cannot change the grade chosen or reopen.
            self._test(db, 'test-1b', product, 1, 300, '0.01')
            retry = db.submit('product rescreen', dict(
                request_key='retry', action_id='retry', at=400, id='rescreen-3',
                plan='plan', lot='screen-1', grade='fine',
                outputs={'product': dict(vec(65), witness='成品秤'),
                         'return': dict(vec(15), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(retry['reasons'], ['RESCREEN_ALREADY_TAKEN'])
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_b_only_report_unlocks_pass_two_but_counts_no_a(self):
        with self.ledger() as db:
            first = self.screen(db, 'trial', 20, action='screen-b')
            product = first['changes']['screening']['destinations']['product']
            self._test(db, 'b-test', product, 1, 100, '0.03')
            second = db.submit('product rescreen', dict(
                request_key='rescreen-b', action_id='rescreen-b', at=200, id='rescreen-b',
                plan='plan', lot='screen-b', grade='fine',
                outputs={'product': dict(vec(65), witness='成品秤'),
                         'return': dict(vec(15), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(second['decision'], 'accepted')
            second_product = second['changes']['rescreen']['destinations']['product']
            status_before = db.submit('product rescreen-status',
                                      dict(request_key='status-b0', at=201, id='plan'))['changes']
            self.assertEqual(status_before['yield']['b_only'], 20)
            self.assertEqual(status_before['yield']['pending'], 65)
            self.assertEqual(status_before['yield']['secured_a'], 0)
            self._test(db, 'b-test-2', second_product, 1, 200, '0.01')
            status = db.submit('product rescreen-status',
                               dict(request_key='status-b', at=300, id='plan'))['changes']
            self.assertEqual(status['yield']['secured_a'], 65)
            self.assertEqual(status['yield']['b_only'], 20)
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_withdrawn_or_invalid_report_does_not_unlock(self):
        with self.ledger() as db:
            first = self.screen(db, 'trial', 20, action='screen-w')
            product = first['changes']['screening']['destinations']['product']
            self._test(db, 'w-test', product, 1, 100, '0.01')
            withdrawal = db.submit('product withdraw-test', dict(
                request_key='withdraw', action_id='withdraw', at=170,
                evidence='w-test', witness='撤检签名'))
            self.assertEqual(withdrawal['decision'], 'accepted')
            blocked = db.submit('product rescreen', dict(
                request_key='blocked', action_id='blocked', at=200, id='rescreen-w',
                plan='plan', lot='screen-w', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(blocked['reasons'], ['RESCREEN_TEST_PENDING'])

    def test_unknown_weighing_is_disputed_and_creates_no_overflow(self):
        with self.ledger() as db:
            # A balanced weighing absent from the trial grid cannot be classified:
            # it is held as a dispute and creates no destinations or rescreen stock.
            unknown = self.screen(db, 'trial', 25, action='screen-x', expect='restricted')
            self.assertIn('RESCREEN_OUTCOME_UNKNOWN', unknown['reasons'])
            self.assertEqual(unknown['changes']['screening']['status'], 'disputed')
            self.assertNotIn('destinations', unknown['changes']['screening'])
            self.assertEqual(mass(db.get('portions', 'pile')['parts']), 100)
            early = db.submit('product rescreen', dict(
                request_key='early-x', action_id='early-x', at=3, id='rescreen-x',
                plan='plan', lot='screen-x', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(early['reasons'], ['SCREEN_PENDING'])

    def test_imbalanced_pass_one_blocks_any_rescreen_stock(self):
        with self.ledger() as db:
            disputed = db.submit('product screen', dict(
                request_key='screen-d', action_id='screen-d', at=2, id='screen-d',
                portion='pile', plan='plan', grade='trial',
                outputs={'product': dict(vec(19), witness='成品秤'),
                         'return': dict(vec(80), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(disputed['decision'], 'restricted')
            early = db.submit('product rescreen', dict(
                request_key='early-d', action_id='early-d', at=3, id='rescreen-d',
                plan='plan', lot='screen-d', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(early['reasons'], ['SCREEN_PENDING'])

    def test_steady_opening_has_no_second_pass(self):
        with self.ledger() as db:
            first = self.screen(db, 'steady', 60, action='screen-s')
            product = first['changes']['screening']['destinations']['product']
            self._test(db, 's-test', product, 1, 100, '0.01')
            stopped = db.submit('product rescreen', dict(
                request_key='no-second', action_id='no-second', at=200, id='rescreen-s',
                plan='plan', lot='screen-s', grade='coarse',
                outputs={'product': dict(vec(0), witness='成品秤'),
                         'return': dict(vec(40), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(stopped['reasons'], ['RESCREEN_NO_SECOND_PASS'])
            status = db.submit('product rescreen-status',
                               dict(request_key='status-s', at=201, id='plan'))['changes']
            self.assertEqual(status['yield']['secured_a'], 60)

    def test_deviating_second_weighing_keeps_facts_but_voids_commitment(self):
        with self.ledger() as db:
            first = self.screen(db, 'trial', 20)
            product = first['changes']['screening']['destinations']['product']
            self._test(db, 't1', product, 1, 100, '0.01')
            # Actual second weighing (30 g product) matches no trial prediction.
            second = db.submit('product rescreen', dict(
                request_key='off', action_id='off', at=200, id='rescreen-off',
                plan='plan', lot='screen-1', grade='coarse',
                outputs={'product': dict(vec(30), witness='成品秤'),
                         'return': dict(vec(50), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(second['decision'], 'restricted')
            self.assertIn('RESCREEN_COMMITMENT_UNVERIFIABLE', second['reasons'])
            # Achieved facts stay on the books and are still queryable.
            row = second['changes']['rescreen']
            self.assertEqual(row['status'], 'disputed')
            self.assertEqual(row['outputs']['product'], vec(30))
            report = audit.audit(db)
            self.assertEqual(report['differences'], [])
            self.assertIn('rescreen:off', report['disputes'])

    def test_ordinary_return_still_blends_and_plan_takes_no_quantity(self):
        with self.ledger() as db:
            # A plan registered on the pile does not reserve or move any mass.
            self.assertEqual(mass(db.get('portions', 'pile')['parts']), 100)
            # An ordinary, unplanned screen keeps the classic return flow.
            plain = db.submit('product screen', dict(
                request_key='plain', action_id='plain', at=2, id='plain-screen', portion='pile',
                outputs={'product': dict(vec(30), witness='成品秤'),
                         'return': dict(vec(70), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(plain['decision'], 'accepted')
            self.assertNotIn('plan', plain['changes']['screening'])
            returned = plain['changes']['screening']['destinations']['return']
            # The normal return can still join a fresh blend (ordinary rule intact).
            charge = db.submit('blend charge', dict(
                request_key='charge', action_id='charge', at=3, id='new-blend',
                sources=[dict(id=returned, mass=70)], position='other-bay', witness='返料实称'))
            self.assertIn(charge['decision'], ('accepted', 'restricted'))
            self.assertEqual(mass(db.get('portions', returned)['parts']), 0)

    def test_disputed_linked_pass_one_correction_then_rescreen(self):
        with self.ledger() as db:
            bad = self.screen(db, 'trial', 19, action='screen-c', expect='restricted')
            self.assertEqual(bad['changes']['screening']['status'], 'disputed')
            self.assertNotIn('destinations', bad['changes']['screening'])
            # While the dispute is open there is no claimable rescreen stock.
            early = db.submit('product rescreen', dict(
                request_key='early-c', action_id='early-c', at=3, id='rescreen-c',
                plan='plan', lot='screen-c', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(early['reasons'], ['SCREEN_PENDING'])
            # Close through the existing correction flow: same work id, new action
            # id and request key, corrects pointing at the disputed evidence.
            fixed = db.submit('product screen', dict(
                request_key='fix', action_id='fix-screen-c', at=4, id='screen-c', portion='pile',
                plan='plan', grade='trial', corrects='screen-c',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(80), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(fixed['decision'], 'accepted')
            product = fixed['changes']['screening']['destinations']['product']
            self._test(db, 'c-test', product,
                       db.get('portions', product)['generation'], 100, '0.01')
            done = db.submit('product rescreen', dict(
                request_key='done-c', action_id='done-c', at=200, id='rescreen-c',
                plan='plan', lot='screen-c', grade='coarse',
                outputs={'product': dict(vec(20), witness='成品秤'),
                         'return': dict(vec(60), witness='返料秤'),
                         'loss': dict(vec(0), witness='落地秤')}))
            self.assertEqual(done['decision'], 'accepted')
            self.assertEqual(audit.audit(db)['differences'], [])

    def _test(self, db, evidence, portion, generation, first, foreign, expect='accepted',
              witness='独立化验'):
        gap = 60
        result = db.submit('product test', dict(
            request_key=evidence, action_id=evidence, at=first + gap, id=evidence,
            portion=portion, generation=generation, observed=first + gap,
            witness=witness, respiration=2, foreign=foreign,
            observations=[dict(id=evidence + '-temp-0', observed=first, generation=generation,
                               temperature=21000, ambient=20000, witness='测温班'),
                          dict(id=evidence + '-temp-1', observed=first + gap,
                               generation=generation, temperature=21000, ambient=20000,
                               witness='测温班')]))
        self.assertEqual(result['decision'], expect)
        return result


if __name__ == '__main__':
    unittest.main()
