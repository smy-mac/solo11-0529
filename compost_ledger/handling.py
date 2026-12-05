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
    # A physical turn starts a fresh heat epoch for every piece it leaves behind:
    # neither the remainder nor the moved pile may lean on evidence of the old heap.
    epoch = p['heat_epoch'] + (1 if p['treatment'] else 0)
    old = update(ledger, p, data['at'], left, renew=True, heat_epoch=epoch,
                 screened_epoch=None if p['treatment'] else p['screened_epoch'])
    new = make_portion(ledger, data, 'pile', taken, treatment=p['treatment'],
                       heat_epoch=epoch)
    ledger.put('turning_receipts', data['action_id'], row)
    return {'turn': row, 'remainder': old, 'portion': new}, []


def gate(ledger, p, at, config):
    """Strict signing: only an explicit treatment requirement passes, and only when
    this heap's current heat epoch carries a conditional keyed-witness certificate.
    Screening on an already signed epoch keeps that same certificate; a sample
    that was screened and then physically turned must earn a fresh one.
    Costs no material and creates no destination."""
    require(p['treatment'], 'TREATMENT_NOT_ENABLED')
    require(at >= p['at'], 'PHYSICAL_HISTORY')
    same_epoch = [row for row in ledger.rows('heat_certificates').values()
                  if row['portion'] == p['id'] and row['epoch'] == p['heat_epoch']]
    signed = [row for row in same_epoch if row['status'] == 'conditional']
    if not signed:
        # A conflict or a short relation is never read as an unconditional pass.
        for status, reason in (('conflict', 'TREATMENT_CONFLICT'),
                               ('insufficient', 'TREATMENT_INSUFFICIENT')):
            if any(row['status'] == status for row in same_epoch):
                require(False, reason)
        require(False, 'TREATMENT_REQUIRED')
    signature = 'inherited' if p['screened_epoch'] == p['heat_epoch'] else 'conditional'
    return signature, signed


def heat_summary(certificates, signature):
    return {'signature': signature, 'certificates': [
        {'id': item.get('id'), 'epoch': item['epoch'], 'generation': item['generation'],
         'threshold': item['threshold'], 'seconds': item['seconds'],
         'relations': [{'offsets': relation['offsets'],
                        'windows': relation['windows'],
                        'longest': relation['longest']}
                       for relation in item['relations']]}
        for item in certificates]}


def screen(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    require(p['kind'] in {'blend', 'bench', 'pile'}, 'INVALID_KIND')
    work = text(data['id'])
    old = ledger.get('screening_lots', work, False)
    signature, certificates = None, []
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
        if p['treatment']:
            signature, certificates = gate(ledger, p, data['at'], config)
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
               treatment=p['treatment'], epoch=p['heat_epoch'], signature=signature,
               certificates=[item.get('id') for item in certificates],
               heat=heat_summary(certificates, signature) if p['treatment'] else None,
               status='disputed' if reasons else 'settled')
    if reasons:
        update(ledger, p, data['at'], locked=work)
        ledger.put('disputes', 'screen:' + data['action_id'], row)
    else:
        update(ledger, p, data['at'], remaining, renew=True, locked=None,
               screened_epoch=p['heat_epoch'])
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
            row['destinations'][kind] = make_portion(ledger, location, kind, parts,
                                                     treatment=p['treatment'],
                                                     heat_epoch=p['heat_epoch'])['id']
    ledger.put('screening_lots', work, row, replace=old is not None)
    return {'screening': row}, reasons
