"""Offline synthetic shifts, submitted through the same transaction API as the CLI."""
from fractions import Fraction

from .audit import audit
from .model import totals
from . import baskets


def amounts(b, i, w):
    return dict(b=b, i=i, w=w)


class Shift:
    def __init__(self, ledger, name):
        self.ledger = ledger
        self.name = name
        self.receipts = {}

    def id(self, suffix):
        return f'{self.name}:{suffix}'

    def do(self, label, command, at=0, expect='accepted', **data):
        key = self.id(label)
        result = self.ledger.submit(command, dict(request_key=key, action_id=key, at=at, **data))
        if result['decision'] != expect:
            raise AssertionError((key, expect, result))
        self.receipts[label] = result
        return result['changes']

    def feed(self, name, weight, moisture, c, n, at=0):
        self.do(name, 'blend register', at, id=self.id(name), source=self.id(name + '-scale'),
                mass=weight, moisture=moisture, degradable=1, c=c, n=n,
                position=self.id('inbound'), witness='进料称量')
        return dict(id=self.id(name), mass=weight)

    def survey(self, label, portion, volume, at, expect='accepted'):
        return self.do(label, 'blend survey', at, expect, id=self.id(label), portion=portion,
                       volume=volume, witness='断面实测')['structure']

    def tunnel(self, position, at=0, load=None):
        return self.do('tunnel', 'tunnel register', at, id=self.id('tunnel'), position=position,
                       temperature=30000, **({'load': load} if load else {}))

    def authorize(self, name, portion, start, end, expect='accepted', recovery=False,
                  tunnel=None):
        self.do(name, 'tunnel authorize', start, expect, id=self.id(name),
                tunnel=tunnel or self.id('tunnel'),
                portion=portion, start=start, end=end, witness='巡检签名', recovery=recovery)

    def settle(self, label, segment, end, degraded, evaporated=0, out=5, expect='accepted',
               status='complete', oxygen_segment=None, water_override=None):
        water = dict(added=dict(mass=0, witness='补水秤'), returned=dict(mass=0, witness='回水秤'),
                     evaporated=dict(mass=evaporated, witness='排湿秤', reservoir=self.id('condensate')))
        if water_override:
            water.update(water_override)
        return self.do(label, 'tunnel settle', end, expect, segment=self.id(segment), status=status,
                       air=100, energy=12, heat_loss=10, degraded=degraded, witness='风机计量',
                       water=water, oxygen=dict(id=self.id(label + '-oxygen'),
                       segment=self.id(oxygen_segment or segment), fraction='0.2', out=out,
                       observed=end, witness='氧仪'))

    def screen(self, name, portion, at, product, returned, loss, expect='accepted', **extra):
        return self.do(name, 'product screen', at, expect, id=self.id('screen'), portion=portion,
                       outputs={kind: dict(value, witness='分流称量') for kind, value in
                                zip(('product', 'return', 'loss'), (product, returned, loss))},
                       loss_reason='落地收集实称', **extra)['screening']

    def test(self, label, product, generation, first, gap, foreign, expect='accepted'):
        return self.do(label, 'product test', first + gap, expect, id=self.id(label), portion=product,
                       generation=generation, observed=first + gap, witness='独立化验', respiration=2,
                       foreign=foreign, observations=[dict(id=self.id(f'{label}-temp-{i}'), observed=at,
                       generation=generation, temperature=21000, ambient=20000, witness='测温班')
                       for i, at in enumerate((first, first + gap))])['test']


def blend_fixture(s):
    a = s.feed('A', 1000, '0.6', '0.5', '0.02')
    b = s.feed('B', 500, '0.2', '0.4', '0.01')
    green = s.feed('green', 200, 0, '0.36', '0.012')
    pile = s.id('blend')
    s.do('plan', 'blend plan', 1, 'restricted', id=s.id('plan'), sources=[a, b], volume='1.8')
    mix = s.do('charge', 'blend charge', 1, 'restricted', id=pile, sources=[a, b],
               position=s.id('bay'), witness='入堆实称', volume='1.8', plan_id=s.id('plan'))['structure']
    assert mix['formula']['water_rate'] == Fraction(7, 15)
    assert mix['formula']['cn'] == 30 and mix['porosity'] == Fraction(1, 6)
    s.tunnel(s.id('bay'))
    s.authorize('blocked', pile, 2, 3, 'rejected')
    assert s.survey('edge', pile, 2, 2)['porosity'] == Fraction(1, 4)
    s.do('supplement', 'blend charge', 3, 'restricted', id=pile, sources=[dict(green, mass=100)],
         position=s.id('bay'), witness='补料实称')
    assert s.survey('after-add', pile, '2.4', 3)['porosity'] == Fraction(1, 3)
    assert totals(s.ledger.get('feed_lots', green['id'])['parts'])['b'] == 100


def tunnel_fixture(s):
    portion = s.id('load')
    s.tunnel(s.id('bay'), load=dict(id=portion, source=s.id('opening'), volume=2,
             amounts=amounts(600, 180, 700), c='0.36', n='0.012', witness='台架秤'))
    s.authorize('first', portion, 1, 10)
    first = s.settle('first-fact', 'first', 10, 20, 10)
    assert first['balance']['net'] == 30 and first['balance']['delta'] == 10000
    s.survey('after-first', portion, 2, 10)
    s.authorize('second', portion, 10, 30)
    second = s.settle('stop', 'second', 20, 31, 5, status='interrupted', expect='restricted')
    assert second['interval']['oxygen']['confirmed'] is None and second['balance']['temperature'] is None
    assert totals(second['portion']['parts']) == amounts(580, 180, 685)
    s.survey('after-stop', portion, 2, 20)
    s.authorize('blocked', portion, 20, 30, 'rejected')
    s.do('new-temperature', 'tunnel observe', 21, id=s.id('new-temperature'), tunnel=s.id('tunnel'),
         portion=portion, generation=3, observed=21, temperature=40000, witness='现场复测')
    s.authorize('recovery', portion, 21, 30, recovery=True)
    recovered = s.settle('recovered', 'recovery', 30, 10)
    assert totals(recovered['portion']['parts']) == amounts(570, 180, 685)
    s.screen('screen', portion, 30, amounts(500, 80, 495), amounts(70, 90, 170), amounts(0, 10, 20))
    assert s.ledger.get('exhaust_water', s.id('condensate'))['balance'] == 15
    assert s.ledger.get('tunnels', s.id('tunnel'))['energy'] == 36


def fixed_screen(s):
    pile, turned = s.id('pile'), s.id('turned')
    s.do('opening', 'product register', id=pile, kind='pile', source=s.id('opening'),
         position=s.id('old'), amounts=amounts(610, 180, 700), c='0.36', n='0.012', witness='开账称量')
    move = s.do('turn', 'product turn', 1, id=turned, portion=pile, position=s.id('new'),
                amounts=amounts(600, 180, 690), witness='转运实称')
    assert totals(move['remainder']['parts']) == amounts(10, 0, 10)
    product, returned, loss = amounts(520, 80, 500), amounts(70, 90, 170), amounts(10, 10, 20)
    first = s.screen('wrong-water', turned, 2, dict(product, w=499), returned, loss, 'restricted')
    assert first['status'] == 'disputed'
    s.screen('wrong-dry', turned, 2, dict(product, b=519), returned, loss, 'restricted',
             corrects=s.id('wrong-water'))
    s.screen('wrong-components', turned, 2, dict(product, b=519, i=81), returned, loss, 'restricted',
             corrects=s.id('wrong-dry'))
    return s.screen('fixed', turned, 2, product, returned, loss, corrects=s.id('wrong-components'))


def product_fixture(s):
    screen = fixed_screen(s)
    product = screen['destinations']['product']
    assert 'TEMPERATURE_SPACING' in s.test('too-close', product, 1, 2, 59, '0.01', 'restricted')['reasons']
    # The observation at second 61 remains valid. Measure again far enough from it.
    s.do('temp-121', 'product observe', 121, id=s.id('temp-121'), portion=product, generation=1,
         observed=121, temperature=19000, ambient=20000, witness='测温班')
    s.do('B-only', 'product test', 121, id=s.id('B-only'), portion=product, generation=1,
         observed=121, respiration=2, foreign='0.03', witness='另一化验员')
    shipment = dict(portion=product, amounts=amounts(52, 8, 50), witness='出场磅单', recipient='合成受领方')
    s.do('wrong-use', 'product dispatch', 121, 'rejected', use='A', **shipment)
    s.do('dispatch', 'product dispatch', 121, use='B', **shipment)
    withdrawn = s.do('withdraw', 'product withdraw-test', 121, evidence=s.id('B-only'), witness='撤检签名')
    assert withdrawn['withdrawal']['frozen'] == amounts(468, 72, 450)
    assert withdrawn['withdrawal']['delivered'][s.id('dispatch')]['amounts'] == amounts(52, 8, 50)
    assert s.test('retest', product, 2, 122, 60, '0.01')['uses'] == ['A', 'B']
    assert totals(s.ledger.get('portions', product)['parts']) == amounts(468, 72, 450)


def return_fixture(s):
    returned = fixed_screen(s)['destinations']['return']
    pile = s.id('new-blend')
    source = dict(id=returned, mass=330)
    s.do('return-plan', 'blend plan', 3, id=s.id('return-plan'), sources=[source], volume='0.5')
    s.do('overdraw', 'blend charge', 3, 'rejected', id=pile, position=s.id('bay'),
         sources=[dict(source, mass=331)], witness='返料实称')
    batch = s.do('return-charge', 'blend charge', 3, 'restricted', id=pile, position=s.id('bay'),
                 sources=[source], witness='返料实称')['portion']
    assert totals(batch['parts']) == amounts(70, 90, 170) and batch['parts'][s.id('opening')]['i'] == 90
    s.tunnel(s.id('bay'))
    s.authorize('no-survey', pile, 3, 4, 'rejected')
    s.survey('return-survey', pile, '0.5', 3)
    s.authorize('return-run', pile, 3, 4)
    result = s.settle('return-fact', 'return-run', 4, 71, out=5, expect='restricted')
    assert result['interval']['oxygen']['stock_max'] == 70
    assert 'DEGRADATION_STOCK' in result['interval']['reasons']


def linked_fixture(s):
    at = 1000
    s.do('rules', 'blend register', at, id=s.id('rules'), rules=dict(water=['0.4', '0.45'],
         cn=[25, 35], volume=['1.5', 3]))
    a = s.feed('A', 1000, '0.6', '0.5', '0.02', at)
    b = s.feed('B', 500, '0.2', '0.4', '0.01', at)
    g = s.feed('green', 200, 0, '0.36', '0.012', at)
    pile, turned = s.id('blend'), s.id('turned')
    initial = s.do('charge', 'blend charge', at, 'restricted', id=pile, sources=[a, b],
                   position=s.id('mixing'), witness='入堆实称', volume='1.8')['structure']
    assert initial['porosity'] == Fraction(1, 6) and not initial['formula']['water_ok']
    green = dict(g, mass=100)
    s.do('requested-add', 'blend plan', at, 'restricted', id=s.id('requested-add'),
         sources=[green], volume='2.4')
    s.do('turn-plan', 'product turn', at, id=turned, portion=pile, position=s.id('bay'),
         amounts=amounts(800, 0, 700), witness='翻堆计划', plan=True)
    s.tunnel(s.id('bay'), at)
    s.authorize('planned-only', turned, at, at + 1, 'rejected')
    s.do('supplement', 'blend charge', at, 'restricted', id=pile, sources=[green],
         position=s.id('mixing'), witness='补料实称')
    s.do('turn', 'product turn', at, id=turned, portion=pile, position=s.id('bay'),
         amounts=amounts(900, 0, 700), witness='翻堆实称')
    structure = s.survey('released', turned, '2.4', at)
    assert structure['porosity'] == Fraction(1, 3) and structure['formula']['water_rate'] == Fraction(7, 16)
    assert structure['formula']['cn'] == 30
    s.authorize('run', turned, at, at + 10)
    s.settle('wind', 'run', at + 10, 20, 10)
    screen = s.screen('screen', turned, at + 10, amounts(700, 0, 525), amounts(160, 0, 145), amounts(20, 0, 20))
    product = screen['destinations']['product']
    s.test('lab', product, 1, at + 10, 60, '0.01')
    s.do('dispatch', 'product dispatch', at + 70, portion=product, use='A', recipient='合成试用方',
         amounts=amounts(28, 0, 21), witness='成品出场磅单')


def _replay_copy(ledger, cutoff=None):
    """An independent in-memory ledger rebuilt by replaying accepted facts.

    ``cutoff`` restricts the replay to requests at or before that sequence, so a
    negative probe sees exactly the state the fixture had reached at that point
    even when the ledger already carries later fixtures from a repeated demo.
    """
    import json
    from .store import Ledger
    copy = Ledger(':memory:')
    copy.init()
    query = 'SELECT command,body FROM requests'
    params = ()
    if cutoff is not None:
        query += ' WHERE seq<=?'
        params = (cutoff,)
    query += ' ORDER BY seq'
    for command, body in ledger.db.execute(query, params).fetchall():
        copy.submit(command, json.loads(body))
    return copy


def basket_fixture(s):
    """Four rigid baskets: move B and authorize it, then move A and re-adjudicate."""
    at = 5000
    # The synthetic piles are pure water skeletons; allow any water rate so the
    # volume/porosity evidence is what gets adjudicated (zero nitrogen is
    # treated as no C/N ratio for rigid-basket piles).  The late effective point
    # keeps the configuration history valid when this fixture runs in `demo`.
    s.do('rules', 'blend register', at, id=s.id('rules'), effective=at,
         rules=dict(water=[0, 1]))
    pile, moved_b, moved_a = s.id('pile'), s.id('pile-b'), s.id('pile-a')
    basket_ids = [s.id(name) for name in ('A', 'B', 'C', 'D')]
    basket_rows = [dict(id=basket_id, mass=amounts(0, 0, 3000), volume=[3, 6],
                        witness='筐体实称') for basket_id in basket_ids]
    s.do('opening', 'product register', at, id=pile, kind='pile', source=s.id('single-source'),
         position=s.id('bay-1'), amounts=amounts(0, 0, 12000), c=0, n=0,
         witness='开账称量', basket_group=s.id('group'), baskets=basket_rows)
    readings = [
        dict(id=s.id('read-all'), baskets=basket_ids, volume=17, witness='整堆实测'),
        dict(id=s.id('read-ab'), baskets=basket_ids[0:2], volume=9, witness='A+B 实测'),
        dict(id=s.id('read-bc'), baskets=basket_ids[1:3], volume=9, witness='B+C 实测'),
        dict(id=s.id('read-ac'), baskets=[basket_ids[0], basket_ids[2]], volume=7,
             witness='A+C 实测'),
    ]
    # The four-basket pile at 17 L clears the 1/4 porosity floor (16 L); the
    # readings fully determine each basket volume through the LP system.
    survey = s.do('survey', 'blend survey', at, id=s.id('survey'),
                  portion=pile, readings=readings, witness='结构读数登记')
    assert survey['basket_structure']['reasons'] == []
    # Whole-basket move of B: the scale ticket must equal B's exact mass vector.
    turn_b = s.do('move-b', 'product turn', at + 1, id=moved_b, portion=pile,
                  position=s.id('bay-2'), amounts=amounts(0, 0, 3000),
                  baskets=[s.id('B')], witness='整筐转运')
    assert turn_b['turn']['moved_mass'] == amounts(0, 0, 3000)
    assert totals(turn_b['remainder']['parts']) == amounts(0, 0, 9000)
    assert totals(turn_b['portion']['parts']) == amounts(0, 0, 3000)
    s.do('tunnel-b', 'tunnel register', at + 1, id=s.id('tunnel-b'),
         position=s.id('bay-2'), temperature=30000)
    s.authorize('run-b', moved_b, at + 2, at + 10, tunnel=s.id('tunnel-b'))
    evidence_b = s.ledger.get('authorizations', s.id('run-b'))['basket_evidence']
    assert (evidence_b['volume_envelope']['minimum'] ==
            evidence_b['volume_envelope']['maximum'] == Fraction(11, 2))
    # read-ac never names B, so only the three readings touching B support it.
    assert evidence_b['readings'] == [s.id(name) for name in
                                      ('read-ab', 'read-all', 'read-bc')]
    # A failed attempt one gram short changes neither pile nor basket
    # ownership.  Rejected requests do not become replayable facts, so these
    # negative probes run against an isolated copy rebuilt only through the
    # basket move just accepted (located by its request key), which is the
    # correct state whether this is a first run or an idempotent replay.
    cutoff = s.ledger.db.execute(
        'SELECT seq FROM requests WHERE key=?', (s.id('move-b'),)).fetchone()[0]
    probe = _replay_copy(s.ledger, cutoff)
    short = probe.submit('product turn', dict(
        request_key=s.id('move-a-short'), action_id=s.id('move-a-short'), at=at + 2,
        id=s.id('pile-a-bad'), portion=pile, position=s.id('bay-3'),
        amounts=amounts(0, 0, 2999), baskets=[s.id('A')], witness='短斤尝试'))
    assert short['decision'] == 'rejected' and short['reasons'] == ['BASKET_MOVE_MASS']
    # Re-moving B, which already left the original pile, is likewise rejected.
    gone = probe.submit('product turn', dict(
        request_key=s.id('move-b-again'), action_id=s.id('move-b-again'), at=at + 2,
        id=s.id('pile-b-bad'), portion=pile, position=s.id('bay-3'),
        amounts=amounts(0, 0, 3000), baskets=[s.id('B')], witness='离场筐尝试'))
    assert gone['decision'] == 'rejected' and gone['reasons'] == ['BASKET_NOT_AT_PILE']
    # Both rejected probes left every material balance and basket ownership
    # unchanged inside the isolated copy; the replayable ledger is never
    # touched, so a repeated demo reaches the same decisions by reference.
    assert probe.get('baskets', s.id('A'))['portion'] == pile
    assert probe.get('baskets', s.id('B'))['portion'] == moved_b
    assert totals(probe.get('portions', pile)['parts']) == amounts(0, 0, 9000)
    # Actually move A to its own wind tunnel.
    turn_a = s.do('move-a', 'product turn', at + 3, id=moved_a, portion=pile,
                  position=s.id('bay-3'), amounts=amounts(0, 0, 3000),
                  baskets=[s.id('A')], witness='整筐转运')
    assert totals(turn_a['remainder']['parts']) == amounts(0, 0, 6000)
    s.do('tunnel-a', 'tunnel register', at + 3, id=s.id('tunnel-a'),
         position=s.id('bay-3'), temperature=30000)
    s.authorize('run-a-blocked', moved_a, at + 4, at + 10, 'rejected',
                  tunnel=s.id('tunnel-a'))
    assert s.receipts['run-a-blocked']['reasons'] == ['BASKET_STRUCTURE_LIMIT']
    group_a = baskets.group_of(s.ledger, s.ledger.get('portions', moved_a))
    span_a = baskets.envelope(s.ledger, group_a['baskets'])
    assert span_a['minimum'] == span_a['maximum'] == Fraction(7, 2)
    # C and D stay in place with 8 L combined, exactly on the porosity floor.
    s.do('tunnel-cd', 'tunnel register', at + 3, id=s.id('tunnel-cd'),
         position=s.id('bay-1'), temperature=30000)
    s.authorize('run-cd', pile, at + 4, at + 10, tunnel=s.id('tunnel-cd'))
    evidence_cd = s.ledger.get('authorizations', s.id('run-cd'))['basket_evidence']
    assert evidence_cd['volume_envelope']['minimum'] == Fraction(8)
    # B's earlier authorization stays on the books unchanged.
    assert s.ledger.get('authorizations', s.id('run-b'))['basket_evidence'] == evidence_b
    return dict(span_a=span_a, evidence_b=evidence_b, evidence_cd=evidence_cd)


def measure_fixture(s):
    """One measurement station: side test versus joint fixture plans."""
    at = 200
    left_pile, right_pile = s.id('left-pile'), s.id('right-pile')
    left_basket, right_basket = s.id('L'), s.id('R')
    for pile_id, basket_id, position in (
            (left_pile, left_basket, s.id('left-bay')),
            (right_pile, right_basket, s.id('right-bay'))):
        s.do('opening-' + basket_id, 'product register', at, id=pile_id, kind='pile',
             source=s.id('source-' + basket_id), position=position,
             amounts=amounts(0, 0, 3000), c='0.36', n='0.012', witness='开账称量',
             basket_group=s.id('group-' + basket_id),
             baskets=[dict(id=basket_id, mass=amounts(0, 0, 3000), volume=[3, 6],
                           witness='筐体实称')])
    # With only the shared total and per-basket [3, 6] bounds, each side could
    # still be below 4 L, so the survey is restricted pending a measurement.
    s.do('total', 'blend survey', at, 'restricted', id=s.id('total-survey'),
         portion=left_pile,
         readings=[dict(id=s.id('read-lr'), baskets=[left_basket, right_basket],
                        volume=9, witness='两筐合计实测')], witness='跨堆读数')
    sides = [dict(portion=left_pile, baskets=[left_basket]),
             dict(portion=right_pile, baskets=[right_basket])]
    plan = s.do('plan-side', 'product measure-plan', at, id=s.id('measure-side'),
                sides=sides, threshold=4, policy='at_least_one', witness='复测派单')
    assert plan['measure_task']['recommended'] == dict(
        kind='side', side=left_pile, baskets=[left_basket])
    joint_plan = s.do('plan-joint', 'product measure-plan', at, id=s.id('measure-joint'),
                      sides=sides, threshold=4, policy='both', witness='复测派单')
    assert joint_plan['measure_task']['recommended']['kind'] == 'joint'
    return dict(plan=plan['measure_task'], joint_plan=joint_plan['measure_task'],
                sides=sides)


def measure_returns_fixture(s, scenario):
    """Redeem the actual returns; scenario is 'pass' or 'split'."""
    measure_fixture(s)
    left_basket, right_basket = s.id('L'), s.id('R')
    left_pile, right_pile = s.id('left-pile'), s.id('right-pile')
    at = 201
    if scenario == 'pass':
        side_pass = s.do('side-pass', 'product measure', at, id=s.id('measure-side'),
                         measurement=dict(kind='side', baskets=[left_basket], reached=True),
                         witness='左侧达标回报')
        # L >= 4 clears the left pile; R is still only bounded to [3, 5] and
        # cannot be confirmed from this side reading alone.
        assert [item['portion'] for item in side_pass['confirmations']
                if item['decision'] == 'confirmed'] == [left_pile]
        assert any(item['portion'] == right_pile and item['decision'] == 'not_confirmed'
                   for item in side_pass['confirmations'])
        joint_pass = s.do('joint-pass', 'product measure', at, id=s.id('measure-joint'),
                          measurement=dict(kind='joint',
                                           baskets=[left_basket, right_basket],
                                           reached=True), witness='联检阳性回报')
        assert {item['portion'] for item in joint_pass['confirmations']} == {
            left_pile, right_pile}
        return side_pass, joint_pass
    side_fail = s.do('side-fail', 'product measure', at, id=s.id('measure-side'),
                     measurement=dict(kind='side', baskets=[left_basket], reached=False),
                     witness='左侧不足回报')
    # L <= 4 leaves a possible 3 L volume (left not confirmed) while R is forced
    # into [5, 6], so only the right pile is confirmed.
    assert [item['portion'] for item in side_fail['confirmations']
            if item['decision'] == 'confirmed'] == [right_pile]
    assert any(item['portion'] == left_pile and item['decision'] == 'not_confirmed'
               for item in side_fail['confirmations'])
    joint_negative = s.do('joint-negative', 'product measure', at, 'restricted',
                          id=s.id('measure-joint'), measurement=dict(
                              kind='joint', baskets=[left_basket, right_basket],
                              reached=False), witness='联检阴性回报')
    assert joint_negative['measure_task']['opened'] == []
    assert all(item['decision'] == 'not_confirmed'
               for item in joint_negative['confirmations'])
    return side_fail, joint_negative


FIXTURES = {'blend': blend_fixture, 'tunnel': tunnel_fixture, 'product': product_fixture,
            'return': return_fixture, 'linked': linked_fixture,
            'basket': basket_fixture, 'measure': measure_fixture,
            'measure-pass': lambda s: measure_returns_fixture(s, 'pass'),
            'measure-split': lambda s: measure_returns_fixture(s, 'split')}


def run(ledger, name):
    reports = {}
    for item in FIXTURES if name == 'demo' else (name,):
        shift = Shift(ledger, item)
        FIXTURES[item](shift)
        reports[item] = shift.receipts
    report = audit(ledger)
    assert not report['differences'], report['differences']
    return {'decision': 'accepted', 'fixtures': reports, 'audit': report}
