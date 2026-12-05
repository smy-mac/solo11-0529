from itertools import product

from .model import (COMPONENTS, config_register, make_portion, mass, opening, ready,
                    split, totals, update, vector)
from .store import Rejected, number, require, second, text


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


# ---------------------------------------------------------------------------
# Re-screen arrangements (复筛安排)
# ---------------------------------------------------------------------------

MAX_GRADES = 3
MAX_SCENARIOS = 6
VALID_USES = {'A', 'B', 'rework'}


def _v_mass(vector_):
    return sum(vector_.values())


def _trial_vector(data):
    require(isinstance(data, dict), 'INVALID_NUMBER')
    return vector({key: data.get(key, 0) for key in COMPONENTS})


def _parse_outcome(data):
    """Parse one screening pass outcome: the three-component outputs and assay."""
    outputs = {kind: _trial_vector(data['outputs'][kind])
               for kind in ('product', 'return', 'loss')}
    uses = data.get('uses')
    require(uses is None or (isinstance(uses, list) and
            all(isinstance(use, str) and use in VALID_USES for use in uses)), 'INVALID_USES')
    if _v_mass(outputs['product']) > 0:
        require(uses, 'TRIAL_USE_MISSING')
    assay = dict(uses=list(uses) if uses else [],
                 respiration=number(data['respiration']) if data.get('respiration') is not None else None,
                 foreign=number(data['foreign'], high=1) if data.get('foreign') is not None else None)
    observed = data.get('observed')
    if observed is not None:
        assay['observed'] = second(observed)
    return dict(outputs=outputs, assay=assay)


def _observation_key(outcome):
    """What the crew can actually know after a pass: time, product weighing and use ruling."""
    product = outcome['outputs']['product']
    assay = outcome['assay']
    return (assay.get('observed'), tuple(product[key] for key in COMPONENTS), tuple(assay['uses']))


def _weighing_key(outcome):
    """What is knowable immediately after weighing, before any assay."""
    product = outcome['outputs']['product']
    return (outcome['assay'].get('observed'), tuple(product[key] for key in COMPONENTS))


def _view_key(view):
    return (view.get('observed'), tuple(view['product'][key] for key in COMPONENTS),
            tuple(view['uses']))


def _net_a(outcome):
    """A-class net yield of one outcome: actual product mass only when A is ruled valid."""
    return _v_mass(outcome['outputs']['product']) if 'A' in outcome['assay']['uses'] else 0


def _conserved(incoming, outcomes):
    return all(incoming[key] == sum(item['outputs'][kind][key] for item in outcomes
                                    for kind in ('product', 'return', 'loss'))
               for key in COMPONENTS)


def rescreen_plan(ledger, data, config):
    """Evaluate named trial scenarios into executable re-screen arrangements.

    The arrangement never consumes material; it only signs a decision rule whose
    branches are keyed on outcomes the crew can observe after pass one. Scenario
    names stay inside the plan and can never be used as operator-known facts.
    """
    plan_id = text(data['id'])
    require(ledger.get('rescreen_plans', plan_id, False) is None, 'DUPLICATE_RESCREEN_PLAN')
    source = ledger.get('portions', text(data['portion']))
    ready(source, data['at'])
    floor = number(data['floor'])
    grades = data['grades']
    require(isinstance(grades, list) and 1 <= len(grades) <= MAX_GRADES, 'INVALID_GRADES')
    grade_ids = [text(grade) for grade in grades]
    require(len(set(grade_ids)) == len(grade_ids), 'DUPLICATE_GRADE')
    second_grades = data.get('second_grades', grades)
    require(isinstance(second_grades, list) and 1 <= len(second_grades) <= MAX_GRADES,
            'INVALID_GRADES')
    second_grade_ids = [text(grade) for grade in second_grades]
    require(len(set(second_grade_ids)) == len(second_grade_ids), 'DUPLICATE_GRADE')
    scenarios = data['scenarios']
    require(isinstance(scenarios, list) and 1 <= len(scenarios) <= MAX_SCENARIOS, 'INVALID_SCENARIOS')
    names = [text(item['name']) for item in scenarios]
    require(len(set(names)) == len(names), 'DUPLICATE_SCENARIO')

    parsed = {}
    second_grade_sets = set()
    for item, name in zip(scenarios, names):
        passes = item['passes']
        require(isinstance(passes, dict), 'INVALID_PASSES')
        entry = {}
        for grade in grade_ids:
            require(grade in passes, 'SCENARIO_GRADE_MISSING')
            grade_data = passes[grade]
            first = _parse_outcome(grade_data['first'])
            require(_conserved(totals(source['parts']), [first]), 'TRIAL_NOT_CONSERVED')
            seconds = {}
            raw_seconds = grade_data.get('seconds', {})
            require(isinstance(raw_seconds, dict), 'INVALID_SECONDS')
            for second_grade, second_data in raw_seconds.items():
                second_grade = text(second_grade)
                second = _parse_outcome(second_data)
                require(_conserved(first['outputs']['return'], [second]),
                        'TRIAL_NOT_CONSERVED')
                seconds[second_grade] = second
            second_grade_sets |= set(seconds)
            entry[grade] = dict(first=first, seconds=seconds)
        parsed[name] = entry
    # Every pass-two grade must be one the shift can actually set on the screens.
    require(second_grade_sets <= set(second_grade_ids), 'RESCREEN_UNKNOWN_GRADE')

    # Enumerate every executable decision rule. A rule maps each distinct
    # observable pass-one outcome to at most one follow-up action; two scenarios
    # that look identical after pass one must share a single action.
    best_by_grade = {}
    all_arrangements = []
    for first_grade in grade_ids:
        groups = {}
        for name in names:
            key = _observation_key(parsed[name][first_grade]['first'])
            groups.setdefault(key, []).append(name)
        action_options = []
        for key, members in groups.items():
            choices = [None]
            for second_grade in second_grade_ids:
                if all(second_grade in parsed[name][first_grade]['seconds'] for name in members):
                    choices.append(second_grade)
            action_options.append((key, members, choices))
        for combo in product(*(choices for _, _, choices in action_options)):
            actions = {}
            totals_by_name = {name: _net_a(parsed[name][first_grade]['first']) for name in names}
            for (key, members, choices_), chosen in zip(action_options, combo):
                actions[key] = chosen
                actions[key] = chosen
                if chosen is not None:
                    for name in members:
                        totals_by_name[name] += _net_a(parsed[name][first_grade]['seconds'][chosen])
            guarantee = min(totals_by_name.values())
            best = max(totals_by_name.values())
            total = sum(totals_by_name.values())
            arrangement = dict(first_grade=first_grade,
                               actions=[dict(observation=_observation_view(key), second_grade=chosen,
                                             scenarios=members)
                                        for (key, members, _), chosen in zip(action_options, combo)],
                               totals=totals_by_name, guarantee=guarantee, best=best,
                               total=total, branches=sum(chosen is not None for chosen in combo))
            all_arrangements.append(arrangement)
        # Authoritative arrangement for this first-pass grade: maximin, then the
        # most total output, then the highest upside, then lexically smallest
        # second-grade choices, then fewer actual second passes.
        def rule_key(a):
            grades = tuple(b['second_grade'] or '' for b in sorted(
                a['actions'], key=lambda b: _view_key(b['observation'])))
            return (-a['guarantee'], -a['total'], -a['best'], grades, a['branches'])

        chosen = sorted(all_arrangements, key=rule_key)[0]
        best_by_grade[first_grade] = chosen
        all_arrangements = []

    def grade_key(grade):
        a = best_by_grade[grade]
        return (-a['guarantee'], -a['total'], -a['best'], grade)

    default_grade = sorted(best_by_grade, key=grade_key)[0]
    signable = [grade for grade, chosen in best_by_grade.items() if chosen['guarantee'] >= floor]
    best_guarantee = max(chosen['guarantee'] for chosen in best_by_grade.values())
    row = dict(id=plan_id, portion=source['id'], at=data['at'], grades=grade_ids,
               second_grades=second_grade_ids,
               floor=floor, scenarios=names, grid=parsed, policy='maximin_guaranteed_a',
               arrangements=best_by_grade, preferred_grade=default_grade if signable else None,
               signable_grades=signable, best_guarantee=best_guarantee,
               signed=bool(signable), witness=text(data['witness']))
    if not signable:
        # No arrangement can hold the requested floor: sign nothing, take no material.
        return {'rescreen_plan': dict(row, signed=False),
                'rejection': dict(max_guarantee=best_guarantee, requested_floor=floor)}, \
               ['RESCREEN_FLOOR_UNATTAINABLE']
    ledger.put('rescreen_plans', plan_id, row)
    return {'rescreen_plan': row}, []


def _observation_view(key):
    observed, product, uses = key
    view = dict(product=dict(zip(COMPONENTS, product)), uses=list(uses))
    if observed is not None:
        view['observed'] = observed
    return view


def _plan_lot(ledger, plan_id, data):
    plan = ledger.get('rescreen_plans', plan_id)
    existing = [row for row in ledger.rows('screening_lots').values()
                if row.get('plan') == plan_id and row.get('pass') == 1]
    if existing:
        lot = existing[0]
        # A disputed linked pass one may only be re-submitted as its own correction.
        require(lot['status'] == 'disputed' and data.get('corrects') == lot['evidence']
                and data.get('id') == lot['evidence'], 'RESCREEN_PASS_ONE_EXISTS')
    return plan


def screen(ledger, data, config):
    plan_id = data.get('plan')
    grade = data.get('grade')
    if plan_id is not None:
        plan = _plan_lot(ledger, plan_id, data)
        require(grade in plan['grades'], 'RESCREEN_UNKNOWN_GRADE')
        require(data['portion'] == plan['portion'], 'RESCREEN_WRONG_PORTION')
    else:
        plan = None
        require(grade is None, 'GRADE_WITHOUT_PLAN')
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
    outputs = {kind: _trial_vector(data['outputs'][kind]) for kind in names}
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
    if plan is not None:
        row.update(plan=plan_id, grade=grade, **{'pass': 1})
        # A settled weighing must match a trial-grid outcome or no second pass can
        # ever unlock; imbalanced weighings first follow the ordinary dispute flow.
        if not reasons:
            actual = dict(outputs=outputs, assay=dict(uses=[]))
            matched = [name for name in plan['scenarios']
                       if _weighing_key(plan['grid'][name][grade]['first']) ==
                       _weighing_key(actual)]
            if not matched:
                reasons.append('RESCREEN_OUTCOME_UNKNOWN')
                row['status'] = 'disputed'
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
    if plan is not None and not reasons:
        _sync_plan(ledger, plan_id, data['at'])
    return {'screening': row}, reasons


def rescreen(ledger, data, config):
    """Second pass: consume the whole untouched overflow of the actual pass one."""
    plan = ledger.get('rescreen_plans', text(data['plan']))
    prior = ledger.get('rescreen_lots', plan['id'], False)
    if prior:
        require(prior['status'] == 'disputed' and data.get('corrects') == prior['evidence']
                and data.get('id') == prior['work'], 'RESCREEN_ALREADY_TAKEN')
        lot = ledger.get('screening_lots', prior['lot'])
        grade = prior['grade']
    else:
        require('corrects' not in data, 'UNKNOWN_CORRECTION')
        lot = ledger.get('screening_lots', text(data['lot']))
        require(lot.get('plan') == plan['id'] and lot.get('pass') == 1, 'RESCREEN_UNKNOWN_LOT')
        if lot['status'] != 'settled':
            # The pass-one dispute/correction flow must close before any rescreen stock exists.
            raise Rejected('SCREEN_PENDING')
        grade = text(data['grade'])
    overflow_id = lot['destinations'].get('return')
    require(overflow_id, 'RESCREEN_NO_OVERFLOW')
    overflow = ledger.get('portions', overflow_id)

    # Only a valid use ruling on the actual pass-one product can narrow scenarios.
    product_id = lot['destinations']['product']
    product = ledger.get('portions', product_id)
    evidence_id = product['test']
    require(evidence_id, 'RESCREEN_TEST_PENDING')
    evidence = ledger.get('maturity_tests', evidence_id)
    require(not evidence['withdrawn'] and evidence['uses'] and
            evidence['generation'] == product['generation'], 'RESCREEN_TEST_INVALID')
    actual = dict(outputs=lot['outputs'], assay=dict(uses=evidence['uses']))
    key = _observation_key(actual)
    group = [name for name in plan['scenarios']
             if _observation_key(plan['grid'][name][lot['grade']]['first']) == key]
    require(group, 'RESCREEN_OUTCOME_UNKNOWN')
    if not prior:
        arrangement = plan['arrangements'][lot['grade']]
        action = next((branch for branch in arrangement['actions']
                       if _view_key(branch['observation']) == key), None)
        require(action is not None, 'RESCREEN_OUTCOME_UNKNOWN')
        if action['second_grade'] is None:
            # The signed arrangement deliberately stops after pass one for this outcome.
            raise Rejected('RESCREEN_NO_SECOND_PASS')
        require(action['second_grade'] == grade, 'RESCREEN_GRADE_NOT_PLANNED')
    require(grade in plan['second_grades'], 'RESCREEN_UNKNOWN_GRADE')

    if prior:
        ready(dict(overflow, locked=None), data['at'])
        amounts = prior['input']
        if 'input' in data:
            require(_trial_vector(data['input']) == amounts, 'CHANGED_SCREEN_INPUT')
    else:
        ready(overflow, data['at'])
        amounts = _trial_vector(data['input']) if 'input' in data else totals(overflow['parts'])
        require(amounts == totals(overflow['parts']), 'RESCREEN_PARTIAL_OVERFLOW')
    incoming = overflow['parts']
    require(mass(incoming) > 0, 'EMPTY_SCREEN_INPUT')
    names = ('product', 'return', 'loss')
    outputs = {kind: _trial_vector(data['outputs'][kind]) for kind in names}
    witnesses = {kind: text(data['outputs'][kind]['witness']) for kind in names}
    delta = {key_: amounts[key_] - sum(item[key_] for item in outputs.values()) for key_ in COMPONENTS}
    reasons = ['SCREEN_' + key_.upper() + '_IMBALANCE' for key_ in COMPONENTS if delta[key_]]
    if sum(outputs['loss'].values()) and not (isinstance(data.get('loss_reason'), str)
                                              and data['loss_reason'].strip()):
        reasons.append('SCREEN_LOSS_UNEXPLAINED')
    # Keep the achieved facts when weighing deviates from the trial, but mark that
    # the signed yield commitment can no longer be verified from trial data.
    predicted = [plan['grid'][name][lot['grade']]['seconds'][grade] for name in group]
    if not any(item['outputs'] == outputs for item in predicted):
        reasons.append('RESCREEN_COMMITMENT_UNVERIFIABLE')
    work = text(data['id'])
    row = dict(id=plan['id'], lot=lot['evidence'], work=work, portion=overflow_id, at=data['at'],
               input=amounts, outputs=outputs, delta=delta, witnesses=witnesses,
               grade=grade, evidence=data['action_id'], scenarios=group,
               test_evidence=evidence_id, status='disputed' if reasons else 'settled',
               loss_reason=data.get('loss_reason'), corrects=data.get('corrects'))
    if reasons:
        update(ledger, overflow, data['at'], locked=work)
        ledger.put('disputes', 'rescreen:' + data['action_id'], row)
    else:
        remaining_parts = incoming
        row['destinations'] = {}
        row['contributions'] = {}
        for kind in names:
            parts, remaining_parts = split(remaining_parts, outputs[kind])
            row['contributions'][kind] = parts
            if not parts:
                continue
            destination = data['outputs'][kind]
            location = dict(id=destination.get('id', f'{work}:{kind}'),
                            position=destination.get('position', f'{work}:{kind}'),
                            at=data['at'], witness=witnesses[kind])
            if kind == 'return':
                # The surviving overflow stays the same claimable portion, renewed.
                made = update(ledger, overflow, data['at'], parts, renew=True, locked=None)
                row['destinations'][kind] = made['id']
            else:
                row['destinations'][kind] = make_portion(ledger, location, kind, parts)['id']
    ledger.put('rescreen_lots', plan['id'], row, replace=prior is not None)
    _sync_plan(ledger, plan['id'], data['at'])
    return {'rescreen': row}, reasons


def _sync_plan(ledger, plan_id, at):
    """Refresh the plan's live progress from achieved facts and valid assays."""
    plan = ledger.get('rescreen_plans', plan_id)
    progress = dict(pass_one=None, pass_two=None,
                    secured_a=0, pending=0, b_only=0, achieved_total=0)

    def account(row, prefix):
        destinations = row.get('destinations', {})
        entry = dict(lot=row['evidence'], grade=row['grade'], status=row['status'],
                     product=destinations.get('product'), overflow=destinations.get('return'),
                     test=None, uses=[])
        product_id = destinations.get('product')
        if product_id:
            product = ledger.get('portions', product_id)
            if product['test']:
                test = ledger.get('maturity_tests', product['test'])
                entry['test'] = product['test']
                entry['uses'] = test['uses']
                weight = _v_mass(row['outputs']['product'])
                if 'A' in test['uses']:
                    progress['secured_a'] += weight
                elif test['uses'] == ['B']:
                    progress['b_only'] += weight
                else:
                    progress['pending'] += weight
            else:
                # Produced but still waiting on a valid use ruling.
                progress['pending'] += _v_mass(row['outputs']['product'])
        progress[prefix] = entry

    lots = [row for row in ledger.rows('screening_lots').values()
            if row.get('plan') == plan_id and row.get('pass') == 1]
    if lots:
        account(lots[0], 'pass_one')
    second = ledger.get('rescreen_lots', plan_id, False)
    if second:
        account(second, 'pass_two')
    progress['achieved_total'] = progress['secured_a'] + progress['pending']
    ledger.put('rescreen_plans', plan_id, dict(plan, progress=progress, updated_at=at), True)


def rescreen_status(ledger, data, config):
    plan = ledger.get('rescreen_plans', text(data['id']))
    _sync_plan(ledger, plan['id'], data['at'])
    plan = ledger.get('rescreen_plans', plan['id'])
    return {'rescreen_plan': plan,
            'yield': dict(secured_a=plan.get('progress', {}).get('secured_a', 0),
                          pending=plan.get('progress', {}).get('pending', 0),
                          b_only=plan.get('progress', {}).get('b_only', 0),
                          floor=plan['floor'], guarantee=plan['best_guarantee'])}, []
