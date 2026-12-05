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


INTAKE_LIMIT = 8


def complete_matchings(candidates):
    """Every simultaneously valid pairing of loaded tickets to empty tickets."""
    order = sorted(candidates, key=lambda ticket: (len(candidates[ticket]), ticket))
    used, current, found = set(), {}, []

    def walk(index):
        if index == len(order):
            found.append(dict(current))
            return
        ticket = order[index]
        for empty in candidates[ticket]:
            if empty not in used:
                used.add(empty)
                current[ticket] = empty
                walk(index + 1)
                del current[ticket]
                used.remove(empty)

    walk(0)
    return found


def confirmed_net(batch, tickets):
    """Net weight jointly confirmed for `tickets`: the per-matching sum of each
    truck's own net weight, identical under every complete matching. Never the
    sum of per-truck minimums."""
    found = complete_matchings(batch['candidates'])
    if not found:
        return None
    loaded, empty = batch['loaded'], batch['empty']
    sums = {sum(loaded[ticket]['gross'] - empty[pairing[ticket]] for ticket in tickets)
            for pairing in found}
    return sums.pop() if len(sums) == 1 else None


def composition(row):
    return (row['supplier'], row['moisture'], row['degradable'], row['c'], row['n'])


def advise(batch):
    """Daily recommendation for the receiver. Derived only; never posts anything."""
    loaded = batch['loaded']
    pending = sorted(ticket for ticket in loaded if batch['status'][ticket] == 'pending')
    confirmed = {ticket: confirmed_net(batch, [ticket]) for ticket in pending}
    postable = [ticket for ticket in pending if confirmed[ticket] is not None]
    groups = {}
    for ticket in pending:
        if confirmed[ticket] is None:
            groups.setdefault(composition(loaded[ticket]), []).append(ticket)
    combinable, waiting = [], []
    for key in sorted(groups):
        members = sorted(groups[key])
        net = confirmed_net(batch, members)
        if net is None:
            waiting.extend(members)
        else:
            trucks = [loaded[ticket]['truck'] for ticket in members]
            combinable.append(dict(tickets=members, trucks=trucks, net=net,
                                   gives_up='分车领用：' + '、'.join(trucks)))
    note = intake_note(batch, postable, confirmed, combinable, waiting)
    return dict(postable=postable, combinable=combinable, waiting=sorted(waiting), note=note)


def intake_note(batch, postable, confirmed, combinable, waiting):
    loaded = batch['loaded']
    parts = []
    if postable:
        trucks = '、'.join(loaded[ticket]['truck'] for ticket in postable)
        amount = sum(confirmed[ticket] for ticket in postable)
        parts.append(f'可先独立过账{trucks}（当班可领 {amount} g）')
    for group in combinable:
        trucks = '、'.join(group['trucks'])
        parts.append(f"{trucks}只能共同确认净重（合计 {group['net']} g）：留在各自接料位等补证"
                     f'可保留分车领用，当班必须领用则凭具名实合仓报送联合入库，'
                     f'放弃{trucks}分车领用')
    if waiting:
        trucks = '、'.join(loaded[ticket]['truck'] for ticket in waiting)
        parts.append(f'{trucks}净重待补证确认，原地等待')
    return '；'.join(parts) if parts else '本批净料已全部入库'


def intake(ledger, data, config):
    witness = text(data['witness'])
    loaded_entries, empty_entries = data['loaded'], data['empty']
    require(isinstance(loaded_entries, list) and isinstance(empty_entries, list), 'INVALID_TICKETS')
    require(1 <= len(loaded_entries) <= INTAKE_LIMIT, 'BATCH_SIZE')
    require(len(loaded_entries) == len(empty_entries), 'TICKET_COUNT_MISMATCH')
    loaded, empty = {}, {}
    for entry in loaded_entries:
        ticket = text(entry['ticket'])
        require(ticket not in loaded and ticket not in empty, 'DUPLICATE_TICKET')
        gross = number(entry['gross'])
        require(gross > 0, 'NONPOSITIVE_GROSS')
        candidates = entry['candidates']
        require(isinstance(candidates, list) and candidates, 'INVALID_CANDIDATES')
        candidates = [text(candidate) for candidate in candidates]
        require(len(set(candidates)) == len(candidates), 'INVALID_CANDIDATES')
        c, n = number(entry['c'], high=1), number(entry['n'], high=1)
        require(c + n <= 1, 'CARBON_NITROGEN_SUM')
        loaded[ticket] = dict(truck=text(entry['truck']), gross=gross,
                              supplier=text(entry['supplier']),
                              moisture=number(entry['moisture'], high=1),
                              degradable=number(entry['degradable'], high=1), c=c, n=n,
                              position=text(entry['position']), candidates=candidates)
    for entry in empty_entries:
        ticket = text(entry['ticket'])
        require(ticket not in empty and ticket not in loaded, 'DUPLICATE_TICKET')
        empty[ticket] = number(entry['tare'])
    for row in loaded.values():
        for candidate in row['candidates']:
            require(candidate in empty, 'UNKNOWN_TICKET')
            require(row['gross'] - empty[candidate] > 0, 'NONPOSITIVE_NET')
    tickets = set(loaded) | set(empty)
    for other in ledger.rows('intake_batches').values():
        require(not tickets & (set(other['loaded']) | set(other['empty'])), 'TICKET_BATCH_CONFLICT')
    candidates = {ticket: list(row['candidates']) for ticket, row in loaded.items()}
    require(complete_matchings(candidates), 'NO_COMPLETE_MATCHING')
    batch = dict(id=text(data['id']), at=data['at'], witness=witness,
                 loaded={ticket: {key: value for key, value in row.items() if key != 'candidates'}
                         for ticket, row in loaded.items()},
                 empty=empty, candidates=candidates, evidence=[], facts=[],
                 net=sum(row['gross'] for row in loaded.values()) - sum(empty.values()),
                 status={ticket: 'pending' for ticket in loaded})
    batch['advice'] = advise(batch)
    ledger.put('intake_batches', batch['id'], batch)
    return {'batch': batch, 'advice': batch['advice']}, []


def intake_evidence(ledger, data, config):
    batch = ledger.get('intake_batches', data['batch'])
    require(data['at'] >= batch['at'], 'PHYSICAL_HISTORY')
    witness = text(data['witness'])
    pairs, excludes = data.get('pairs', []), data.get('excludes', [])
    require(isinstance(pairs, list) and isinstance(excludes, list) and (pairs or excludes),
            'NO_EVIDENCE')
    candidates = {ticket: list(held) for ticket, held in batch['candidates'].items()}
    for pair in pairs:
        loaded_ticket, empty_ticket = text(pair['loaded']), text(pair['empty'])
        require(loaded_ticket in batch['loaded'] and empty_ticket in batch['empty'],
                'UNKNOWN_TICKET')
        require(empty_ticket in candidates[loaded_ticket], 'UNKNOWN_PAIR')
        candidates[loaded_ticket] = [empty_ticket]
        for other, held in candidates.items():
            if other != loaded_ticket and empty_ticket in held:
                held.remove(empty_ticket)
    for pair in excludes:
        loaded_ticket, empty_ticket = text(pair['loaded']), text(pair['empty'])
        require(loaded_ticket in batch['loaded'] and empty_ticket in batch['empty'],
                'UNKNOWN_TICKET')
        require(empty_ticket in candidates[loaded_ticket], 'UNKNOWN_PAIR')
        candidates[loaded_ticket].remove(empty_ticket)
    require(complete_matchings(candidates), 'NO_COMPLETE_MATCHING')
    record = dict(id=text(data['id']), at=data['at'], witness=witness, pairs=pairs,
                  excludes=excludes)
    batch = dict(batch, candidates=candidates, evidence=batch['evidence'] + [record])
    batch['advice'] = advise(batch)
    ledger.put('intake_batches', batch['id'], batch, True)
    return {'batch': batch, 'advice': batch['advice']}, []


def intake_post(ledger, data, config):
    batch = ledger.get('intake_batches', data['batch'])
    require(data['at'] >= batch['at'], 'PHYSICAL_HISTORY')
    witness = text(data['witness'])
    tickets = data['tickets']
    require(isinstance(tickets, list) and tickets, 'NO_TICKETS')
    tickets = [text(ticket) for ticket in tickets]
    require(len(set(tickets)) == len(tickets), 'DUPLICATE_TICKET')
    for ticket in tickets:
        require(ticket in batch['loaded'], 'UNKNOWN_TICKET')
        require(batch['status'][ticket] == 'pending', 'TICKET_ALREADY_POSTED')
    combine = data.get('combine')
    rows = [batch['loaded'][ticket] for ticket in tickets]
    if len(tickets) > 1:
        require(isinstance(combine, dict), 'COMBINE_REQUIRED')
        combine = dict(silo=text(combine['silo']), witness=text(combine['witness']))
        require(all(composition(row) == composition(rows[0]) for row in rows), 'MIXED_SOURCES')
    else:
        require(combine is None, 'UNEXPECTED_COMBINE')
    net = confirmed_net(batch, tickets)
    require(net is not None, 'NET_UNCONFIRMED')
    first = rows[0]
    moisture, degradable, c, n = (first[key] for key in ('moisture', 'degradable', 'c', 'n'))
    dry = net * (1 - moisture)
    amounts = dict(b=dry * degradable, i=dry * (1 - degradable), w=net * moisture)
    trucks = [row['truck'] for row in rows]
    if combine:
        source = f"{batch['id']}:joint:{'+'.join(trucks)}"
        position = combine['silo']
    else:
        source = f"{batch['id']}:{trucks[0]}"
        position = first['position']
    parts = {source: dict(amounts, c=c, n=n)}
    ledger.put('openings', source, dict(id=data['id'], kind='feed', parts=parts, at=data['at'],
                                        witness=witness))
    posting = dict(id=data['id'], at=data['at'], position=position, witness=witness)
    p = make_portion(ledger, posting, 'feed', parts)
    lot = dict(p, original_mass=net, moisture=moisture, degradable=degradable,
               source=source, opening_amounts=amounts)
    ledger.put('feed_lots', p['id'], lot, True)
    fact = dict(id=text(data['id']), batch=batch['id'],
                kind='joint' if combine else 'single', tickets=tickets, trucks=trucks,
                covers=[dict(ticket=ticket, truck=row['truck'],
                             net=confirmed_net(batch, [ticket]))
                        for ticket, row in zip(tickets, rows)],
                net=net, portion=p['id'], source=source, at=data['at'], witness=witness,
                combine=combine)
    ledger.put('intake_facts', fact['id'], fact)
    status = {**batch['status'], **{ticket: 'posted' for ticket in tickets}}
    batch = dict(batch, status=status, facts=batch['facts'] + [fact['id']])
    batch['advice'] = advise(batch)
    ledger.put('intake_batches', batch['id'], batch, True)
    return {'portion': p, 'fact': fact, 'advice': batch['advice']}, []


COMMANDS = {'blend register': register, 'blend plan': plan, 'blend charge': charge,
            'blend survey': survey, 'blend intake': intake,
            'blend intake-evidence': intake_evidence, 'blend intake-post': intake_post}
