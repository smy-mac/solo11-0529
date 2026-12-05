from fractions import Fraction

from .store import number, require, second, text


COMPONENTS = ('b', 'i', 'w')
DEFAULT = dict(id='default', effective=0, water=[0, 1], cn=[0, 100], volume=[0, 100],
               porosity=[Fraction(1, 4), 1], dry_density=1000, water_density=1000,
               oxygen_rate=Fraction(1, 2), oxygen_min=5, heat_rate=3, latent=2,
               capacity=3, temperature=[0, 80000], respiration=2, spacing=60,
               temperature_band=1000, foreign_a=Fraction(1, 100), foreign_b=Fraction(3, 100),
               treatment_temperature=55000, treatment_seconds=3600)


def temperature(value):
    return number(value, -100000, 200000)


def config_register(ledger, data):
    settings = data['rules']
    rule_id = text(data['id'])
    effective = second(data.get('effective', data['at']))
    require(rule_id != DEFAULT['id'] and effective >= data['at'], 'CONFIG_HISTORY')
    require(not any(effective == c['effective'] for c in ledger.rows('configurations').values()),
            'CONFIG_EFFECTIVE_CONFLICT')
    for segment in ledger.rows('authorizations').values():
        require(segment['settled'] or not segment['start'] <= effective < segment['end'],
                'CONFIG_OCCUPIED')
    history = [row['at'] for table in ('portions', 'tunnels', 'blend_plans')
               for row in ledger.rows(table).values()]
    require(not history or effective > max(history), 'CONFIG_HISTORY')
    config = dict(DEFAULT, id=rule_id, effective=effective)
    for key, value in settings.items():
        require(key in DEFAULT and key not in {'id', 'effective'}, 'UNKNOWN_RULE')
        if key in {'water', 'cn', 'volume', 'porosity', 'temperature'}:
            require(isinstance(value, list) and len(value) == 2, 'INVALID_INTERVAL')
            limits = [temperature(v) if key == 'temperature' else
                      number(v, high=1 if key in {'water', 'porosity'} else 10**12) for v in value]
            require(limits[0] <= limits[1], 'INVALID_INTERVAL')
            config[key] = limits
        elif key == 'spacing':
            config[key] = second(value)
        elif key == 'treatment_seconds':
            config[key] = second(value)
        elif key == 'treatment_temperature':
            config[key] = temperature(value)
        else:
            config[key] = number(value, high=1 if key.startswith('foreign_') else 10**12)
    require(all(config[k] > 0 for k in ('dry_density', 'water_density', 'oxygen_rate',
                                        'capacity', 'treatment_seconds')),
            'NONPOSITIVE_RULE')
    require(config['foreign_a'] <= config['foreign_b'], 'INVALID_INTERVAL')
    ledger.put('configurations', rule_id, config)
    return {'configuration': config}, []


def inside(value, limits):
    return value is not None and limits[0] <= value <= limits[1]


def vector(data):
    return {key: number(data[key]) for key in COMPONENTS}


def totals(parts):
    return {key: sum((p[key] for p in parts.values()), Fraction(0)) for key in COMPONENTS}


def mass(parts):
    return sum(totals(parts).values())


def merge(target, parts):
    for source, row in parts.items():
        if source not in target:
            target[source] = row.copy()
        else:
            for key in COMPONENTS:
                target[source][key] += row[key]
    return target


def split(parts, amounts):
    balance = totals(parts)
    require(all(0 <= amounts[k] <= balance[k] for k in COMPONENTS), 'INSUFFICIENT_BALANCE')
    taken, left = {}, {}
    for source, row in parts.items():
        fractions = {k: row[k] * amounts[k] / balance[k] if balance[k] else Fraction(0)
                     for k in COMPONENTS}
        taken[source] = dict(row, **fractions)
        left[source] = dict(row, **{k: row[k] - fractions[k] for k in COMPONENTS})
    return ({s: r for s, r in result.items() if any(r[k] for k in COMPONENTS)}
            for result in (taken, left))


def proportional(parts, weight):
    total = mass(parts)
    require(0 < weight <= total, 'INSUFFICIENT_BALANCE')
    return split(parts, {k: v * weight / total for k, v in totals(parts).items()})


def opening(ledger, data, kind, amounts, **extra):
    source = text(data['source'])
    c, n = (number(data[k], high=1) for k in ('c', 'n'))
    require(c + n <= 1, 'CARBON_NITROGEN_SUM')
    require(sum(amounts.values()) > 0, 'EMPTY_OPENING')
    parts = {source: dict(amounts, c=c, n=n)}
    ledger.put('openings', source, dict(id=data['id'], kind=kind, parts=parts, at=data['at'],
                                       witness=text(data['witness'])))
    return make_portion(ledger, data, kind, parts, **extra)


def make_portion(ledger, data, kind, parts, **extra):
    p = dict(id=text(data['id']), kind=kind, parts=parts, at=data['at'], formed=data['at'],
             position=text(data['position']), generation=1, survey=None, test=None,
             occupied=None, locked=None, water_pending=None, frozen=False,
             treatment=False, heat_epoch=0, screened_epoch=None,
             witness=text(data['witness']))
    p.update(extra)
    write_portion(ledger, p)
    return p


def write_portion(ledger, p, old=None):
    ledger.put('portions', p['id'], p, replace=old is not None)
    if p['kind'] in {'feed', 'blend'}:
        table = {'feed': 'feed_lots', 'blend': 'blend_batches'}[p['kind']]
        previous = ledger.get(table, p['id'], False) or {}
        ledger.put(table, p['id'], dict(previous, **p), replace=old is not None)
    if old is None or old['parts'] != p['parts'] or old['generation'] != p['generation']:
        ledger.put('portion_entries', f"{ledger.seq}:{p['id']}", dict(
            portion=p['id'], before=old['parts'] if old else {}, after=p['parts'],
            at=p['at'], generation=p['generation'], position=p['position']))


def update(ledger, p, at, parts=None, renew=False, **extra):
    result = dict(p, at=at, **extra)
    if parts is not None:
        result['parts'] = parts
    if renew:
        result.update(generation=p['generation'] + 1, formed=at, survey=None, test=None)
    write_portion(ledger, result, p)
    return result


def ready(p, at):
    require(at >= p['at'], 'PHYSICAL_HISTORY')
    require(not p['occupied'], 'OCCUPIED')
    require(not p['locked'], 'SCREEN_PENDING')
    require(not p['water_pending'], 'WATER_PENDING')
