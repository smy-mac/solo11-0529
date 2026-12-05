"""Offline synthetic shifts, submitted through the same transaction API as the CLI."""
from fractions import Fraction

from .audit import audit
from .model import totals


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

    def authorize(self, name, portion, start, end, expect='accepted', recovery=False):
        self.do(name, 'tunnel authorize', start, expect, id=self.id(name), tunnel=self.id('tunnel'),
                portion=portion, start=start, end=end, witness='巡检签名', recovery=recovery)

    def settle(self, label, segment, end, degraded, evaporated=0, out=5, expect='accepted',
               status='complete', oxygen_segment=None, water_override=None, fragments=None):
        water = dict(added=dict(mass=0, witness='补水秤'), returned=dict(mass=0, witness='回水秤'),
                     evaporated=dict(mass=evaporated, witness='排湿秤', reservoir=self.id('condensate')))
        if water_override:
            water.update(water_override)
        extra = {'fragments': list(fragments)} if fragments else {}
        return self.do(label, 'tunnel settle', end, expect, segment=self.id(segment), status=status,
                       air=100, energy=12, heat_loss=10, degraded=degraded, witness='风机计量',
                       water=water, oxygen=dict(id=self.id(label + '-oxygen'),
                       segment=self.id(oxygen_segment or segment), fraction='0.2', out=out,
                       observed=end, witness='氧仪'), **extra)

    def treat(self, label, portion, claim, fragments, pings=(), expect='accepted', at=0,
              witness='见证员'):
        entries = [dict(fragment=item['fragment'], offsets=item['offsets'])
                   for item in fragments]
        return self.do(label, 'tunnel treat', at, expect, portion=portion, witness=witness,
                       claim=dict(temperature=claim[0], seconds=claim[1]),
                       fragments=entries, pings=list(pings))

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


def treatment_fixture(s):
    """Synthetic opening-bench heat treatment: keyed witness fragments, clock
    relations, strict screening door, and a screen-then-turn lineage.

    Returns the three scenario coordinates for direct inspection.
    """
    s.do('rules', 'tunnel register', 0, id=s.id('rules'),
         rules=dict(treatment_temperature=55000, treatment_seconds=4))
    fragments = [dict(recorder='A', start=0, end=2, minimum=56000, witness='温度计A'),
                 dict(recorder='B', start=2, end=4, minimum=56000, witness='温度计B')]
    offsets = [dict(fragment='{run}:A', offsets=[0, 4]),
               dict(fragment='{run}:B', offsets=[0, 4])]
    ping = [dict(readings=dict(A=0, B=0), witness='共同打点')]

    def open_run(name, end, status, pings):
        t = Shift(s.ledger, f'{s.name}:{name}')
        load = t.id('load')
        t.tunnel(t.id('bay'), 0, load=dict(id=load, source=t.id('opening'), volume=2,
                 amounts=amounts(600, 180, 700), c='0.36', n='0.012',
                 witness='台架秤', treatment=True))
        t.authorize('run', load, 0, 8)
        t.settle('wind', 'run', end, 20, fragments=fragments, status=status,
                 expect='accepted' if status == 'complete' else 'restricted')
        pieces = [dict(item, fragment=item['fragment'].format(run=t.id('run')))
                  for item in offsets]
        certificate = t.treat('cert', load, (55000, 4), pieces, pings=pings,
                              at=end, expect='accepted' if status == 'complete' and pings
                              else 'restricted')['certificate']
        return t, load, certificate

    def screening(t, label, at, portion, work, amounts_in, output, expect='accepted'):
        return t.do(label, 'product screen', at, expect, id=work, portion=portion,
                    input=amounts_in,
                    outputs={key: dict(value, witness='分流称量') for key, value in
                             zip(('product', 'return', 'loss'),
                                 (output[0], output[1], output[2]))},
                    loss_reason='落地收集实称')

    kept, load, certificate = open_run('kept', 8, 'complete', ping)
    assert certificate['status'] == 'conditional'
    assert certificate['relations'] == [
        {'offsets': {'A': 0, 'B': 0}, 'windows': [[0, 4]], 'longest': 4},
        {'offsets': {'A': 4, 'B': 4}, 'windows': [[4, 8]], 'longest': 4}]

    # Screen part of the heap. The treated remainder keeps the same keyed
    # certificate even though the first screen advanced its generation.
    first = screening(kept, 'screen-part', 8, load, kept.id('screen-part'),
                      amounts(290, 90, 350),
                      [amounts(250, 40, 250), amounts(40, 40, 70), amounts(0, 10, 30)])
    assert first['screening']['certificates'] == [kept.id('cert')]
    second = screening(kept, 'screen-again', 8, load, kept.id('screen-again'),
                       amounts(100, 30, 120),
                       [amounts(80, 10, 80), amounts(20, 10, 10), amounts(0, 10, 30)])
    assert second['screening']['signature'] == 'inherited'

    # Physically move part of the original heap. Both halves enter a new heat
    # epoch and can no longer lean on the old fragments.
    turn = kept.do('turn', 'product turn', 8, id=kept.id('turned'), portion=load,
                   position=kept.id('new'), amounts=amounts(100, 30, 120), witness='转运实称')
    assert totals(turn['remainder']['parts']) == amounts(90, 30, 110)
    assert turn['portion']['treatment'] and turn['portion']['heat_epoch'] == 1
    for label, portion in (('screen-turned', kept.id('turned')), ('screen-left', load)):
        result = kept.do(label, 'product screen', 9, 'rejected', id=kept.id(label),
                         portion=portion, input=amounts(10, 10, 10),
                         outputs={key: dict(value, witness='分流称量') for key, value in
                                  zip(('product', 'return', 'loss'),
                                      (amounts(10, 10, 10), amounts(0, 0, 0), amounts(0, 0, 0)))})
        assert result == {}

    # Planned haulage needs no fresh interruption qualification and moves nothing.
    kept.do('plan-turn', 'product turn', 9, id=kept.id('planned'), portion=kept.id('turned'),
            position=kept.id('third'), amounts=amounts(10, 0, 10), witness='搬运计划',
            plan=True)

    dropped, _, dropped_certificate = open_run('noping', 8, 'complete', [])
    assert dropped_certificate['status'] == 'insufficient'
    assert min(relation['longest'] for relation in dropped_certificate['relations']) == 2

    cut, _, cut_certificate = open_run('cut', 7, 'interrupted', ping)
    assert cut_certificate['status'] == 'insufficient'
    assert cut_certificate['relations'][1]['windows'] == [[4, 7]]
    return {'kept': certificate, 'noping': dropped_certificate, 'cut': cut_certificate}


FIXTURES = {'treatment': treatment_fixture, 'blend': blend_fixture,
            'tunnel': tunnel_fixture, 'product': product_fixture,
            'return': return_fixture, 'linked': linked_fixture}


def run(ledger, name):
    reports = {}
    for item in FIXTURES if name == 'demo' else (name,):
        shift = Shift(ledger, item)
        FIXTURES[item](shift)
        reports[item] = shift.receipts
    report = audit(ledger)
    assert not report['differences'], report['differences']
    return {'decision': 'accepted', 'fixtures': reports, 'audit': report}
