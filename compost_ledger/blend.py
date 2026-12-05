from fractions import Fraction

from . import baskets
from .model import (config_register, inside, make_portion, mass, merge, opening,
                    proportional, ready, totals, update, vector)
from .store import number, require, second, text


def register(ledger, data, config):
    if 'rules' in data:
        return config_register(ledger, data)
    if 'mass' in data:
        weight = number(data['mass'])
        moisture = number(data['moisture'], high=1)
        degradable = number(data['degradable'], high=1)
        dry = weight * (1 - moisture)
        amounts = dict(b=dry * degradable, i=dry * (1 - degradable), w=weight * moisture)
        p = opening(ledger, data, 'feed', amounts)
    else:
        p = opening(ledger, data, 'blend', vector(data['amounts']))
    if p['kind'] == 'feed':
        lot = dict(p, original_mass=weight, moisture=moisture, degradable=degradable,
                   source=data['source'], opening_amounts=amounts)
        ledger.put('feed_lots', p['id'], lot, True)
    return {'portion': p}, []


def formula(parts, config):
    weights = totals(parts)
    carbon = sum((p['b'] + p['i']) * p['c'] for p in parts.values())
    nitrogen = sum((p['b'] + p['i']) * p['n'] for p in parts.values())
    weight = sum(weights.values())
    water = weights['w'] / weight if weight else None
    cn = Fraction(carbon) / nitrogen if nitrogen else None
    return dict(amounts=weights, water_rate=water, carbon=carbon, nitrogen=nitrogen, cn=cn,
                water_ok=inside(water, config['water']), cn_ok=inside(cn, config['cn']))


def structure(parts, volume, config):
    weight = totals(parts)
    occupied = (weight['b'] + weight['i']) / config['dry_density'] + weight['w'] / config['water_density']
    phi = 1 - occupied / volume
    return dict(volume=volume, occupied_volume=occupied, porosity=phi, feasible=phi >= 0,
                volume_ok=inside(volume, config['volume']), porosity_ok=inside(phi, config['porosity']))


def volume_input(data):
    volume = number(data['volume'])
    require(volume > 0, 'ZERO_VOLUME')
    return volume


def collect(ledger, data, actual):
    require(isinstance(data['sources'], list) and (data['sources'] or not actual), 'NO_SOURCES')
    parts, seen = {}, set()
    for entry in data['sources']:
        source = ledger.get('portions', text(entry['id']))
        require(source['id'] not in seen, 'DUPLICATE_SOURCE')
        seen.add(source['id'])
        require(source['kind'] in {'feed', 'return', 'rework'}, 'INVALID_SOURCE')
        ready(source, data['at'])
        taken, left = proportional(source['parts'], number(entry['mass']))
        merge(parts, taken)
        if actual:
            update(ledger, source, data['at'], left, renew=True)
    return parts


def plan(ledger, data, config):
    parts = collect(ledger, data, False)
    mix = formula(parts, config)
    form = structure(parts, volume_input(data), config)
    row = dict(formula=mix, structure=form, version=config['id'], at=data['at'],
               sources=data['sources'], approved=all((mix['water_ok'], mix['cn_ok'], form['volume_ok'])))
    ledger.put('blend_plans', data['id'], row)
    return row, [] if row['approved'] and form['porosity_ok'] else ['PLAN_LIMIT']


def charge(ledger, data, config):
    text(data['witness'])
    if data.get('plan_id'):
        ledger.get('blend_plans', data['plan_id'])
    current = ledger.get('portions', data['id'], False)
    if current:
        ready(current, data['at'])
        require(current['kind'] == 'blend' and current['position'] == data['position'], 'POSITION')
    parts = collect(ledger, data, True)
    if current:
        parts = merge(current['parts'], parts)
        # Reload the previous generation for an independent before/after entry.
        current = ledger.get('portions', data['id'])
        p = update(ledger, current, data['at'], parts, renew=True, plan_id=data.get('plan_id'),
                   witness=data['witness'])
    else:
        p = make_portion(ledger, data, 'blend', parts, plan_id=data.get('plan_id'))
    if 'volume' in data:
        measured, reasons = survey(ledger, dict(data, portion=p['id'], id=data['action_id']), config)
        return {'portion': ledger.get('portions', p['id']), **measured}, reasons
    mix = formula(parts, config)
    return {'portion': p, 'formula': mix}, ['STRUCTURE_REQUIRED'] + formula_reasons(mix)


def formula_reasons(mix):
    return [reason for valid, reason in [(mix['water_ok'], 'WATER_RATE'), (mix['cn_ok'], 'CN')]
            if not valid]


def basket_survey(ledger, data, config, p):
    """Register aggregate volume readings over the pile's rigid baskets.

    One request may carry several readings over overlapping basket groups.
    Each reading is a fixed-volume equality; if the whole set would become
    infeasible the request is rejected before anything is posted, leaving the
    previously usable evidence and issued facts untouched.
    """
    group = baskets.group_of(ledger, p)
    require(group is not None, 'BASKET_GROUP_REQUIRED')
    entries = data['readings']
    require(isinstance(entries, list) and entries, 'BASKET_READINGS')
    staged = []
    for entry in entries:
        basket_ids = [text(basket_id) for basket_id in entry['baskets']]
        require(basket_ids and len(basket_ids) == len(set(basket_ids)), 'BASKET_LIST')
        # Every basket named in a reading must exist and still be at the pile
        # position it was carried to; readings may span baskets on different
        # piles as long as each basket is where its current portion sits.
        for basket_id in basket_ids:
            basket = ledger.get('baskets', basket_id)
            owner = ledger.get('portions', basket['portion'])
            require(owner['position'] is not None, 'BASKET_NOT_AT_PILE')
        reading = dict(id=text(entry['id']), kind='sum', portion=p['id'],
                       group=group['id'], baskets=sorted(basket_ids),
                       volume=baskets.number_volume(entry['volume']),
                       at=data['at'], witness=text(entry['witness']),
                       threshold=None, reached=None)
        require(ledger.get('basket_readings', reading['id'], False) is None,
                'DUPLICATE_BASKET_READING')
        require(baskets.check_reading(ledger, reading), 'BASKET_EVIDENCE_CONFLICT')
        staged.append(reading)
    for reading in staged:
        ledger.put('basket_readings', reading['id'], reading)
    evidence = basket_evidence(ledger, p, config)
    return {'basket_structure': evidence}, evidence['reasons']


def survey(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    ready(p, data['at'])
    require(mass(p['parts']) > 0, 'EMPTY_PORTION')
    if 'readings' in data:
        return basket_survey(ledger, data, config, p)
    require(second(data.get('generation', p['generation'])) == p['generation'], 'STALE_GENERATION')
    form = structure(p['parts'], volume_input(data), config)
    mix = formula(p['parts'], config)
    row = dict(**form, formula=mix, portion=p['id'], generation=p['generation'],
               version=config['id'], at=data['at'], witness=text(data['witness']))
    reasons = formula_reasons(mix)
    for field, reason in [('feasible', 'IMPOSSIBLE_VOLUME'), ('volume_ok', 'VOLUME_RANGE'),
                          ('porosity_ok', 'POROSITY_RANGE')]:
        if not row[field]:
            reasons.append(reason)
    ledger.put('structure_surveys', data['id'], row)
    if not row['feasible']:
        ledger.put('disputes', 'structure:' + data['id'], row)
    update(ledger, p, data['at'], survey=data['id'])
    return {'structure': row}, reasons


def occupied_volume(parts, config):
    weight = totals(parts)
    return ((weight['b'] + weight['i']) / config['dry_density']
            + weight['w'] / config['water_density'])


def volume_limits(config, parts):
    """Closed volume window satisfying both the volume and porosity rules.

    Porosity ``phi = 1 - occupied / V`` rises with V, so the porosity floor
    gives a volume floor ``V >= occupied / (1 - phi_low)`` while the porosity
    ceiling gives a finite cap only when ``phi_high < 1``.
    """
    occupied = occupied_volume(parts, config)
    porosity_low, porosity_high = config['porosity']
    window_low = occupied / (1 - porosity_low)
    window_high = occupied / (1 - porosity_high) if porosity_high < 1 else None
    high = config['volume'][1] if window_high is None else min(config['volume'][1], window_high)
    return max(config['volume'][0], window_low), high


def basket_evidence(ledger, p, config, extra_readings=()):
    """Assemble the evidence and evaluate every volume still compatible with it."""
    group = baskets.group_of(ledger, p)
    summary = baskets.volume_evidence(ledger, group)
    occupied = occupied_volume(p['parts'], config)
    live = set(group['baskets'])
    negative_joints = [row for row in ledger.rows('basket_readings').values()
                       if row['kind'] == 'joint' and not row['reached']
                       and set(row['baskets']) & live]
    span = baskets.envelope(ledger, group['baskets'], negative_joints)
    require(span is not None, 'BASKET_EVIDENCE_CONFLICT')
    low, high = volume_limits(config, p['parts'])
    mix = formula(p['parts'], config)
    reasons = formula_reasons(mix)
    # Rigid baskets may carry a single-source skeleton with no nitrogen at all;
    # there is then no C/N ratio to evaluate, so only the water rule applies.
    if 'CN' in reasons and mix['nitrogen'] == 0:
        reasons.remove('CN')
    # Authorization needs the thresholds to hold for EVERY volume still
    # compatible with the evidence: the envelope minimum must clear the lower
    # limit and its maximum must stay within the upper limit.
    if span['minimum'] < low or span['maximum'] > high:
        reasons.append('BASKET_VOLUME_POSSIBLE_LIMIT')
    # Negative joint measurements are disjunctions: every feasible branch is a
    # possible real state, and the threshold must hold in all of them.
    if any(branch[0] < low or branch[1] > high for branch in span['branches']):
        reasons.append('BASKET_VOLUME_POSSIBLE_LIMIT')
    summary.update(dict(version=config['id'], generation=p['generation'],
                        occupied_volume=occupied, required_volume=[low, high],
                        volume_envelope=dict(minimum=span['minimum'], maximum=span['maximum'],
                                             branches=span['branches']),
                        negative_joints=[row['id'] for row in negative_joints],
                        reasons=reasons))
    return summary


def qualify(ledger, p, config):
    group = baskets.group_of(ledger, p)
    if group is not None:
        evidence = basket_evidence(ledger, p, config)
        require(not evidence['reasons'], 'BASKET_STRUCTURE_LIMIT')
        return evidence
    require(p['survey'], 'STRUCTURE_REQUIRED')
    row = ledger.get('structure_surveys', p['survey'])
    require(row['generation'] == p['generation'] and row['version'] == config['id'], 'STALE_STRUCTURE')
    require(row['feasible'] and row['volume_ok'] and row['porosity_ok'], 'STRUCTURE_LIMIT')
    require(not formula_reasons(formula(p['parts'], config)), 'FORMULA_LIMIT')
    return None


COMMANDS = {'blend register': register, 'blend plan': plan, 'blend charge': charge, 'blend survey': survey}
