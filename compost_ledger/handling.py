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
