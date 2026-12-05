"""Repeatable SQLite acceptance for bucket-segregated condensate water.

Covers the two-bucket narrative from the shift handover spec:

* bucket-tagged exhaust water is stored separately from legacy pool accounts,
  mixed completely inside a bucket and drawn pro rata;
* ``blend charge`` accepts an exact condensate demand with <= 6 routes and
  per-source caps, solving the exact allocation and posting atomically;
* the stable default policy consumes mixed buckets first to preserve pure
  single-source bucket reserves;
* aeration return legs debit a named bucket by current composition, disputes
  the whole water group on shortage while keeping fan actuals, and the
  existing reconcile entry posts the corrected bucket leg exactly once;
* the continuation (return 4 g from 甲 after the 6/4 charge, rejected 1 g
  from empty 甲, idempotent resend, audit and as-of history) reconciles.
"""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
from pathlib import Path

from compost_ledger import audit, blend
from compost_ledger.__main__ import main
from compost_ledger.model import totals
from compost_ledger.store import Ledger

POOL = 'P'
JIA = '甲'
YI = '乙'


class BucketWorld:
    """Builds pool P with 甲 = 10 g pure U and 乙 = 10 g (U 5 / V 5)."""

    def __init__(self, path):
        self.path = Path(path)
        self.db = Ledger(self.path)
        self.db.init()
        self.closed = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.db.db.close()

    def submit(self, key, command, **data):
        data.setdefault('request_key', key)
        data.setdefault('action_id', key)
        return self.db.submit(command, data)

    def expect(self, key, command, decision, **data):
        receipt = self.submit(key, command, **data)
        if receipt['decision'] != decision:
            raise AssertionError((key, decision, receipt))
        return receipt

    @property
    def jia_key(self):
        return blend.water_account_key(POOL, JIA)

    @property
    def yi_key(self):
        return blend.water_account_key(POOL, YI)

    def oxygen(self, segment, observed=10):
        return dict(id=segment + '-oxygen', segment=segment, fraction='0.2', out=5,
                    observed=observed, witness='氧仪')

    def zero_water(self, evaporated=None, returned=None):
        return dict(
            added=dict(mass=0, witness='补水秤'),
            returned=returned or dict(mass=0, witness='回水秤'),
            evaporated=evaporated or dict(mass=0, witness='排湿秤'))

    def build(self):
        self.expect('u-feed', 'blend register', 'accepted', at=0, id='U-feed',
                    source='U', position='inbound', witness='scale', mass=150,
                    moisture='0.1', degradable=1, c='0.5', n='0.02')
        self.expect('v-feed', 'blend register', 'accepted', at=0, id='V-feed',
                    source='V', position='inbound', witness='scale', mass=50,
                    moisture='0.1', degradable=1, c='0.4', n='0.01')
        # 100 g of the 150 g U lot (135 b + 15 w) -> 90 b + 10 w: pure-U pile.
        self.expect('pile-u-charge', 'blend charge', 'accepted', at=1, id='pile-u',
                    sources=[dict(id='U-feed', mass=100)], position='pos-u',
                    witness='入堆实称', volume='2')
        # Remaining U lot is 50 g (45 b + 5 w); plus all 50 g V lot (45 b + 5 w).
        self.expect('mix-uv-charge', 'blend charge', 'accepted', at=1, id='mix-uv',
                    sources=[dict(id='U-feed', mass=50), dict(id='V-feed', mass=50)],
                    position='pos-mix', witness='入堆实称', volume='1')
        self.expect('t-u-reg', 'tunnel register', 'accepted', at=2, id='t-u',
                    position='pos-u', temperature=30000)
        self.expect('t-mix-reg', 'tunnel register', 'accepted', at=2, id='t-mix',
                    position='pos-mix', temperature=30000)
        self.expect('auth-u', 'tunnel authorize', 'accepted', at=2, id='auth-u',
                    tunnel='t-u', portion='pile-u', start=3, end=10, witness='巡检签名')
        self.expect('auth-mix', 'tunnel authorize', 'accepted', at=2, id='auth-mix',
                    tunnel='t-mix', portion='mix-uv', start=3, end=10, witness='巡检签名')
        self.expect('settle-jia', 'tunnel settle', 'accepted', at=10, segment='auth-u',
                    status='complete', air=100, energy=0, heat_loss=0, degraded=0,
                    witness='风机计量', oxygen=self.oxygen('auth-u'),
                    water=self.zero_water(evaporated=dict(
                        mass=10, witness='排湿秤', reservoir=POOL, bucket=JIA)))
        self.expect('settle-yi', 'tunnel settle', 'accepted', at=10, segment='auth-mix',
                    status='complete', air=100, energy=0, heat_loss=0, degraded=0,
                    witness='风机计量', oxygen=self.oxygen('auth-mix'),
                    water=self.zero_water(evaporated=dict(
                        mass=10, witness='排湿秤', reservoir=POOL, bucket=YI)))
        return self

    def route_jia(self):
        return dict(reservoir=POOL, bucket=JIA)

    def route_yi(self):
        return dict(reservoir=POOL, bucket=YI)

    def condensate_order(self, mass, routes, limits):
        return dict(mass=str(mass), routes=routes,
                    limits={source: str(cap) for source, cap in limits.items()})


class CondensateMathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.world = BucketWorld(self.path)
        self.addCleanup(self.world.close)
        self.world.build()
        self.db = self.world.db

    def test_buckets_are_separate_complete_mixing_accounts(self):
        jia = self.db.get('exhaust_water', self.world.jia_key)
        yi = self.db.get('exhaust_water', self.world.yi_key)
        self.assertEqual(jia['kind'], 'bucket')
        self.assertEqual((jia['pool'], jia['bucket']), (POOL, JIA))
        self.assertEqual(jia['balance'], Fraction(10))
        self.assertEqual({s: row['w'] for s, row in jia['parts'].items()},
                         {'U': Fraction(10)})
        self.assertEqual(yi['balance'], Fraction(10))
        self.assertEqual({s: row['w'] for s, row in yi['parts'].items()},
                         {'U': Fraction(5), 'V': Fraction(5)})
        # Bucket water never creates or merges into the legacy pool account.
        self.assertIsNone(self.db.get('exhaust_water', POOL, False))

    def test_yi_only_order_refused_even_though_pool_average_is_quarter_v(self):
        receipt = self.world.submit(
            'order-yi-only', 'blend charge', at=11, id='cart-yi-only', sources=[],
            position='cart-bay', witness='配料工单',
            condensate=self.world.condensate_order(10, [self.world.route_yi()], {'V': '2.5'}))
        self.assertEqual(receipt['decision'], 'rejected')
        self.assertEqual(receipt['reasons'], ['CONDENSATE_PLAN_INFEASIBLE'])
        # No half move: target batch absent and both buckets intact.
        self.assertIsNone(self.db.get('portions', 'cart-yi-only', False))
        self.assertEqual(self.db.get('exhaust_water', self.world.jia_key)['balance'],
                         Fraction(10))
        self.assertEqual(self.db.get('exhaust_water', self.world.yi_key)['balance'],
                         Fraction(10))
        self.assertEqual(audit.audit(self.db)['differences'], [])

    def test_bare_pool_name_cannot_draw_bucket_segregated_water(self):
        receipt = self.world.submit(
            'order-bare-pool', 'blend charge', at=11, id='cart-bare-pool', sources=[],
            position='cart-bay', witness='配料工单',
            condensate=self.world.condensate_order(1, [dict(reservoir=POOL)], {}))
        self.assertEqual(receipt['decision'], 'rejected')
        self.assertEqual(receipt['reasons'], ['UNKNOWN_EXHAUST_WATER'])
        self.assertIsNone(self.db.get('portions', 'cart-bare-pool', False))
        self.assertEqual(self.db.get('exhaust_water', self.world.jia_key)['balance'],
                         Fraction(10))

    def test_uv_caps_order_takes_jia_6_yi_4_and_posts_source_water(self):
        receipt = self.world.submit(
            'order-uv', 'blend charge', at=12, id='cart-uv', sources=[],
            position='cart-bay', witness='配料工单', volume='1',
            condensate=self.world.condensate_order(
                10, [self.world.route_jia(), self.world.route_yi()], {'U': 8, 'V': 2}))
        # Water-only batch has no dry matter, so the normal CN check is restricted;
        # the condensate posting itself is fully completed.
        self.assertEqual(receipt['decision'], 'restricted')
        self.assertIn('CN', receipt['reasons'])
        cond = receipt['changes']['condensate']
        takes = {route['bucket']: route['take'] for route in cond['routes']}
        self.assertEqual(takes, {JIA: Fraction(6), YI: Fraction(4)})
        self.assertEqual(cond['source_water'], {'U': Fraction(8), 'V': Fraction(2)})
        per_route = {route['bucket']: route['source_water'] for route in cond['routes']}
        self.assertEqual(per_route[JIA], {'U': Fraction(6)})
        self.assertEqual(per_route[YI], {'U': Fraction(2), 'V': Fraction(2)})
        # Bucket stocks after the actual investment.
        jia = self.db.get('exhaust_water', self.world.jia_key)
        yi = self.db.get('exhaust_water', self.world.yi_key)
        self.assertEqual(jia['balance'], Fraction(4))
        self.assertEqual(jia['parts']['U']['w'], Fraction(4))
        self.assertEqual(yi['balance'], Fraction(6))
        self.assertEqual({s: row['w'] for s, row in yi['parts'].items()},
                         {'U': Fraction(3), 'V': Fraction(3)})
        # Condensate water entered the mix batch composition and structure calc.
        batch = self.db.get('portions', 'cart-uv')
        self.assertEqual(batch['parts']['U']['w'], Fraction(8))
        self.assertEqual(batch['parts']['V']['w'], Fraction(2))
        structure = receipt['changes']['structure']
        self.assertEqual(structure['formula']['amounts']['w'], Fraction(10))
        self.assertEqual(structure['occupied_volume'], Fraction(1, 100))
        self.assertEqual(structure['porosity'], Fraction(99, 100))
        self.assertEqual(audit.audit(self.db)['differences'], [])

    def test_default_policy_takes_yi_5_then_jia_5_and_follows_up_v0(self):
        first = self.world.submit(
            'policy-order', 'blend charge', at=11, id='cart-policy', sources=[],
            position='cart-bay', witness='配料工单', volume='1',
            condensate=self.world.condensate_order(
                10, [self.world.route_jia(), self.world.route_yi()], {'V': '2.5'}))
        self.assertEqual(first['decision'], 'restricted')
        takes = {route['bucket']: route['take']
                 for route in first['changes']['condensate']['routes']}
        self.assertEqual(takes, {JIA: Fraction(5), YI: Fraction(5)})
        jia = self.db.get('exhaust_water', self.world.jia_key)
        yi = self.db.get('exhaust_water', self.world.yi_key)
        self.assertEqual((jia['balance'], jia['parts']['U']['w']),
                         (Fraction(5), Fraction(5)))
        self.assertEqual({s: row['w'] for s, row in yi['parts'].items()},
                         {'U': Fraction(5, 2), 'V': Fraction(5, 2)})
        # The next shift's 5 g / zero-V order is now feasible from the pure-U
        # 甲 reserve; draining 甲 first in the previous order would have failed.
        follow = self.world.submit(
            'follow-v0', 'blend charge', at=12, id='cart-follow', sources=[],
            position='cart-bay', witness='配料工单',
            condensate=self.world.condensate_order(
                5, [self.world.route_jia(), self.world.route_yi()], {'V': 0}))
        self.assertNotEqual(follow['decision'], 'rejected', follow)
        takes2 = {route['bucket']: route['take']
                  for route in follow['changes']['condensate']['routes']}
        self.assertEqual(takes2, {JIA: Fraction(5), YI: Fraction(0)})
        self.assertEqual(self.db.get('exhaust_water', self.world.jia_key)['balance'],
                         Fraction(0))
        self.assertEqual(audit.audit(self.db)['differences'], [])

    def test_alias_schema_is_accepted(self):
        order = blend.parse_condensate(dict(
            water=dict(grams=10, pools=[dict(pool=POOL, bucket=JIA),
                                        dict(pool=POOL, bucket=YI)],
                       caps={'U': 8, 'V': 2})))
        self.assertEqual(order['mass'], Fraction(10))
        self.assertEqual([r['bucket'] for r in order['routes']], [JIA, YI])
        self.assertEqual(order['limits'], {'U': Fraction(8), 'V': Fraction(2)})


class AllocationSolverTests(unittest.TestCase):
    @staticmethod
    def route(total, comp, pure=None):
        return {'total': Fraction(total),
                'comp': {source: Fraction(value) for source, value in comp.items()},
                'pure': (len(comp) == 1) if pure is None else pure}

    def test_canonical_and_edge_allocations(self):
        jia = self.route(10, {'U': 10})
        yi = self.route(10, {'U': 5, 'V': 5})
        self.assertEqual(blend.allocate_condensate([jia, yi], Fraction(10),
                                                   {'U': Fraction(8), 'V': Fraction(2)}),
                         [Fraction(6), Fraction(4)])
        self.assertEqual(blend.allocate_condensate([jia, yi], Fraction(10),
                                                   {'V': Fraction(5, 2)}),
                         [Fraction(5), Fraction(5)])
        self.assertIsNone(blend.allocate_condensate(
            [yi], Fraction(10), {'V': Fraction(5, 2)}))
        self.assertEqual(blend.allocate_condensate(
            [jia, yi], Fraction(5), {'V': Fraction(0)}),
            [Fraction(5), Fraction(0)])

    def test_six_routes_bound_and_total_shortage(self):
        routes = [self.route(1, {'U': 1}) for _ in range(6)]
        takes = blend.allocate_condensate(routes, Fraction(6), {})
        self.assertEqual(sum(takes, Fraction(0)), Fraction(6))
        self.assertTrue(all(0 <= x <= 1 for x in takes))
        self.assertIsNone(blend.allocate_condensate(routes, Fraction(7), {}))

    def test_partial_draw_keeps_bucket_composition(self):
        # A 4 g draw from 乙 must be exactly U 2 / V 2 regardless of the solver.
        yi = self.route(10, {'U': 5, 'V': 5})
        takes = blend.allocate_condensate([yi], Fraction(4), {})
        self.assertEqual(takes, [Fraction(4)])
        drawn_u = yi['comp']['U'] * takes[0] / yi['total']
        drawn_v = yi['comp']['V'] * takes[0] / yi['total']
        self.assertEqual((drawn_u, drawn_v), (Fraction(2), Fraction(2)))


class ContinuationAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.world = BucketWorld(self.path)
        self.addCleanup(self.world.close)
        self.world.build()

    def test_return_from_jia_resend_asof_and_audit(self):
        w = self.world
        db = w.db
        first_data = dict(
            request_key='order-first', action_id='order-first', at=12, id='cart-first',
            sources=[], position='cart-bay', witness='配料工单', volume='1',
            condensate=dict(mass=10,
                            routes=[w.route_jia(), w.route_yi()],
                            limits={'U': 8, 'V': 2}))
        first = db.submit('blend charge', first_data)
        self.assertEqual(first['decision'], 'restricted', first)
        self.assertEqual(first['changes']['condensate']['routes'][0]['take'], Fraction(6))
        seq_first = first['seq']
        self.assertEqual(db.get('exhaust_water', w.jia_key)['balance'], Fraction(4))

        # Reopen the books for the next shift.
        w.close()
        w = BucketWorld(self.path)
        self.addCleanup(w.close)
        db = w.db

        # Another authorised wind segment returns 4 g named from bucket 甲.
        w.expect('t-ret-reg', 'tunnel register', 'accepted', at=20, id='t-ret',
                 position='pos-ret', temperature=30000,
                 load=dict(id='bench-ret', source='RET', volume=2,
                           amounts=dict(b=90, i=0, w=10), c='0.5', n='0.02',
                           witness='台架秤'))
        w.expect('auth-ret', 'tunnel authorize', 'accepted', at=21, id='auth-ret',
                 tunnel='t-ret', portion='bench-ret', start=21, end=30, witness='巡检')
        returned = w.submit(
            'ret-jia-4', 'tunnel settle', at=30, segment='auth-ret', status='complete',
            air=100, energy=12, heat_loss=10, degraded=0, witness='风机计量',
            oxygen=w.oxygen('auth-ret', 30),
            water=w.zero_water(returned=dict(mass=4, witness='回水秤',
                                             reservoir=POOL, bucket=JIA)))
        self.assertEqual(returned['decision'], 'accepted', returned)
        self.assertTrue(returned['changes']['balance']['water']['posted'])

        # 甲 is empty; 乙 still holds 6 g, U/V 3 each.
        self.assertEqual(db.get('exhaust_water', w.jia_key)['balance'], Fraction(0))
        yi = db.get('exhaust_water', w.yi_key)
        self.assertEqual(yi['balance'], Fraction(6))
        self.assertEqual({s: row['w'] for s, row in yi['parts'].items()},
                         {'U': Fraction(3), 'V': Fraction(3)})
        # The returned water entered the return segment's portion under source U.
        ret_parts = db.get('portions', 'bench-ret')['parts']
        self.assertEqual(ret_parts['U']['w'], Fraction(4))
        self.assertEqual(ret_parts['RET']['w'], Fraction(10))
        interval = db.get('aeration_intervals', 'auth-ret')
        self.assertEqual(interval['air'], 100)
        self.assertEqual(interval['energy'], 12)
        self.assertTrue(interval['settled'])
        balance_row = db.get('heat_moisture_balances', 'auth-ret')
        self.assertEqual(balance_row['water']['evidence']['returned']['bucket'], JIA)
        self.assertTrue(balance_row['water']['posted'])

        # The cart naming only empty 甲 for 1 g is refused with no partial move.
        after = db.submit('blend charge', dict(
            request_key='order-after', action_id='order-after', at=31, id='cart-after',
            sources=[], position='cart-bay', witness='配料工单',
            condensate=dict(mass=1, routes=[w.route_jia()])))
        self.assertEqual(after['decision'], 'rejected')
        self.assertEqual(after['reasons'], ['CONDENSATE_PLAN_INFEASIBLE'])
        self.assertIsNone(db.get('portions', 'cart-after', False))
        self.assertEqual(db.get('exhaust_water', w.jia_key)['balance'], Fraction(0))
        self.assertEqual(db.get('exhaust_water', w.yi_key)['balance'], Fraction(6))

        # Resending the original actual charge returns its receipt; the return
        # debit must not make the 6/4 allocation re-execute.
        resend = db.submit('blend charge', first_data)
        self.assertEqual(resend, first)
        self.assertEqual(resend['seq'], seq_first)
        self.assertEqual(db.get('exhaust_water', w.jia_key)['balance'], Fraction(0))
        self.assertEqual(db.get('exhaust_water', w.yi_key)['balance'], Fraction(6))

        # Queries line up across bucket stock, mix batch and return segment.
        batch = db.get('portions', 'cart-first')
        self.assertEqual(batch['parts']['U']['w'] + batch['parts']['V']['w'], Fraction(10))
        self.assertEqual(db.get('aeration_intervals', 'auth-ret')['id'], 'auth-ret')

        # Audit replays everything and proves no source water appeared from nothing.
        report = audit.audit(db)
        self.assertEqual(report['differences'], [])
        self.assertEqual(report['accounting']['unexplained'],
                         {'b': Fraction(0), 'i': Fraction(0), 'w': Fraction(0)})

        # At the commit point of the first charge, 甲 still had its 4 g remainder.
        as_of = audit.audit(db, as_of=seq_first)
        self.assertEqual(as_of['differences'], [])
        jia_then = as_of['state']['exhaust_water'][w.jia_key]
        yi_then = as_of['state']['exhaust_water'][w.yi_key]
        self.assertEqual(jia_then['balance'], Fraction(4))
        self.assertEqual(yi_then['balance'], Fraction(6))
        self.assertEqual(as_of['state']['portions']['cart-first']['parts']['U']['w'],
                         Fraction(8))


class WaterLegDisputeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.world = BucketWorld(self.path)
        self.addCleanup(self.world.close)
        self.world.build()
        self.db = self.world.db

    def fresh_return_tunnel(self, tunnel, portion, source, at_reg, at_auth, end):
        self.world.expect(tunnel + '-reg', 'tunnel register', 'accepted', at=at_reg,
                          id=tunnel, position='pos-' + tunnel, temperature=30000,
                          load=dict(id=portion, source=source, volume=2,
                                    amounts=dict(b=90, i=0, w=10), c='0.5', n='0.02',
                                    witness='台架秤'))
        self.world.expect(tunnel + '-auth', 'tunnel authorize', 'accepted',
                          at=at_auth, id=tunnel + '-auth', tunnel=tunnel, portion=portion,
                          start=at_auth, end=end, witness='巡检')

    def test_suspended_evaporated_bucket_leg_reconciles_once_to_actual_bucket(self):
        self.fresh_return_tunnel('t-rec', 'bench-rec', 'R', 20, 21, 30)
        bad = self.world.submit(
            's-rec-bad', 'tunnel settle', at=30, segment='t-rec-auth', status='complete',
            air=100, energy=5, heat_loss=0, degraded=0, witness='风机计量',
            oxygen=self.world.oxygen('t-rec-auth', 30),
            water=self.world.zero_water(evaporated=dict(
                mass=10, witness='', reservoir=POOL, bucket='丙')))
        self.assertEqual(bad['decision'], 'restricted')
        self.assertIn('WATER_DISPUTED', bad['reasons'])
        interval = self.db.get('aeration_intervals', 't-rec-auth')
        self.assertTrue(interval['settled'])
        self.assertEqual(interval['air'], 100)
        self.assertIsNone(self.db.get('exhaust_water', blend.water_account_key(POOL, '丙'),
                                      False))
        self.assertEqual(totals(self.db.get('portions', 'bench-rec')['parts'])['w'],
                         Fraction(10))
        self.assertEqual(self.db.get('portions', 'bench-rec')['water_pending'],
                         't-rec-auth')
        dispute = self.db.get('disputes', f"water:t-rec-auth:{bad['seq']}")
        self.assertFalse(dispute['posted'])

        fixed = self.world.submit(
            'rec-bucket', 'tunnel reconcile-water', at=31, segment='t-rec-auth',
            witness='补证签名',
            water=dict(evaporated=dict(mass=10, witness='补证排湿秤',
                                       reservoir=POOL, bucket='丙')))
        self.assertEqual(fixed['decision'], 'accepted', fixed)
        bucket_c = self.db.get('exhaust_water', blend.water_account_key(POOL, '丙'))
        self.assertEqual(bucket_c['balance'], Fraction(10))
        self.assertEqual(bucket_c['parts']['R']['w'], Fraction(10))
        self.assertEqual(totals(self.db.get('portions', 'bench-rec')['parts'])['w'],
                         Fraction(0))
        self.assertIsNone(self.db.get('portions', 'bench-rec')['water_pending'])

        again = self.world.submit(
            'rec-again', 'tunnel reconcile-water', at=32, segment='t-rec-auth',
            witness='二次补证',
            water=dict(evaporated=dict(mass=1, witness='再补', reservoir=POOL, bucket='丙')))
        self.assertEqual(again['decision'], 'rejected')
        self.assertEqual(again['reasons'], ['NO_PENDING_WATER'])
        self.assertEqual(self.db.get('exhaust_water',
                                     blend.water_account_key(POOL, '丙'))['balance'],
                         Fraction(10))
        self.assertEqual(audit.audit(self.db)['differences'], [])

    def test_short_bucket_return_disputes_whole_group_then_reconciles(self):
        self.fresh_return_tunnel('t-short', 'bench-short', 'S', 32, 33, 40)
        bad = self.world.submit(
            's-short', 'tunnel settle', at=40, segment='t-short-auth', status='complete',
            air=123, energy=7, heat_loss=1, degraded=0, witness='风机计量',
            oxygen=self.world.oxygen('t-short-auth', 40),
            water=self.world.zero_water(returned=dict(
                mass=11, witness='回水秤', reservoir=POOL, bucket=JIA)))
        self.assertEqual(bad['decision'], 'restricted')
        self.assertIn('WATER_DISPUTED', bad['reasons'])
        # Fan actuals are preserved and the segment is closed.
        interval = self.db.get('aeration_intervals', 't-short-auth')
        self.assertEqual((interval['air'], interval['energy'], interval['settled']),
                         (123, 7, True))
        # Whole water group withheld: 甲 untouched and the bench keeps its water.
        self.assertEqual(self.db.get('exhaust_water', self.world.jia_key)['balance'],
                         Fraction(10))
        self.assertEqual(totals(self.db.get('portions', 'bench-short')['parts'])['w'],
                         Fraction(10))
        self.assertEqual(self.db.get('portions', 'bench-short')['water_pending'],
                         't-short-auth')

        fixed = self.world.submit(
            'rec-short', 'tunnel reconcile-water', at=41, segment='t-short-auth',
            witness='补证签名',
            water=dict(returned=dict(mass=4, witness='补证回水秤',
                                     reservoir=POOL, bucket=JIA)))
        self.assertEqual(fixed['decision'], 'accepted', fixed)
        self.assertEqual(self.db.get('exhaust_water', self.world.jia_key)['balance'],
                         Fraction(6))
        parts = self.db.get('portions', 'bench-short')['parts']
        self.assertEqual(parts['S']['w'], Fraction(10))
        self.assertEqual(parts['U']['w'], Fraction(4))
        self.assertEqual(audit.audit(self.db)['differences'], [])


class CliAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.path = self.directory / 'ledger.sqlite'
        world = BucketWorld(self.path)
        self.addCleanup(world.close)
        world.build()
        world.close()  # let the CLI open its own connection

    def test_cli_charge_from_json_file_with_unicode_buckets(self):
        order_file = self.directory / 'order.json'
        order = dict(
            request_key='cli-order', action_id='cli-order', at=12, id='cart-cli',
            sources=[], position='cart-bay', witness='配料工单', volume='1',
            condensate=dict(mass=10,
                            routes=[dict(reservoir=POOL, bucket=JIA),
                                    dict(reservoir=POOL, bucket=YI)],
                            limits={'U': '8', 'V': '2'}))
        order_file.write_text(json.dumps(order, ensure_ascii=False), encoding='utf-8')
        output = StringIO()
        with redirect_stdout(output):
            code = main(['--db', str(self.path), 'blend', 'charge', '--file',
                         str(order_file)])
        self.assertEqual(code, 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt['decision'], 'restricted')
        takes = {route['bucket']: route['take']
                 for route in receipt['changes']['condensate']['routes']}
        self.assertEqual(takes[JIA], {'numerator': 6, 'denominator': 1})
        self.assertEqual(takes[YI], {'numerator': 4, 'denominator': 1})
        with Ledger(self.path) as db:
            self.assertEqual(db.get('exhaust_water',
                                    blend.water_account_key(POOL, JIA))['balance'],
                             Fraction(4))
            self.assertEqual(audit.audit(db)['differences'], [])


if __name__ == '__main__':
    unittest.main()
