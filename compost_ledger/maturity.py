from fractions import Fraction

from . import bagging, handling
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
    ledger.put('maturity_tests', data['id'], row)
    if current:
        update(ledger, p, data['at'], test=data['id'], frozen=p['frozen'] and not uses,
               prior_test=data['id'] if uses else p.get('prior_test'))
    return {'test': row, 'balance': totals(p['parts'])}, reasons or (['REWORK_ONLY'] if uses == ['rework'] else [])


def read_order_request(data):
    """Extract ``(order_id, terms)`` from a dispatch request.

    Supports a nested ``order`` object (``{"id": ..., "source": ..., "limit": ...}``),
    an ``order`` id string, or top-level ``order_id`` together with term fields.
    """
    nested = data.get('order') if isinstance(data.get('order'), dict) else {}
    raw_order = data.get('order')
    if not nested and not isinstance(raw_order, str):
        for alias in ('delivery_order', 'source_order', 'ticket', 'order_ticket'):
            candidate = data.get(alias)
            if isinstance(candidate, dict):
                nested = candidate
                raw_order = candidate
                break
            if isinstance(candidate, str):
                raw_order = candidate
                break
    oid = (data.get('order_id') or nested.get('id') or nested.get('order_id')
           or nested.get('ticket_id')
           or (raw_order if isinstance(raw_order, str) else None))
    if oid is None:
        return None
    terms = dict(nested)
    for key in ('source', 'bag_source', 'limit', 'limit_grams', 'cap', 'source_limit',
                'max_grams', 'max', 'policy', 'signing', 'signing_policy',
                'quota_policy', 'work', 'work_id', 'screen_work'):
        if key in data and key not in terms:
            terms[key] = data[key]
    return text(oid), terms


def _order_terms(terms):
    source = terms.get('source') or terms.get('bag_source')
    source = text(source) if source is not None else None
    limit_value = (terms.get('limit') or terms.get('limit_grams') or terms.get('cap')
                   or terms.get('source_limit') or terms.get('max_grams')
                   or terms.get('max'))
    limit = number(limit_value) if limit_value is not None else None
    if limit is not None:
        require(limit > 0, 'INVALID_ORDER_LIMIT')
    policy = bagging.normalize_policy(
        terms.get('policy') or terms.get('signing') or terms.get('signing_policy')
        or terms.get('quota_policy'))
    work = terms.get('work') or terms.get('work_id') or terms.get('screen_work')
    work = text(work) if work is not None else None
    return source, limit, policy, work


def dispatch_order(ledger, data, p, amounts, taken, left, witness, recipient,
                   order_id, terms):
    """Gate a per-bag truck against a source-limited delivery order.

    The order is fixed at the first admitted delivery (buyer, restricted raw
    source, gram cap, signing policy).  Every truck is one bag and is weighted
    by its fraction of that bag's original weighing; all trucks sharing a bag
    share one latent original composition from the screening witness polytope.
    """
    require(data['use'] in ('A', 'B'), 'ORDER_USE_AB_ONLY')
    source_term, limit_term, policy_term, work_term = _order_terms(terms)
    existing = ledger.get('source_orders', order_id, False)
    if existing is None:
        require(source_term is not None and limit_term is not None, 'ORDER_TERMS_REQUIRED')
        work = work_term or p.get('screen_work')
        require(work is not None, 'ORDER_WORK_REQUIRED')
        lot = ledger.get('screening_lots', work)
        require(lot.get('mode') == 'bags' and lot.get('status') == 'settled',
                'ORDER_LOT_NOT_BAG')
        require(p.get('bag_mode') and p.get('screen_work') == work, 'ORDER_PORTION_MISMATCH')
        require(source_term == lot['bagging']['source'], 'ORDER_SOURCE_MISMATCH')
        order = dict(id=order_id, work=work, source=source_term, recipient=recipient,
                     limit=limit_term, policy=policy_term, created_at=data['at'],
                     bags=[dict(id=bag['id'], witness=bag['witness'],
                                position=bag.get('position'), amounts=bag['amounts'])
                           for bag in lot['bagging']['bags']],
                     witness_keys=list(lot['allocation']['witness_keys']),
                     deliveries=[])
        is_new = True
    else:
        order = existing
        require(order['recipient'] == recipient, 'ORDER_RECIPIENT_CONFLICT')
        if source_term is not None:
            require(source_term == order['source'], 'ORDER_TERMS_CONFLICT')
        if limit_term is not None:
            require(limit_term == order['limit'], 'ORDER_TERMS_CONFLICT')
        if terms.get('policy') is not None or terms.get('signing') is not None \
                or terms.get('quota_policy') is not None:
            require(policy_term == order['policy'], 'ORDER_TERMS_CONFLICT')
        if work_term is not None:
            require(work_term == order['work'], 'ORDER_TERMS_CONFLICT')
        require(p.get('bag_mode') and p.get('screen_work') == order['work'],
                'ORDER_WORK_MISMATCH')
        lot = ledger.get('screening_lots', order['work'])
        is_new = False

    bag_ids = [bag['id'] for bag in lot['bagging']['bags']]
    require(p['id'] in bag_ids, 'ORDER_PORTION_MISMATCH')
    bag_measure = next(bag['amounts'] for bag in lot['bagging']['bags'] if bag['id'] == p['id'])
    delta = bagging.fraction_of_original(amounts, bag_measure)

    prior = bagging.evaluate_delivery(lot, order['deliveries'])
    projection = bagging.evaluate_delivery(lot, order['deliveries'], p['id'], delta)
    cumulative = projection['cumulative']
    truck_bounds = projection['truck']

    if order['policy'] == bagging.POLICY_INDEPENDENT:
        # Sign this car note against its own independently provable upper bound
        # and occupy that bound in the order quota.
        reserved = sum((delivery['truck_u_bounds']['max'] for delivery in order['deliveries']),
                       Fraction(0))
        admitted = reserved + truck_bounds['max'] <= order['limit']
        gate_reason = 'SOURCE_QUOTA_INDEPENDENT'
        occupied = reserved
        occupied_after = reserved + truck_bounds['max']
    else:
        # Re-check the whole order (all prior trucks plus this one) against the
        # joint feasible relation; admit only if the true cumulative upper
        # bound stays within the cap.
        admitted = cumulative['max'] <= order['limit']
        gate_reason = 'SOURCE_LIMIT_NOT_PROVEN'
        occupied = prior['cumulative']['max']
        occupied_after = cumulative['max']

    if not admitted:
        # A hold/block is a ruling, not a proven over-limit delivery: raise
        # before any mutation so no dispatch, order occupancy or bag change
        # is written.  The request receipt still records the rejection and the
        # screening evidence keeps the feasible relation for later audit.
        require(False, gate_reason)

    row = dict(portion=p['id'], at=data['at'], use=data['use'], recipient=recipient,
               evidence=p['test'], generation=p['generation'], amounts=amounts, parts=taken,
               witness=witness, order=order['id'], order_source=order['source'],
               bag=p['id'], delta=delta, truck_u_bounds=truck_bounds,
               cumulative_u_bounds=cumulative, quota_policy=order['policy'],
               witness_keys=list(lot['allocation']['witness_keys']),
               quota_basis=dict(policy=order['policy'], limit=order['limit'],
                                prior_cumulative=prior['cumulative'],
                                truck=truck_bounds, cumulative=cumulative,
                                occupied=occupied, occupied_after=occupied_after,
                                remaining=order['limit'] - occupied_after,
                                witnesses=list(lot['allocation']['witness_keys'])))
    update(ledger, p, data['at'], left, renew=True, prior_test=p['test'])

    delivery = dict(action_id=data['action_id'], seq=ledger.seq, at=data['at'],
                    bag=p['id'], use=data['use'], amounts=amounts, delta=delta,
                    witness=witness, test=p['test'], generation=p['generation'],
                    truck_u_bounds=truck_bounds, cumulative_u_bounds=cumulative)
    order['deliveries'].append(delivery)
    order['last_evaluation'] = dict(at=data['at'], bag=p['id'], policy=order['policy'],
                                    limit=order['limit'], truck=truck_bounds,
                                    cumulative=cumulative, occupied_after=occupied_after)
    ledger.put('source_orders', order['id'], order, replace=not is_new)
    ledger.put('product_dispatches', data['action_id'], row)
    quota = dict(policy=order['policy'], limit=order['limit'],
                 prior_cumulative=prior['cumulative'], truck=truck_bounds,
                 cumulative=cumulative, occupied=occupied, occupied_after=occupied_after,
                 remaining=order['limit'] - occupied_after,
                 witness_keys=list(lot['allocation']['witness_keys']))
    return {'dispatch': row, 'balance': totals(left), 'order': order, 'quota': quota}, []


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
    order_request = read_order_request(data)
    require(not p.get('bag_mode') or order_request is not None, 'BAG_DISPATCH_REQUIRES_ORDER')
    if order_request is not None:
        order_id, terms = order_request
        return dispatch_order(ledger, data, p, amounts, taken, left, witness,
                              recipient, order_id, terms)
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
            'product screen': handling.screen, 'product observe': observe, 'product test': test,
            'product dispatch': dispatch, 'product withdraw-test': withdraw}
