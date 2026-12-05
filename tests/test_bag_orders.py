"""分袋记法、来源见证约束求解与来源限额提货的回归用例。

覆盖题目给定的数值链：
* U 40 g + 其他 160 g 筛成 A/B/C/D 各 50 g；两张合称见证可入账；
* 再加 A+C=30、B+D=20 四张见证合在一起无解，且与称重不闭合的回执可区分；
* 12 g U 限额提货单：A 半袋最多 10 g；B 5 g 两种签法都受理；
* A 余袋复测后再交被挡（累计真实上界可达 20 g），账上只见 30 g 已交付、
  A 剩 25 g、B 剩 45 g；
* 独立上界签法下 B 半袋暂缓并说明缺可独立核验额度，且不记为超限已证实；
* 重送原车单只引用旧实绩，审计重放复原称量、领取与裁决。
"""
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from compost_ledger import audit, bagging, model
from compost_ledger.fixtures import Shift, amounts, run as run_fixture
from compost_ledger.store import Ledger


def four_bag_spec(source_key, witnesses, d_b=50):
    return dict(
        source=source_key,
        bags=[dict(id='A', witness='A袋三分量磅单', amounts=amounts(50, 0, 0)),
              dict(id='B', witness='B袋三分量磅单', amounts=amounts(50, 0, 0)),
              dict(id='C', witness='C袋三分量磅单', amounts=amounts(50, 0, 0)),
              dict(id='D', witness='D袋三分量磅单', amounts=amounts(d_b, 0, 0))],
        witnesses=witnesses)


def two_witnesses(s):
    return [dict(id=s.id('uw-ab'), witness='合称见证 A+B', bags=['A', 'B'], grams=20),
            dict(id=s.id('uw-bc'), witness='合称见证 B+C', bags=['B', 'C'], grams=20)]


class BagLedgerTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'bag.sqlite'
        with Ledger(self.path) as db:
            db.init()

    def open_db(self):
        return Ledger(self.path)

    def build_pile(self, db, name='case'):
        """U 来源 40 g 可降解干质 + 其他来源 160 g，合为一个待筛分堆。"""
        s = Shift(db, name)
        s.feed('U', 40, 0, '0.5', '0.01', 0)
        s.feed('O', 160, 0, '0.5', '0.01', 0)
        pile = s.id('pile')
        s.do('merge', 'blend charge', 1, 'restricted', id=pile,
             sources=[dict(id=s.id('U'), mass=40), dict(id=s.id('O'), mass=160)],
             position=s.id('bay'), witness='合堆实称')
        return s, pile, s.id('U-scale')

    def screen_canonical(self, db, name='case', at=10, witnesses=None, d_b=50):
        s, pile, source_u = self.build_pile(db, name)
        work = s.id('bag-work')
        spec = four_bag_spec(source_u, witnesses if witnesses is not None else two_witnesses(s), d_b)
        receipt = db.submit('product screen', dict(
            request_key=s.id('screen'), action_id=s.id('screen'), at=at,
            id=work, portion=pile, bagging=spec))
        self.assertEqual(receipt['decision'], 'accepted', receipt)
        lot = db.get('screening_lots', work)
        self.assertEqual(lot['status'], 'settled')
        return s, pile, source_u, work, lot

    def qualify(self, s, label, bag, generation, first, gap=60):
        return s.test(label, bag, generation, first, gap, '0.01', 'accepted')

    def truck_payload(self, s, label_at, at, bag, grams, order, use='A',
                      recipient='买方甲', witness=None):
        return dict(request_key=s.id(label_at), action_id=s.id(label_at), at=at,
                    portion=bag, use=use, recipient=recipient,
                    amounts=amounts(grams, 0, 0),
                    witness=witness or f'{bag}车出场磅单', order=order)

    # ------------------------------------------------------------------ screen

    def test_canonical_two_witnesses_settle_and_keep_relation(self):
        with self.open_db() as db:
            s, pile, source_u, work, lot = self.screen_canonical(db)
            self.assertEqual(lot['mode'], 'bags')
            self.assertTrue(lot['allocation']['feasible'])
            # 每个袋的 U 量在证据下仍可能是 0..20 g，而非同比摊出的 10 g。
            self.assertEqual(lot['allocation']['ranges']['A'],
                             {'min': Fraction(0), 'max': Fraction(20)})
            self.assertEqual(lot['allocation']['ranges']['D'],
                             {'min': Fraction(0), 'max': Fraction(20)})
            # 物化的袋份额是同比账面值（每袋 U b=10），台账明确保留为账面分量。
            for bag_id in ('A', 'B', 'C', 'D'):
                parts = db.get('portions', bag_id)['parts']
                self.assertEqual(model.totals(parts)['b'], 50)
                self.assertEqual(parts[source_u]['b'], 10)
                self.assertTrue(db.get('portions', bag_id).get('bag_mode'))
                self.assertEqual(db.get('portions', bag_id)['screen_work'], work)
            # 原堆已扣减为空，四个袋都可交验。
            self.assertEqual(model.totals(db.get('portions', pile)['parts']),
                             amounts(0, 0, 0))
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_four_conflicting_witnesses_conflict_code_distinct_and_no_effect(self):
        with self.open_db() as db:
            s, pile, source_u = self.build_pile(db, 'conflict')
            work = s.id('conflict-work')
            witnesses = two_witnesses(s) + [
                dict(id=s.id('uw-ac'), witness='合称见证 A+C', bags=['A', 'C'], grams=30),
                dict(id=s.id('uw-bd'), witness='合称见证 B+D', bags=['B', 'D'], grams=20)]
            spec = four_bag_spec(source_u, witnesses)
            receipt = db.submit('product screen', dict(
                request_key='conflict-screen', action_id='conflict-screen', at=10,
                id=work, portion=pile, bagging=spec))
            # 与称重不闭合同走 screen 争议通道，但理由码明确区分来源证据冲突。
            self.assertEqual(receipt['decision'], 'restricted')
            self.assertEqual(receipt['reasons'], ['BAG_WITNESS_CONFLICT'])
            lot = db.get('screening_lots', work)
            self.assertEqual(lot['status'], 'disputed')
            self.assertEqual(lot['reasons'], ['BAG_WITNESS_CONFLICT'])
            self.assertEqual(db.get('disputes', 'screen:conflict-screen')['status'],
                             'disputed')
            # 不得扣料或生成成品袋；原堆仅被争议锁定。
            source_pile = db.get('portions', pile)
            self.assertEqual(source_pile['locked'], work)
            self.assertEqual(model.totals(source_pile['parts'])['b'], 200)
            for bag_id in ('A', 'B', 'C', 'D'):
                self.assertIsNone(db.get('portions', bag_id, False))
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_conflict_can_be_corrected_to_settled(self):
        """冲突争议可用更正工次（去掉多余见证）闭合入账。"""
        with self.open_db() as db:
            s, pile, source_u = self.build_pile(db, 'conflict-fix')
            work = s.id('conflict-work')
            bad_witnesses = two_witnesses(s) + [
                dict(id=s.id('uw-ac'), witness='合称见证 A+C', bags=['A', 'C'], grams=30),
                dict(id=s.id('uw-bd'), witness='合称见证 B+D', bags=['B', 'D'], grams=20)]
            bad = db.submit('product screen', dict(
                request_key='conflict-bad', action_id='conflict-bad', at=10,
                id=work, portion=pile, bagging=four_bag_spec(source_u, bad_witnesses)))
            self.assertEqual(bad['reasons'], ['BAG_WITNESS_CONFLICT'])
            fixed = db.submit('product screen', dict(
                request_key='conflict-fixed', action_id='conflict-fixed', at=20,
                id=work, portion=pile, corrects='conflict-bad',
                bagging=four_bag_spec(source_u, two_witnesses(s))))
            self.assertEqual(fixed['decision'], 'accepted', fixed)
            self.assertEqual(db.get('screening_lots', work)['status'], 'settled')
            self.assertEqual(set(db.get('screening_lots', work)['destinations']),
                             {'A', 'B', 'C', 'D'})
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_weighing_non_closure_uses_imbalance_reason_and_can_correct(self):
        with self.open_db() as db:
            s, pile, source_u = self.build_pile(db, 'closure')
            work = s.id('closure-work')
            bad = four_bag_spec(source_u, two_witnesses(s), d_b=49)
            first = db.submit('product screen', dict(
                request_key='closure-bad', action_id='closure-bad', at=10,
                id=work, portion=pile, bagging=bad))
            self.assertEqual(first['decision'], 'restricted')
            self.assertEqual(first['reasons'], ['SCREEN_B_IMBALANCE'])
            self.assertNotIn('BAG_WITNESS_CONFLICT', first['reasons'])
            lot = db.get('screening_lots', work)
            self.assertEqual(lot['status'], 'disputed')
            self.assertEqual(db.get('disputes', 'screen:closure-bad')['status'], 'disputed')
            self.assertEqual(db.get('portions', pile)['locked'], work)
            for bag_id in ('A', 'B', 'C', 'D'):
                self.assertIsNone(db.get('portions', bag_id, False))
            # 闭合修正：D 回到 50 g，引用上次争议实作。
            fixed = four_bag_spec(source_u, two_witnesses(s), d_b=50)
            second = db.submit('product screen', dict(
                request_key='closure-fix', action_id='closure-fix', at=20,
                id=work, portion=pile, corrects='closure-bad', bagging=fixed))
            self.assertEqual(second['decision'], 'accepted', second)
            settled = db.get('screening_lots', work)
            self.assertEqual(settled['status'], 'settled')
            self.assertIsNone(db.get('portions', pile)['locked'])
            self.assertEqual(set(settled['destinations']), {'A', 'B', 'C', 'D'})
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_bag_notation_validation_codes(self):
        with self.open_db() as db:
            s, pile, source_u = self.build_pile(db, 'validate')
            base = four_bag_spec(source_u, two_witnesses(s))

            def submit(spec, label='bad-spec'):
                return db.submit('product screen', dict(
                    request_key=s.id(label), action_id=s.id(label), at=10,
                    id=s.id(label + '-work'), portion=pile, bagging=spec))

            one_bag = json.loads(json.dumps(base))
            one_bag['bags'] = one_bag['bags'][:1]
            self.assertEqual(submit(one_bag, 'one-bag')['reasons'], ['BAG_COUNT_RANGE'])

            seven_bags = json.loads(json.dumps(base))
            seven_bags['bags'] += [dict(id=f'E{i}', witness='e', amounts=amounts(1, 0, 0))
                                   for i in range(3)]
            self.assertEqual(submit(seven_bags, 'seven-bags')['reasons'], ['BAG_COUNT_RANGE'])

            unknown_member = json.loads(json.dumps(base))
            unknown_member['witnesses'][0]['bags'] = ['A', 'ZZ']
            self.assertEqual(submit(unknown_member, 'unknown-member')['reasons'],
                             ['BAG_WITNESS_BAG_UNKNOWN'])

            unknown_source = json.loads(json.dumps(base))
            unknown_source['source'] = 'NO-SUCH-SOURCE'
            self.assertEqual(submit(unknown_source, 'unknown-source')['reasons'],
                             ['UNKNOWN_BAG_SOURCE'])

            duplicate_id = json.loads(json.dumps(base))
            duplicate_id['bags'][1]['id'] = 'A'
            self.assertEqual(submit(duplicate_id, 'dup-id')['reasons'], ['BAG_ID_DUPLICATE'])

    # ---------------------------------------------------------------- dispatch

    def test_required_regression_b5_then_block_a_remainder(self):
        """题目最后一段的强制回归路径（两种签法在此路径结果相同）。"""
        with self.open_db() as db:
            s, pile, source_u, work, lot = self.screen_canonical(db, 'main')
            self.qualify(s, 'test-A', 'A', 1, 100)
            self.qualify(s, 'test-B', 'B', 1, 200)
            order = dict(id=s.id('U-order'), source=source_u, limit=12)

            first_payload = self.truck_payload(s, 'A-first', 300, 'A', 25, order)
            first = db.submit('product dispatch', first_payload)
            self.assertEqual(first['decision'], 'accepted', first)
            quota = first['changes']['quota']
            self.assertEqual(quota['truck'], {'min': Fraction(0), 'max': Fraction(10)})
            self.assertEqual(quota['cumulative'], {'min': Fraction(0), 'max': Fraction(10)})
            self.assertEqual(first['changes']['dispatch']['amounts'], amounts(25, 0, 0))
            self.assertEqual(first['changes']['dispatch']['witness_keys'],
                             [s.id('uw-ab'), s.id('uw-bc')])
            order_row = db.get('source_orders', s.id('U-order'))
            self.assertEqual(order_row['recipient'], '买方甲')
            self.assertEqual(order_row['source'], source_u)
            self.assertEqual(order_row['limit'], Fraction(12))
            self.assertEqual(order_row['policy'], 'joint')

            # 第二车从满袋 B 提 5 g：受理。
            b5_payload = self.truck_payload(s, 'B-five', 310, 'B', 5,
                                            dict(id=s.id('U-order')))
            b5 = db.submit('product dispatch', b5_payload)
            self.assertEqual(b5['decision'], 'accepted', b5)
            self.assertEqual(b5['changes']['quota']['truck']['max'], Fraction(2))
            self.assertEqual(b5['changes']['quota']['cumulative'],
                             {'min': Fraction(2), 'max': Fraction(10)})

            # 账上只见两车共 30 g 已交付；A、B 分别剩 25 g、45 g。
            dispatches = db.rows('product_dispatches')
            self.assertEqual(set(dispatches), {s.id('A-first'), s.id('B-five')})
            self.assertEqual(sum(row['amounts']['b'] for row in dispatches.values()), 30)
            self.assertEqual(model.totals(db.get('portions', 'A')['parts']),
                             amounts(25, 0, 0))
            self.assertEqual(model.totals(db.get('portions', 'B')['parts']),
                             amounts(45, 0, 0))
            self.assertEqual(len(db.get('source_orders', s.id('U-order'))['deliveries']), 2)

            # A 余袋做一次合格的当前世代（第 2 代）检测。
            self.qualify(s, 'retest-A', 'A', 2, 400)

            # 再申请把 A 剩下的 25 g 交给同一买方：挡下。
            block_payload = self.truck_payload(s, 'A-remainder', 500, 'A', 25,
                                               dict(id=s.id('U-order')))
            blocked = db.submit('product dispatch', block_payload)
            self.assertEqual(blocked['decision'], 'rejected')
            self.assertEqual(blocked['reasons'], ['SOURCE_LIMIT_NOT_PROVEN'])
            self.assertEqual(len(db.rows('product_dispatches')), 2)
            order_row = db.get('source_orders', s.id('U-order'))
            self.assertEqual(len(order_row['deliveries']), 2)
            # 暂缓/挡下没有被记成来源超限已证实：没有争议/违约记录，额度单原样。
            self.assertEqual(db.rows('disputes'), {})
            # 三车若合计交付的真实来源上界是 20 g（下界 2 g）。
            projection = bagging.evaluate_delivery(
                db.get('screening_lots', work), order_row['deliveries'], 'A', Fraction(1, 2))
            self.assertEqual(projection['cumulative'],
                             {'min': Fraction(2), 'max': Fraction(20)})
            # 重新检测没有重置提货单或原袋来源依据。
            self.assertEqual(db.get('source_orders', s.id('U-order'))['source'], source_u)
            self.assertEqual(db.get('screening_lots', work)['allocation']['ranges']['A'],
                             {'min': Fraction(0), 'max': Fraction(20)})
            self.assertEqual(audit.audit(db)['differences'], [])

            # 重送原车单：同请求键返回原回执；新请求键+同实作编号只引用旧实绩。
            same_key = db.submit('product dispatch', dict(first_payload))
            self.assertEqual(same_key, first)
            copy = db.submit('product dispatch',
                             dict(first_payload, request_key=s.id('A-first-copy')))
            self.assertEqual(copy['decision'], 'reference')
            self.assertEqual(copy['changes'], {'fact_seq': first['seq']})
            # 审计重放（含被挡请求与引用请求）能复原全部裁决。
            report = audit.audit(db)
            self.assertEqual(report['differences'], [])
            self.assertIn(s.id('U-order'), report['state']['source_orders'])
            self.assertEqual(report['state']['product_dispatches'][s.id('A-first')]
                             ['cumulative_u_bounds']['max'], Fraction(10))

    def test_joint_policy_b25_uses_aggregate_witness_to_release(self):
        """第一种签法：整张单每次重新核定，A+B 各半袋由合称见证钉死合计 10 g。"""
        with self.open_db() as db:
            s, _, source_u, work, lot = self.screen_canonical(db, 'joint')
            self.qualify(s, 'test-A', 'A', 1, 100)
            self.qualify(s, 'test-B', 'B', 1, 200)
            order = dict(id=s.id('U-order'), source=source_u, limit=12, policy='joint')
            first = db.submit('product dispatch',
                             self.truck_payload(s, 'A-first', 300, 'A', 25, order))
            self.assertEqual(first['decision'], 'accepted', first)
            second = db.submit('product dispatch',
                               self.truck_payload(s, 'B-second', 310, 'B', 25,
                                                  dict(id=s.id('U-order'))))
            self.assertEqual(second['decision'], 'accepted', second)
            bounds = second['changes']['quota']['cumulative']
            self.assertEqual(bounds, {'min': Fraction(10), 'max': Fraction(10)})
            self.assertEqual(model.totals(db.get('portions', 'A')['parts']),
                             amounts(25, 0, 0))
            self.assertEqual(model.totals(db.get('portions', 'B')['parts']),
                             amounts(25, 0, 0))
            # 无论签法，都能查到两车合计交付的真实来源上界（此处恰为 10 g）。
            order_row = db.get('source_orders', s.id('U-order'))
            projection = bagging.evaluate_delivery(
                lot, order_row['deliveries'], None)
            self.assertEqual(projection['cumulative']['max'], Fraction(10))
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_independent_policy_holds_b25_for_lack_of_verifiable_quota(self):
        """第二种签法：按车独立可证明上界占用额度；B 半袋应暂缓而非放行。"""
        with self.open_db() as db:
            s, _, source_u, work, lot = self.screen_canonical(db, 'indep')
            self.qualify(s, 'test-A', 'A', 1, 100)
            self.qualify(s, 'test-B', 'B', 1, 200)
            order = dict(id=s.id('U-order'), source=source_u, limit=12,
                         policy='independent')
            first = db.submit('product dispatch',
                             self.truck_payload(s, 'A-first', 300, 'A', 25, order))
            self.assertEqual(first['decision'], 'accepted', first)
            self.assertEqual(first['changes']['quota']['occupied_after'], Fraction(10))
            self.assertEqual(first['changes']['quota']['remaining'], Fraction(2))

            b25 = db.submit('product dispatch',
                             self.truck_payload(s, 'B-second', 310, 'B', 25,
                                                dict(id=s.id('U-order'))))
            self.assertEqual(b25['decision'], 'rejected')
            self.assertEqual(b25['reasons'], ['SOURCE_QUOTA_INDEPENDENT'])
            # 暂缓不得产生领取记录，也不得记成超限已证实。
            self.assertEqual(set(db.rows('product_dispatches')), {s.id('A-first')})
            order_row = db.get('source_orders', s.id('U-order'))
            self.assertEqual(len(order_row['deliveries']), 1)
            self.assertEqual(db.rows('disputes'), {})

            # 同一提交点改为 B 提 5 g：独立上界 2 g，恰好占用剩余 2 g，受理。
            b5 = db.submit('product dispatch',
                           self.truck_payload(s, 'B-five', 320, 'B', 5,
                                              dict(id=s.id('U-order'))))
            self.assertEqual(b5['decision'], 'accepted', b5)
            self.assertEqual(b5['changes']['quota']['occupied_after'], Fraction(12))
            self.assertEqual(b5['changes']['quota']['remaining'], Fraction(0))

            # A 余袋复测后申请整袋交出：独立额度已尽，挡下；联合上界同样达 20 g。
            self.qualify(s, 'retest-A', 'A', 2, 400)
            blocked = db.submit('product dispatch',
                                self.truck_payload(s, 'A-remainder', 500, 'A', 25,
                                                   dict(id=s.id('U-order'))))
            self.assertEqual(blocked['decision'], 'rejected')
            self.assertEqual(blocked['reasons'], ['SOURCE_QUOTA_INDEPENDENT'])
            self.assertEqual(len(db.rows('product_dispatches')), 2)
            self.assertEqual(model.totals(db.get('portions', 'A')['parts']),
                             amounts(25, 0, 0))
            self.assertEqual(model.totals(db.get('portions', 'B')['parts']),
                             amounts(45, 0, 0))
            # A25 + B25 若合计交付的真实来源上界仍是 10 g（证据本身不变）。
            projection = bagging.evaluate_delivery(
                lot, [order_row['deliveries'][0]], 'B', Fraction(1, 2))
            self.assertEqual(projection['cumulative']['max'], Fraction(10))
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_order_terms_fixed_and_bag_requires_order_entry(self):
        with self.open_db() as db:
            s, _, source_u, work, lot = self.screen_canonical(db, 'terms')
            self.qualify(s, 'test-A', 'A', 1, 100)
            self.qualify(s, 'test-B', 'B', 1, 200)
            order = dict(id=s.id('U-order'), source=source_u, limit=12)
            first = db.submit('product dispatch',
                             self.truck_payload(s, 'A-first', 300, 'A', 25, order))
            self.assertEqual(first['decision'], 'accepted', first)

            def attempt(label, **overrides):
                payload = self.truck_payload(s, label, 310, 'B', 5,
                                             dict(id=s.id('U-order')))
                payload.update(overrides)
                return db.submit('product dispatch', payload)

            self.assertEqual(attempt('wrong-buyer', recipient='买方乙')['reasons'],
                             ['ORDER_RECIPIENT_CONFLICT'])
            self.assertEqual(attempt('changed-limit', order=dict(
                id=s.id('U-order'), limit=999))['reasons'], ['ORDER_TERMS_CONFLICT'])
            self.assertEqual(attempt('changed-source', order=dict(
                id=s.id('U-order'), source='OTHER'))['reasons'], ['ORDER_TERMS_CONFLICT'])
            self.assertEqual(attempt('changed-policy', order=dict(
                id=s.id('U-order'), policy='independent'))['reasons'],
                ['ORDER_TERMS_CONFLICT'])
            unknown = db.submit('product dispatch',
                                self.truck_payload(s, 'unknown-order', 310, 'B', 5,
                                                    dict(id=s.id('missing-order'))))
            self.assertEqual(unknown['reasons'], ['ORDER_TERMS_REQUIRED'])
            # 分袋成品不走提货单入口一律拒绝；普通（未分袋）出场不受影响。
            plain = db.submit('product dispatch', dict(
                request_key=s.id('plain-bag'), action_id=s.id('plain-bag'), at=310,
                portion='B', use='A', recipient='买方甲', amounts=amounts(5, 0, 0),
                witness='普通磅单'))
            self.assertEqual(plain['reasons'], ['BAG_DISPATCH_REQUIRES_ORDER'])
            self.assertEqual(len(db.rows('product_dispatches')), 1)
            self.assertEqual(audit.audit(db)['differences'], [])

    def test_bag_fixture_runs_through_fixture_entry_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bag-fixture.sqlite'
            with Ledger(path) as db:
                db.init()
                report = run_fixture(db, 'bag')
                self.assertEqual(report['decision'], 'accepted')
                self.assertEqual(report['audit']['differences'], [])
                state = report['audit']['state']
                self.assertIn('bag:U-order', state['source_orders'])
                self.assertEqual(len(state['product_dispatches']), 2)


if __name__ == '__main__':
    unittest.main()
