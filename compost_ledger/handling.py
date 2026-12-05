from . import bagging
from .model import (COMPONENTS, config_register, make_portion, mass, opening, ready,
                    split, totals, update, vector)
from .store import require, text


def register(ledger, data, config):
    if 'rules' in data:
        return config_register(ledger, data)
    kind = data['kind']
    require(kind in {'pile', 'product'}, 'INVALID_KIND')
    p = opening(ledger, data, kind, vector(data['amounts']))
    return {'portion': p}, []


def turn(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    ready(p, data['at'])
    require(p['kind'] in {'blend', 'bench', 'pile'}, 'INVALID_KIND')
    witness, position = text(data['witness']), text(data['position'])
    require(position != p['position'], 'SAME_POSITION')
    if 'source_amounts' in data:
        taken, left = {}, p['parts'].copy()
        for name, amounts in data['source_amounts'].items():
            require(name in left, 'UNKNOWN_SOURCE')
            transfer, remainder = split({name: left.pop(name)}, vector(amounts))
            taken.update(transfer)
            left.update(remainder)
    else:
        taken, left = split(p['parts'], vector(data['amounts']))
    require(mass(taken) > 0, 'EMPTY_TRANSFER')
    row = dict(source=p['id'], source_position=p['position'], position=position,
               target=data['id'], parts=taken, witness=witness, at=data['at'])
    planned = data.get('plan', False)
    require(type(planned) is bool, 'INVALID_PLAN')
    if planned:
        ledger.put('turning_plans', data['id'], row)
        return {'plan': row}, []
    old = update(ledger, p, data['at'], left, renew=True)
    new = make_portion(ledger, data, 'pile', taken)
    ledger.put('turning_receipts', data['action_id'], row)
    return {'turn': row, 'remainder': old, 'portion': new}, []


def screen(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    require(p['kind'] in {'blend', 'bench', 'pile'}, 'INVALID_KIND')
    work = text(data['id'])
    old = ledger.get('screening_lots', work, False)
    if old:
        require(old['status'] == 'disputed' and p['locked'] == work and
                p['id'] == old['portion'] and data.get('corrects') == old['evidence'], 'INVALID_CORRECTION')
        ready(dict(p, locked=None), data['at'])
        amounts = old['input']
        if 'input' in data:
            require(vector(data['input']) == amounts, 'CHANGED_SCREEN_INPUT')
    else:
        ready(p, data['at'])
        require('corrects' not in data, 'UNKNOWN_CORRECTION')
        amounts = vector(data['input']) if 'input' in data else totals(p['parts'])
    incoming, remaining = split(p['parts'], amounts)
    require(mass(incoming) > 0, 'EMPTY_SCREEN_INPUT')
    bag_spec = bagging.parse_bagging(data)
    if bag_spec is not None:
        return settle_bag_screen(ledger, data, p, work, amounts, incoming,
                                 remaining, bag_spec, old)
    names = ('product', 'return', 'loss')
    outputs = {kind: vector(data['outputs'][kind]) for kind in names}
    witnesses = {kind: text(data['outputs'][kind]['witness']) for kind in names}
    delta = {key: amounts[key] - sum(item[key] for item in outputs.values()) for key in COMPONENTS}
    reasons = ['SCREEN_' + key.upper() + '_IMBALANCE' for key in COMPONENTS if delta[key]]
    if sum(outputs['loss'].values()) and not (isinstance(data.get('loss_reason'), str)
                                              and data['loss_reason'].strip()):
        reasons.append('SCREEN_LOSS_UNEXPLAINED')
    row = dict(portion=p['id'], at=data['at'], input=amounts, outputs=outputs,
               delta=delta, evidence=data['action_id'], witnesses=witnesses,
               corrects=data.get('corrects'), loss_reason=data.get('loss_reason'),
               status='disputed' if reasons else 'settled')
    if reasons:
        update(ledger, p, data['at'], locked=work)
        ledger.put('disputes', 'screen:' + data['action_id'], row)
    else:
        update(ledger, p, data['at'], remaining, renew=True, locked=None)
        row['destinations'] = {}
        row['contributions'] = {}
        for kind in names:
            parts, incoming = split(incoming, outputs[kind])
            row['contributions'][kind] = parts
            if not parts:
                continue
            destination = data['outputs'][kind]
            location = dict(id=destination.get('id', f'{work}:{kind}'),
                            position=destination.get('position', f'{work}:{kind}'),
                            at=data['at'], witness=witnesses[kind])
            row['destinations'][kind] = make_portion(ledger, location, kind, parts)['id']
    ledger.put('screening_lots', work, row, replace=old is not None)
    return {'screening': row}, reasons


def settle_bag_screen(ledger, data, p, work, amounts, incoming, remaining, spec, old):
    """Explicit bag notation: whole pile -> 2..6 weighed bags, no return/loss.

    Three-component closure reuses the SCREEN_*_IMBALANCE dispute/correction
    path.  Only after closure do the named co-weighing witnesses have to be
    simultaneously satisfiable; a conflict raises BAG_WITNESS_CONFLICT before
    any material is deducted or any bag portion is created.
    """
    at = data['at']
    # Bag notation covers the whole screened pile with no return or loss leg.
    legacy_outputs = data.get('outputs')
    if isinstance(legacy_outputs, dict):
        for kind in ('return', 'loss'):
            if kind in legacy_outputs and mass(vector(legacy_outputs[kind])) > 0:
                require(False, 'BAG_RETURN_LOSS_UNSUPPORTED')
    require(amounts == totals(p['parts']), 'BAG_WHOLE_PILE_ONLY')

    source_key = spec['source']
    require(source_key in incoming, 'UNKNOWN_BAG_SOURCE')
    source_grams = incoming[source_key]['b']

    gaps = {key: amounts[key] - sum(bag['amounts'][key] for bag in spec['bags'])
            for key in COMPONENTS}
    reasons = ['SCREEN_' + key.upper() + '_IMBALANCE' for key in COMPONENTS if gaps[key]]

    witness_keys = []
    for witness in spec['witnesses']:
        key = witness['id'] or f"{work}:w{witness['index'] + 1}"
        witness['key'] = key
        witness_keys.append(key)

    # Closure is checked first; only a closed weighing is checked against the
    # co-weighing witness system.  A contradictory evidence set is recorded as a
    # screen dispute (distinct BAG_WITNESS_CONFLICT code) exactly like an
    # imbalance: the source pile stays undeducted and no bag is minted.
    analysis = None
    if not reasons:
        analysis = bagging.analyze_spec(spec, source_grams)
        if not analysis['feasible']:
            reasons.append('BAG_WITNESS_CONFLICT')

    row = dict(portion=p['id'], at=at, input=amounts, mode='bags',
               bagging=spec, delta=gaps, evidence=data['action_id'],
               corrects=data.get('corrects'),
               status='disputed' if reasons else 'settled', reasons=reasons)

    if reasons:
        # Weighing or evidence does not settle: lock the source pile and keep
        # the submission as a disputable lot so a corrects submission can close
        # it.  No material is deducted and no bags are generated.
        update(ledger, p, at, locked=work)
        ledger.put('disputes', 'screen:' + data['action_id'], row)
        ledger.put('screening_lots', work, row, replace=old is not None)
        return {'screening': row}, reasons

    # Closure and witness system both hold: deduct the whole input pile and
    # mint one verifiable product portion per bag.  The per-source parts used
    # for the portions are the pro-rata book split (uniform within a bag); the
    # true between-bag source allocation stays the stored feasible relation.
    update(ledger, p, at, remaining, renew=True, locked=None)
    bag_rows, destinations, contributions = [], {}, {}
    for bag in spec['bags']:
        book_parts, _ = split(incoming, bag['amounts'])
        contributions[bag['id']] = book_parts
        position = bag['position'] or f'{work}:{bag["id"]}'
        location = dict(id=bag['id'], position=position, at=at, witness=bag['witness'])
        portion_id = make_portion(ledger, location, 'product', book_parts,
                                  screen_work=work, bag_mode=True,
                                  bag_source=source_key)['id']
        destinations[bag['id']] = portion_id
        bag_rows.append(dict(id=bag['id'], portion=portion_id, witness=bag['witness'],
                             position=position, amounts=bag['amounts']))

    row.update(status='settled', destinations=destinations, bags=bag_rows,
               contributions=contributions,
               allocation=dict(source=source_key, source_grams=source_grams,
                               ranges=analysis['ranges'], witness_keys=witness_keys,
                               feasible=True))
    ledger.put('screening_lots', work, row, replace=old is not None)
    return {'screening': row}, []
