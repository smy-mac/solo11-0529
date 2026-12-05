from fractions import Fraction

from . import baskets
from .blend import qualify
from .model import (COMPONENTS, config_register, make_portion, mass, opening, ready,
                    split, totals, update, vector)
from .store import Rejected, number, require, text


def register(ledger, data, config):
    if 'rules' in data:
        return config_register(ledger, data)
    kind = data['kind']
    require(kind in {'pile', 'product'}, 'INVALID_KIND')
    p = opening(ledger, data, kind, vector(data['amounts']))
    result = {'portion': p}
    if 'baskets' in data:
        group, registered = baskets.register_baskets(
            ledger, dict(data, id=text(data['basket_group'])), p)
        p = update(ledger, p, data['at'], basket_group=group['id'])
        result = {'portion': p, 'basket_group': group, 'baskets': registered}
    return result, []


def _basket_move(ledger, data, p, position, witness):
    group = baskets.group_of(ledger, p)
    require(group is not None, 'BASKET_GROUP_REQUIRED')
    registered = set(ledger.get('basket_groups', group['id'])['baskets'])
    listed = [text(basket_id) for basket_id in data['baskets']]
    require(listed and len(listed) == len(set(listed)), 'BASKET_LIST')
    require(set(listed) <= registered and set(listed) <= set(group['baskets']),
            'BASKET_NOT_AT_PILE')
    moved_mass = {key: Fraction(0) for key in COMPONENTS}
    moved_parts = {}
    for basket_id in listed:
        basket = ledger.get('baskets', basket_id)
        require(basket['portion'] == p['id'], 'BASKET_NOT_AT_PILE')
        for key in COMPONENTS:
            moved_mass[key] += basket['mass'][key]
        source = basket['source']
        if source not in moved_parts:
            moved_parts[source] = dict(b=0, i=0, w=0, c=basket['c'], n=basket['n'])
        for key in COMPONENTS:
            moved_parts[source][key] += basket['mass'][key]
    # The handed scale ticket must match the listed whole baskets exactly,
    # component by component.  One gram short or a basket already moved away
    # rejects the whole action.
    require(moved_mass == vector(data['amounts']), 'BASKET_MOVE_MASS')
    remaining_mass = totals(p['parts'])
    require(all(0 <= remaining_mass[key] - moved_mass[key] for key in COMPONENTS),
            'INSUFFICIENT_BALANCE')
    return group, listed, moved_parts, moved_mass


def turn(ledger, data, config):
    p = ledger.get('portions', data['portion'])
    ready(p, data['at'])
    require(p['kind'] in {'blend', 'bench', 'pile'}, 'INVALID_KIND')
    witness, position = text(data['witness']), text(data['position'])
    require(position != p['position'], 'SAME_POSITION')
    planned = data.get('plan', False)
    require(type(planned) is bool, 'INVALID_PLAN')
    basket_move = 'baskets' in data
    if basket_move:
        group, listed, taken, moved_mass = _basket_move(ledger, data, p, position, witness)
        row = dict(source=p['id'], source_position=p['position'], position=position,
                   target=data['id'], parts=taken, witness=witness, at=data['at'],
                   basket_group=group['id'], baskets=list(listed), basket_move=True,
                   moved_mass=moved_mass)
        if planned:
            # A plan only names the baskets intended to move; no basket changes
            # hands until the matching actual turn is accepted.
            ledger.put('turning_plans', data['id'], row)
            return {'plan': row}, []
        left_parts = {source: row_parts.copy() for source, row_parts in p['parts'].items()}
        for source, taken_row in taken.items():
            for key in COMPONENTS:
                left_parts[source][key] -= taken_row[key]
        left_parts = {source: row_parts for source, row_parts in left_parts.items()
                      if any(row_parts[key] for key in COMPONENTS)}
        # Whole baskets move without loosening or compaction: the group and its
        # volume readings stay valid across the move, on both resulting piles.
        old = update(ledger, p, data['at'], left_parts, renew=True,
                     basket_group=group['id'] if left_parts else None)
        new = make_portion(ledger, data, 'pile', taken, basket_group=group['id'])
        for basket_id in listed:
            basket = ledger.get('baskets', basket_id)
            ledger.put('baskets', basket_id, dict(basket, portion=new['id']), True)
        # The group row keeps the full lineage; the live membership of each
        # pile is resolved through the current portion on each basket row.
        ledger.put('turning_receipts', data['action_id'], row)
        return {'turn': row, 'remainder': old, 'portion': new}, []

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
    if planned:
        ledger.put('turning_plans', data['id'], row)
        return {'plan': row}, []
    # Ordinary turning rebuilds the material: old volume readings cannot serve
    # as fresh structure evidence on either side.
    old = update(ledger, p, data['at'], left, renew=True)
    new = make_portion(ledger, data, 'pile', taken)
    ledger.put('turning_receipts', data['action_id'], row)
    return {'turn': row, 'remainder': old, 'portion': new}, []


def _measure_sides(ledger, data):
    sides = data['sides']
    require(isinstance(sides, list) and len(sides) == 2 and
            all(isinstance(side, dict) and 'portion' in side and 'baskets' in side
                for side in sides), 'MEASURE_SIDES')
    resolved = []
    for side in sides:
        portion = ledger.get('portions', text(side['portion']))
        ready(portion, data['at'])
        group = baskets.group_of(ledger, portion)
        require(group is not None, 'BASKET_GROUP_REQUIRED')
        basket_ids = [text(basket_id) for basket_id in side['baskets']]
        require(len(basket_ids) == len(set(basket_ids)) and basket_ids and
                all(ledger.get('baskets', basket_id)['portion'] == portion['id']
                    for basket_id in basket_ids), 'BASKET_NOT_AT_PILE')
        resolved.append(dict(portion=portion['id'], position=portion['position'],
                             baskets=basket_ids))
    require(resolved[0]['portion'] != resolved[1]['portion'], 'MEASURE_SAME_PILE')
    threshold = number(data['threshold'])
    require(threshold > 0, 'ZERO_VOLUME')
    return resolved, threshold


def measure_plan(ledger, data, config):
    """Recommend the one measurement worth the single available work station."""
    sides, threshold = _measure_sides(ledger, data)
    policy = data.get('policy', 'at_least_one')
    require(policy in {'at_least_one', 'both'}, 'MEASURE_POLICY')
    left, right = sides
    row = dict(id=data['id'], at=data['at'], policy=policy, threshold=threshold,
               sides=sides, status='planned', witness=text(data['witness']))
    if policy == 'at_least_one':
        # Measure one side directly.  A short left side, combined with the
        # shared total reading, can prove the right side reaches the threshold;
        # the actual return still re-runs qualification rather than opening a
        # pile on the recommendation alone.
        row['recommended'] = dict(kind='side', side=left['portion'],
                                  baskets=left['baskets'])
        row['outcomes'] = {
            'reached': {'candidates': [left['portion'], right['portion']],
                        'evidence': [dict(kind='side', portion=left['portion'],
                                          baskets=left['baskets'], reached=True)]},
            'not_reached': {'candidates': [left['portion'], right['portion']],
                            'evidence': [dict(kind='side', portion=left['portion'],
                                              baskets=left['baskets'], reached=False)]}}
    else:
        # A joint fixture can clear both piles at once when every side passes;
        # a negative result only proves at least one side is short, never which
        # one, so no pile can be opened on that outcome alone.
        row['recommended'] = dict(kind='joint', baskets=sorted(
            set(left['baskets']) | set(right['baskets'])))
        row['outcomes'] = {
            'positive': {'candidates': [left['portion'], right['portion']],
                         'evidence': [dict(kind='joint', reached=True,
                                           baskets=row['recommended']['baskets'])]},
            'negative': {'candidates': [],
                         'evidence': [dict(kind='joint', reached=False,
                                           baskets=row['recommended']['baskets'])]}}
    ledger.put('measure_tasks', data['id'], row)
    return {'measure_task': row}, []


def _task_reading_check(ledger, task, reading):
    # The baskets must still sit on the piles named when the task was planned.
    for side in task['sides']:
        for basket_id in side['baskets']:
            require(ledger.get('baskets', basket_id)['portion'] == side['portion'],
                    'BASKET_NOT_AT_PILE')
    require(baskets.check_reading(ledger, reading), 'MEASURE_INCONSISTENT')
    ledger.put('basket_readings', reading['id'], reading)


def measure_actual(ledger, data, config):
    """Redeem an actual measurement return under the same basket evidence rules."""
    task = ledger.get('measure_tasks', data['id'])
    require(task['status'] == 'planned', 'MEASURE_TASK_CLOSED')
    measurement = data['measurement']
    require(measurement['kind'] == task['recommended']['kind'], 'MEASURE_KIND_MISMATCH')
    threshold = task['threshold']
    reading = dict(id=data['action_id'], at=data['at'], witness=text(data['witness']),
                   threshold=threshold, generation=None)
    if measurement['kind'] == 'side':
        side_index = 0 if task['recommended']['side'] == task['sides'][0]['portion'] else 1
        side = task['sides'][side_index]
        require(sorted(text(v) for v in measurement['baskets']) == sorted(side['baskets']),
                'MEASURE_BASKETS')
        reached = bool(measurement['reached'])
        reading.update(kind='side', portion=side['portion'], baskets=side['baskets'],
                       reached=reached)
        _task_reading_check(ledger, task, reading)
        outcome_key = 'reached' if reached else 'not_reached'
    else:
        expected = sorted(task['recommended']['baskets'])
        require(sorted(text(v) for v in measurement['baskets']) == expected,
                'MEASURE_BASKETS')
        reached = bool(measurement['reached'])
        reading.update(kind='joint', baskets=expected, reached=reached)
        _task_reading_check(ledger, task, reading)
        outcome_key = 'positive' if reached else 'negative'
    outcome = task['outcomes'][outcome_key]
    # Re-adjudicate every candidate under the current evidence; a pile opens
    # only when its own qualification passes, never from the dispatch advice.
    confirmations = [_confirmation(ledger, portion_id, config, [reading['id']])
                     for portion_id in outcome['candidates']]
    task = dict(task, status='completed', reading=reading['id'],
                opened=[item['portion'] for item in confirmations
                        if item['decision'] == 'confirmed'],
                outcome=outcome)
    ledger.put('measure_tasks', data['id'], task, True)
    # A negative joint fixture proves at least one side is short but never
    # which one, so it cannot open a pile and the receipt stays restricted.
    reasons = [] if task['opened'] else ['MEASURE_NO_OPENING']
    return {'measure_task': task, 'confirmations': confirmations}, reasons


def _confirmation(ledger, portion_id, config, reading_ids):
    """Re-run the full basket qualification for one pile after a measurement."""
    p = ledger.get('portions', portion_id)
    try:
        evidence = qualify(ledger, p, config)
        decision, reasons = 'confirmed', []
    except Rejected as error:
        evidence, decision, reasons = None, 'not_confirmed', [str(error)]
    return dict(portion=portion_id, decision=decision, reasons=reasons,
                readings=reading_ids, evidence=evidence)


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


COMMANDS = {'product measure-plan': measure_plan, 'product measure': measure_actual}
