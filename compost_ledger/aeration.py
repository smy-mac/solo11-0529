from itertools import product

from .blend import qualify, survey
from .model import (config_register, merge, opening, ready, split, temperature,
                    totals, update, vector)
from .store import number, require, second, text


def _offset(value):
    require(type(value) is int and -10**12 <= value <= 10**12, 'INVALID_OFFSET')
    return value


def _merge_spans(spans):
    merged = []
    for low, high in sorted(spans):
        if merged and low <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return merged


def _validate_fragments(data, segment):
    entries = data.get('fragments', [])
    require(isinstance(entries, list), 'INVALID_FRAGMENTS')
    rows, names = [], set()
    for entry in entries:
        recorder = text(entry['recorder'])
        require(recorder not in names, 'DUPLICATE_RECORDER')
        names.add(recorder)
        start, end = second(entry['start']), second(entry['end'])
        require(start < end, 'INTERVAL_TIME')
        rows.append(dict(id=text(entry.get('id', f"{segment['id']}:{recorder}")),
                         segment=segment['id'], recorder=recorder, start=start, end=end,
                         minimum=temperature(entry['minimum']),
                         witness=text(entry['witness'])))
    return rows


def _validate_pings(data, recorders):
    entries = data.get('pings', [])
    require(isinstance(entries, list), 'INVALID_PINGS')
    rows = []
    for entry in entries:
        readings = entry.get('readings')
        require(isinstance(readings, dict) and len(readings) == 2, 'INVALID_PING')
        names = sorted(readings)
        require(set(names) <= recorders, 'UNKNOWN_RECORDER')
        rows.append(dict(readings={name: second(readings[name]) for name in names},
                         witness=text(entry['witness']), id=text(entry.get('id', 'ping'))))
    return rows


def _relations(recorders, candidates, pings, fragments, intervals, threshold):
    require(len(recorders) <= 6, 'TOO_MANY_RECORDERS')
    require(all(0 < len(candidates[key]) <= 3 for key in recorders), 'TOO_MANY_OFFSETS')
    result = []
    for values in product(*(sorted(candidates[key]) for key in recorders)):
        clocks = dict(zip(recorders, values))
        if not all(clocks[first] + row['readings'][first] ==
                   clocks[other] + row['readings'][other]
                   for row in pings for first, other in [sorted(row['readings'])]):
            continue
        spans = []
        for fragment in fragments:
            if fragment['minimum'] < threshold:
                continue
            interval = intervals[fragment['segment']]
            low = max(fragment['start'] + clocks[fragment['recorder']], interval['start'])
            high = min(fragment['end'] + clocks[fragment['recorder']], interval['end'])
            if high > low:
                spans.append([low, high])
        windows = _merge_spans(spans)
        result.append(dict(offsets=clocks, windows=windows,
                           longest=max((high - low for low, high in windows), default=0)))
    return result


def treat(ledger, data, config):
    portion = ledger.get('portions', data['portion'])
    require(portion['treatment'], 'TREATMENT_NOT_ENABLED')
    require(data['at'] >= portion['at'], 'PHYSICAL_HISTORY')
    text(data['witness'])
    claim = data['claim']
    threshold, required = temperature(claim['temperature']), second(claim['seconds'])
    require(threshold == config['treatment_temperature'] and
            required == config['treatment_seconds'], 'TREATMENT_RULE_MISMATCH')
    entries = data.get('fragments', [])
    require(isinstance(entries, list) and entries, 'TREATMENT_EVIDENCE_MISSING')
    fragments, intervals, candidates, recorders = [], {}, {}, set()
    for entry in entries:
        fragment = ledger.get('heat_fragments', text(entry['fragment']))
        interval = ledger.get('aeration_intervals', fragment['segment'])
        require(interval['portion'] == portion['id'] and
                interval.get('heat_epoch', 0) == portion['heat_epoch'], 'STALE_HEAT_EVIDENCE')
        additions = [_offset(value) for value in entry.get('offsets', [])]
        require(additions, 'MISSING_OFFSETS')
        prior = candidates.get(fragment['recorder'])
        require(prior is None or prior == set(additions), 'CONFLICTING_OFFSETS')
        candidates[fragment['recorder']] = set(additions)
        recorders.add(fragment['recorder'])
        intervals.setdefault(fragment['segment'], interval)
        if fragment not in fragments:
            fragments.append(fragment)
    pings = _validate_pings(data, recorders)
    relations = _relations(sorted(recorders), candidates, pings, fragments, intervals, threshold)
    required_certificate = dict(portion=portion['id'], epoch=portion['heat_epoch'],
                                generation=portion['generation'], at=data['at'],
                                threshold=threshold, seconds=required,
                                fragments=[fragment['id'] for fragment in fragments],
                                pings=pings, relations=relations,
                                signature='conditional', witness=data['witness'])
    if not relations:
        certificate = dict(required_certificate, status='conflict')
        reasons = ['TREATMENT_CONFLICT']
    elif any(relation['longest'] < required for relation in relations):
        certificate = dict(required_certificate, status='insufficient')
        reasons = ['TREATMENT_INSUFFICIENT']
    else:
        certificate = dict(required_certificate, status='conditional')
        reasons = []
    name = text(data.get('action_id') or data['request_key'])
    ledger.put('heat_certificates', name, dict(certificate, id=name))
    return {'certificate': dict(certificate, id=name)}, reasons


def register(ledger, data, config):
    if 'rules' in data:
        return config_register(ledger, data)
    tunnel_id = text(data['id'])
    row = dict(id=tunnel_id, position=text(data['position']), at=data['at'],
               temperature=temperature(data['temperature']), load=None, occupied=None,
               limits=[], interlock=data.get('interlock', False), energy=0, air=0)
    require(type(row['interlock']) is bool, 'INVALID_INTERLOCK')
    if 'load' in data:
        load = dict(data['load'], at=data['at'], position=row['position'])
        treatment = load.pop('treatment', False)
        require(type(treatment) is bool, 'INVALID_TREATMENT')
        p = opening(ledger, load, 'bench', vector(load['amounts']), treatment=treatment)
        row['load'] = p['id']
        if 'volume' in load:
            survey(ledger, dict(load, id=tunnel_id + ':opening', portion=p['id']), config)
    ledger.put('tunnels', tunnel_id, row)
    return {'tunnel': row}, []


def temperature_limits(value, config):
    if value is None:
        return ['TEMPERATURE_UNKNOWN']
    if value < config['temperature'][0]:
        return ['TEMPERATURE_LOW']
    if value > config['temperature'][1]:
        return ['TEMPERATURE_HIGH']
    return []


def authorize(ledger, data, config):
    t = ledger.get('tunnels', data['tunnel'])
    p = ledger.get('portions', data['portion'])
    start, end = second(data['start']), second(data['end'])
    require(data['at'] <= start < end and start >= t['at'], 'INTERVAL_TIME')
    require(not t['occupied'] and not t['interlock'], 'TUNNEL_INTERLOCK')
    ready(p, start)
    require(p['kind'] in {'blend', 'bench', 'pile'} and p['position'] == t['position'], 'POSITION')
    config_at_start = ledger.config(start)
    require(config['id'] == config_at_start['id'] and not any(start < c['effective'] < end
            for c in ledger.rows('configurations').values()), 'SPLIT_AT_CONFIGURATION')
    qualify(ledger, p, config)
    require(not temperature_limits(t['temperature'], config), 'TEMPERATURE_RESTRICTED')
    recovery = data.get('recovery', False)
    require(type(recovery) is bool, 'INVALID_RECOVERY')
    require(not t['limits'] or recovery, 'RECOVERY_REQUIRED')
    witness = text(data['witness'])
    row = dict(id=data['id'], tunnel=t['id'], portion=p['id'], start=start, end=end,
               recovery=recovery, version=config['id'], witness=witness,
               generation=p['generation'], settled=False)
    ledger.put('authorizations', data['id'], row)
    update(ledger, p, start, occupied=data['id'])
    ledger.put('tunnels', t['id'], dict(t, occupied=data['id'], load=p['id'], at=start), True)
    return {'authorization': row}, []


def oxygen(ledger, data, interval, air, config, p):
    claim = number(data['degraded']) if data.get('degraded') is not None else None
    evidence = data.get('oxygen')
    inward = outward = available = None
    reason = 'OXYGEN_MISSING'
    if evidence is not None:
        inward = air * number(evidence['fraction'], high=1) if evidence.get('fraction') is not None else None
        outward = number(evidence['out']) if evidence.get('out') is not None else None
        observed = second(evidence['observed'])
        witness = evidence.get('witness')
        require(witness is None or isinstance(witness, str), 'MISSING_TEXT')
        if witness is None or not witness.strip():
            reason = 'OXYGEN_WITNESS_MISSING'
        elif evidence['segment'] != interval['id'] or not interval['start'] <= observed <= data['at']:
            reason = 'OXYGEN_WRONG_SEGMENT'
        elif inward is not None and outward is not None:
            if outward > inward:
                reason = 'OXYGEN_RANGE'
            else:
                available = inward - outward
                reason = None
        ledger.put('oxygen_readings', evidence['id'], dict(evidence, in_oxygen=inward,
                   out_oxygen=outward, usable=reason is None, seq=ledger.seq))
    if not reason:
        if claim is None:
            reason = 'DEGRADATION_UNKNOWN'
        elif claim > totals(p['parts'])['b']:
            reason = 'DEGRADATION_STOCK'
        elif config['oxygen_rate'] * claim > available:
            reason = 'OXYGEN_INSUFFICIENT'
    result = dict(claim=claim, confirmed=None if reason else claim, in_oxygen=inward,
                  out_oxygen=outward, available=available,
                  supported_max=available / config['oxygen_rate'] if available is not None else None,
                  stock_max=totals(p['parts'])['b'])
    if reason:
        ledger.put('disputes', 'oxygen:' + interval['id'], dict(result, reason=reason))
    reasons = [reason] if reason else []
    if available is not None and outward < config['oxygen_min']:
        reasons.append('OXYGEN_RESIDUAL_LOW')
    return result, reasons


def water(ledger, data, interval, parts):
    raw = data.get('water', {})
    measured = {}
    for leg in ('added', 'returned', 'evaporated'):
        item = raw.get(leg) or {}
        measured[leg] = number(item['mass']) if item.get('mass') is not None else None
    a, c, e = (measured[key] for key in ('added', 'returned', 'evaporated'))
    evidence = all(value is not None and isinstance(raw[key].get('witness'), str)
                   and raw[key]['witness'].strip() for key, value in measured.items())
    reservoir = None
    if c:
        reservoir = ledger.get('exhaust_water', raw['returned'].get('reservoir'), False)
        evidence = evidence and reservoir and reservoir['balance'] >= c
    if e:
        name = raw['evaporated'].get('reservoir')
        evidence = evidence and isinstance(name, str) and bool(name.strip())
    valid = bool(evidence and totals(parts)['w'] + a + c >= e)
    result = dict(measured=measured, evidence=raw, posted=valid)
    if not valid:
        ledger.put('disputes', f"water:{interval}:{ledger.seq}", result)
        return parts, result
    if c:
        drawn, left = split(reservoir['parts'], dict(b=0, i=0, w=c))
        ledger.put('exhaust_water', raw['returned']['reservoir'],
                   dict(balance=reservoir['balance'] - c, parts=left), True)
        merge(parts, drawn)
    if a:
        parts[f'water:{interval}'] = dict(b=0, i=0, w=a, c=0, n=0)
    if e:
        name = raw['evaporated']['reservoir']
        drawn, parts = split(parts, dict(b=0, i=0, w=e))
        pool = ledger.get('exhaust_water', name, False) or dict(balance=0, parts={})
        ledger.put('exhaust_water', name, dict(balance=pool['balance'] + e,
                   parts=merge(pool['parts'], drawn)), True)
    return parts, result


def settle(ledger, data, config):
    segment = ledger.get('authorizations', data['segment'])
    t = ledger.get('tunnels', segment['tunnel'])
    p = ledger.get('portions', segment['portion'])
    at = data['at']
    require(not segment['settled'] and p['occupied'] == segment['id'] == t['occupied'], 'NOT_OCCUPIED')
    require(segment['start'] < at <= segment['end'], 'INTERVAL_TIME')
    require(config['id'] == segment['version'] or (at == segment['end'] and
            ledger.config(at - 1)['id'] == segment['version']), 'SPLIT_AT_CONFIGURATION')
    config = ledger.config(segment['start'])
    witness = text(data['witness'])
    status = data['status']
    require(status in {'complete', 'interrupted'} and (status == 'interrupted' or at == segment['end']),
            'INVALID_SEGMENT_STATUS')
    air, energy, loss = (number(data[k]) for k in ('air', 'energy', 'heat_loss'))
    fragments = _validate_fragments(data, segment)
    reaction, reasons = oxygen(ledger, data, segment, air, config, p)
    d = reaction['confirmed']
    parts = {s: row.copy() for s, row in p['parts'].items()}
    if d:
        gas, parts = split(parts, dict(b=d, i=0, w=0))
        ledger.put('gas_entries', segment['id'], dict(mass=d, parts=gas))
    parts, legs = water(ledger, data, segment['id'], parts)
    release = config['heat_rate'] * d if d is not None else None
    evap = legs['measured']['evaporated']
    latent = config['latent'] * evap if evap is not None and legs['posted'] else None
    net = release - latent - loss if release is not None and latent is not None else None
    delta = 1000 * net / config['capacity'] if net is not None else None
    temp = t['temperature'] + delta if t['temperature'] is not None and delta is not None else None
    if not legs['posted']:
        reasons.append('WATER_DISPUTED')
    if status == 'interrupted':
        reasons.append('INTERRUPTED')
    reasons.extend(temperature_limits(temp, config))
    row = dict(segment, end=at, status=status, air=air, energy=energy, oxygen=reaction,
               actual_witness=witness, reasons=reasons, settled=True,
               heat_epoch=p['heat_epoch'],
               fragments=[item['id'] for item in fragments],
               fragment_seconds=sum(item['end'] - item['start'] for item in fragments))
    balance = dict(water=legs, release=release, latent=latent, loss=loss, net=net,
                   delta=delta, old_temperature=t['temperature'], temperature=temp)
    ledger.put('aeration_intervals', segment['id'], row)
    for item in fragments:
        ledger.put('heat_fragments', item['id'], item)
    ledger.put('heat_moisture_balances', segment['id'], balance)
    ledger.put('authorizations', segment['id'], dict(segment, settled=True), True)
    updated = update(ledger, p, at, parts, renew=parts != p['parts'], occupied=None,
                     water_pending=None if legs['posted'] else segment['id'])
    ledger.put('tunnels', t['id'], dict(t, at=at, occupied=None, limits=reasons, temperature=temp,
                                       energy=t['energy'] + energy, air=t['air'] + air), True)
    return dict(interval=row, balance=balance, portion=updated), reasons


def reconcile(ledger, data, config):
    segment = ledger.get('aeration_intervals', data['segment'])
    p = ledger.get('portions', segment['portion'])
    require(p['water_pending'] == segment['id'] and data['at'] >= p['at'], 'NO_PENDING_WATER')
    text(data['witness'])
    balance = ledger.get('heat_moisture_balances', segment['id'])
    previous = balance.get('last_water_attempt', balance['water'])
    evidence = dict(previous['evidence'], **data['water'])
    parts, legs = water(ledger, dict(data, water=evidence), segment['id'],
                        {s: row.copy() for s, row in p['parts'].items()})
    if not legs['posted']:
        ledger.put('heat_moisture_balances', segment['id'],
                   dict(balance, last_water_attempt=legs), True)
        return {'water': legs}, ['WATER_DISPUTED']
    ledger.put('heat_moisture_balances', segment['id'], dict(balance, reconciled=legs), True)
    return {'water': legs, 'portion': update(ledger, p, data['at'], parts,
            renew=parts != p['parts'], water_pending=None)}, []


def observe(ledger, data, config):
    observed = second(data['observed'])
    require(observed <= data['at'], 'OBSERVATION_FUTURE')
    text(data['witness'])
    if 'oxygen' in data:
        segment = ledger.get('aeration_intervals', data['segment'])
        evidence = data['oxygen']
        row = dict(segment=data['segment'], observed=observed, witness=data['witness'],
                   fraction=number(evidence['fraction'], high=1) if evidence.get('fraction') is not None else None,
                   out=number(evidence['out']) if evidence.get('out') is not None else None,
                   usable=False, late=True, seq=ledger.seq,
                   matches=segment['start'] <= observed <= segment['end'])
        ledger.put('oxygen_readings', data['id'], row)
        return {'oxygen': row}, ['OXYGEN_LATE']
    t = ledger.get('tunnels', data['tunnel'])
    require(not t['occupied'] and data['at'] >= t['at'], 'TUNNEL_INTERLOCK')
    p = ledger.get('portions', data['portion'])
    require(not p['occupied'] and p['position'] == t['position'], 'POSITION')
    value = temperature(data['temperature'])
    generation = second(data['generation'])
    valid = generation == p['generation'] and observed >= max(p['formed'], t['at'])
    row = dict(id=data['id'], portion=p['id'], tunnel=t['id'], generation=generation,
               observed=observed, witness=data['witness'], temperature=value, valid=valid, seq=ledger.seq)
    ledger.put('temperature_observations', data['id'], row)
    if valid:
        ledger.put('tunnels', t['id'], dict(t, at=data['at'], temperature=value, load=p['id']), True)
    return {'observation': row}, temperature_limits(value, config) if valid else ['STALE_OBSERVATION']


COMMANDS = {'tunnel register': register, 'tunnel authorize': authorize, 'tunnel settle': settle,
            'tunnel observe': observe, 'tunnel reconcile-water': reconcile,
            'tunnel treat': treat}
