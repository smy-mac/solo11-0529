from fractions import Fraction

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


def survey(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    ready(p, data['at'])
    require(mass(p['parts']) > 0, 'EMPTY_PORTION')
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


def qualify(ledger, p, config):
    require(p['survey'], 'STRUCTURE_REQUIRED')
    row = ledger.get('structure_surveys', p['survey'])
    require(row['generation'] == p['generation'] and row['version'] == config['id'], 'STALE_STRUCTURE')
    require(row['feasible'] and row['volume_ok'] and row['porosity_ok'], 'STRUCTURE_LIMIT')
    require(not formula_reasons(formula(p['parts'], config)), 'FORMULA_LIMIT')


COMMANDS = {'blend register': register, 'blend plan': plan, 'blend charge': charge, 'blend survey': survey}
