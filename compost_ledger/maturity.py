from . import handling
from .model import (make_portion, mass, ready, split, temperature, totals, update, vector)
from .store import number, require, second, text


def observe(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    require(p['kind'] == 'product', 'INVALID_KIND')
    observed = second(data['observed'])
    require(observed <= data['at'], 'OBSERVATION_FUTURE')
    generation = second(data['generation'])
    valid = generation == p['generation'] and observed >= p['formed']
    row = dict(portion=p['id'], observed=observed, generation=generation,
               temperature=temperature(data['temperature']), ambient=temperature(data['ambient']),
               witness=text(data['witness']), valid=valid, seq=ledger.seq)
    ledger.put('temperature_observations', data['id'], row)
    return {'observation': row}, [] if valid else ['STALE_OBSERVATION']


def test(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    require(p['kind'] == 'product', 'INVALID_KIND')
    ready(p, data['at'])
    for reading in data.get('observations', []):
        observe(ledger, dict(reading, portion=p['id'], at=data['at']), config)
    generation = second(data['generation'])
    observed = second(data['observed'])
    require(observed <= data['at'], 'OBSERVATION_FUTURE')
    witness = text(data['witness'])
    independent = witness != p['witness']
    foreign = number(data['foreign'], high=1) if data.get('foreign') is not None else None
    respiration = number(data['respiration']) if data.get('respiration') is not None else None
    candidates = [(key, row) for key, row in ledger.rows('temperature_observations').items()
                  if 'ambient' in row and row['portion'] == p['id'] and row['valid'] and
                  row['generation'] == generation and p['formed'] <= row['observed'] <= data['at']]
    latest = sorted(candidates, key=lambda entry: (entry[1]['observed'], entry[1]['seq']))[-2:]
    reasons = []
    current = generation == p['generation'] and observed >= p['formed']
    if not current:
        reasons.append('STALE_TEST')
    if not independent:
        reasons.append('LAB_NOT_INDEPENDENT')
    if len(latest) < 2:
        reasons.append('TEMPERATURE_EVIDENCE_MISSING')
    elif latest[1][1]['observed'] - latest[0][1]['observed'] < config['spacing']:
        reasons.append('TEMPERATURE_SPACING')
    if any(abs(row['temperature'] - row['ambient']) > config['temperature_band'] for _, row in latest):
        reasons.append('TEMPERATURE_BAND')
    if respiration is None:
        reasons.append('RESPIRATION_MISSING')
    elif respiration > config['respiration']:
        reasons.append('RESPIRATION_HIGH')
    if foreign is None:
        reasons.append('FOREIGN_MISSING')
    if reasons:
        uses = []
    elif foreign <= config['foreign_a']:
        uses = ['A', 'B']
    elif foreign <= config['foreign_b']:
        uses = ['B']
    else:
        uses = ['rework']
    row = dict(portion=p['id'], generation=generation, observed=observed, at=data['at'],
               witness=witness, temperature_ids=[k for k, _ in latest], seq=ledger.seq,
               respiration=respiration, foreign=foreign, uses=uses, reasons=reasons,
               version=config['id'], withdrawn=False)
    rescreen_link = _rescreen_link(ledger, p)
    if rescreen_link is not None:
        row['rescreen'] = rescreen_link
    ledger.put('maturity_tests', data['id'], row)
    if current:
        update(ledger, p, data['at'], test=data['id'], frozen=p['frozen'] and not uses,
               prior_test=data['id'] if uses else p.get('prior_test'))
    if rescreen_link is not None and current:
        handling._sync_plan(ledger, rescreen_link['plan'], data['at'])
    return {'test': row, 'balance': totals(p['parts'])}, reasons or (['REWORK_ONLY'] if uses == ['rework'] else [])


def _rescreen_link(ledger, portion):
    """Find the re-screen arrangement this portion's verdict belongs to, if any.

    Only the actual product of a settled screening lot (pass one) or rescreen lot
    (pass two) counts; reports on other piles never unlock or settle a pass.
    """
    for lot in ledger.rows('screening_lots').values():
        if (lot.get('pass') == 1 and lot['status'] == 'settled'
                and lot.get('destinations', {}).get('product') == portion['id']):
            return dict(plan=lot['plan'], lot=lot['evidence'], grade=lot['grade'], pass_=1)
    for row in ledger.rows('rescreen_lots').values():
        if row['status'] == 'settled' and row.get('destinations', {}).get('product') == portion['id']:
            return dict(plan=row['id'], lot=row['evidence'], grade=row['grade'], pass_=2)


def dispatch(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    require(p['kind'] == 'product', 'INVALID_KIND')
    ready(p, data['at'])
    require(not p['frozen'] and p['test'], 'PRODUCT_NOT_RELEASED')
    evidence = ledger.get('maturity_tests', p['test'])
    require(not evidence['withdrawn'] and evidence['generation'] == p['generation'] and
            evidence['version'] == config['id'] and data['use'] in evidence['uses'], 'USE_NOT_ALLOWED')
    amounts = vector(data['amounts'])
    incoming = totals(p['parts'])
    total = sum(incoming.values())
    sent = sum(amounts.values())
    require(total and sent and all(amounts[key] * total == incoming[key] * sent for key in amounts),
            'DISPATCH_NOT_PROPORTIONAL')
    taken, left = split(p['parts'], amounts)
    witness, recipient = text(data['witness']), text(data['recipient'])
    row = dict(portion=p['id'], at=data['at'], use=data['use'], recipient=recipient,
               evidence=p['test'], generation=p['generation'], amounts=amounts, parts=taken, witness=witness)
    update(ledger, p, data['at'], left, renew=True, prior_test=p['test'])
    if data['use'] == 'rework':
        target = dict(id=data['id'], at=data['at'], position=data['position'], witness=witness)
        row['rework'] = make_portion(ledger, target, 'rework', taken)['id']
    ledger.put('product_dispatches', data['action_id'], row)
    return {'dispatch': row, 'balance': totals(left)}, []


def withdraw(ledger, data, config):
    evidence = ledger.get('maturity_tests', data['evidence'])
    p = ledger.get('portions', evidence['portion'])
    ready(p, data['at'])
    require(not evidence['withdrawn'], 'TEST_ALREADY_WITHDRAWN')
    ledger.put('maturity_tests', data['evidence'], dict(evidence, withdrawn=True), True)
    affected = {key: row for key, row in ledger.rows('product_dispatches').items()
                if row['evidence'] == data['evidence']}
    freeze = bool(evidence['uses'] and mass(p['parts']) and
                  data['evidence'] in (p['test'], p.get('prior_test')))
    if freeze or p['test'] == data['evidence']:
        update(ledger, p, data['at'], frozen=freeze or p['frozen'], test=None)
    row = dict(evidence=data['evidence'], portion=p['id'], delivered=affected,
               frozen=totals(p['parts'] if freeze else {}), at=data['at'], witness=text(data['witness']))
    ledger.put('withdrawals', data['action_id'], row)
    return {'withdrawal': row}, []


COMMANDS = {'product register': handling.register, 'product turn': handling.turn,
            'product screen': handling.screen, 'product rescreen': handling.rescreen,
            'product rescreen-plan': handling.rescreen_plan,
            'product rescreen-status': handling.rescreen_status,
            'product observe': observe, 'product test': test,
            'product dispatch': dispatch, 'product withdraw-test': withdraw}
