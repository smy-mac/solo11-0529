import json
from fractions import Fraction

from .blend import complete_matchings
from .model import COMPONENTS, totals
from .store import Ledger, TABLES, dump, second


def audit(ledger, as_of=None):
    if as_of is not None:
        second(as_of)
    cutoff = as_of if as_of is not None else 2**63 - 1
    # Capture a consistent read view while the independent ledger is rebuilt.
    ledger.db.execute('BEGIN')
    try:
        requests = ledger.db.execute('''SELECT seq,command,body,receipt FROM requests
                                      WHERE seq<=? ORDER BY seq''', (cutoff,)).fetchall()
        fact_rows = ledger.db.execute('SELECT seq,action FROM facts WHERE seq<=? ORDER BY seq',
                                      (cutoff,)).fetchall()
        actual = {table: ledger.rows(table) for table in TABLES} if as_of is None else None
    finally:
        ledger.db.rollback()
    with Ledger(':memory:') as reconstructed:
        reconstructed.init()
        differences = []
        for seq, command, body, receipt in requests:
            replayed = reconstructed.submit(command, json.loads(body))
            if replayed.get('seq') != seq or dump(replayed) != receipt:
                differences.append({'table': 'requests', 'id': seq})
        if reconstructed.db.execute('SELECT seq,action FROM facts ORDER BY seq').fetchall() != fact_rows:
            differences.append({'table': 'facts'})
        states = {table: reconstructed.rows(table) for table in TABLES}
        if actual is not None:
            for table, expected in states.items():
                found = actual[table]
                for key in sorted(found.keys() | expected.keys()):
                    if found.get(key) != expected.get(key):
                        differences.append({'table': table, 'id': key, 'expected': expected.get(key),
                                            'found': found.get(key)})
        accounting = summarize(states)
        if any(accounting['unexplained'].values()):
            differences.append({'table': 'mass_balance', 'amounts': accounting['unexplained']})
        intake, intake_findings = intake_review(actual if actual is not None else states)
        differences.extend(intake_findings)
        return dict(accounting=accounting, seq=requests[-1][0] if requests else 0,
                    differences=differences, intake=intake,
                    disputes=states['disputes'], unknown={
                        'degradation': [k for k, row in states['aeration_intervals'].items()
                                        if row['oxygen']['confirmed'] is None],
                        'temperature': [k for k, row in states['heat_moisture_balances'].items()
                                        if row['temperature'] is None],
                        'water': [k for k, row in states['heat_moisture_balances'].items()
                                  if not row['water']['posted'] and 'reconciled' not in row]}, state=states)


def summarize(state):
    def combined(entries):
        return {key: sum(row[key] for row in entries) for key in COMPONENTS}

    def sum_parts(entries):
        return combined([totals(parts) for parts in entries])

    openings = sum_parts(row['parts'] for row in state['openings'].values())
    live = sum_parts(row['parts'] for row in state['portions'].values() if row['kind'] != 'loss')
    loss = sum_parts(row['parts'] for row in state['portions'].values() if row['kind'] == 'loss')
    frozen = sum_parts(row['parts'] for row in state['portions'].values() if row['frozen'])
    exhaust = sum_parts(row['parts'] for row in state['exhaust_water'].values())
    gas = sum_parts(row['parts'] for row in state['gas_entries'].values())
    delivered = combined([row['amounts'] for row in state['product_dispatches'].values()
                          if row['use'] != 'rework'])
    posted = [row.get('reconciled', row['water']) for row in state['heat_moisture_balances'].values()]
    water = {key: sum(leg['measured'][key] for leg in posted if leg['posted'])
             for key in ('added', 'returned', 'evaporated')}
    unexplained = {key: openings[key] + (water['added'] if key == 'w' else 0) -
                   sum(entry[key] for entry in (live, loss, exhaust, gas, delivered))
                   for key in COMPONENTS}
    return dict(openings=openings, live=live, loss=loss, exhaust=exhaust, gas=gas, water=water,
                frozen=frozen, delivered=delivered, unexplained=unexplained,
                energy=sum(row['energy'] for row in state['aeration_intervals'].values()),
                air=sum(row['air'] for row in state['aeration_intervals'].values()))


def intake_review(state):
    """Re-check intake coverage from raw weigh tickets and evidence: batch net,
    entered net, still-pending net, and the vehicles each entry covered when posted.
    Pending net is listed on its own, never as loss or usable stock."""
    batches, facts = state['intake_batches'], state['intake_facts']
    review, findings = {}, []
    by_batch = {}
    for fact in facts.values():
        by_batch.setdefault(fact.get('batch'), []).append(fact)
    for batch_id, batch in batches.items():
        loaded, empty = batch['loaded'], batch['empty']
        found = complete_matchings(batch['candidates'])
        batch_facts = by_batch.get(batch_id, [])
        covered = {}
        for fact in batch_facts:
            for ticket in fact['tickets']:
                covered.setdefault(ticket, []).append(fact['id'])
        duplicates = sorted(ticket for ticket, holders in covered.items() if len(holders) > 1)
        unknown = sorted(ticket for ticket in covered if ticket not in loaded)
        entered = sum((fact['net'] for fact in batch_facts), Fraction(0))
        net = (sum((row['gross'] for row in loaded.values()), Fraction(0)) -
               sum(empty.values(), Fraction(0)))
        pending = net - entered
        uncovered = sorted(ticket for ticket in loaded if ticket not in covered)
        uncovered_sums = {sum(loaded[ticket]['gross'] - empty[pairing[ticket]]
                              for ticket in uncovered) for pairing in found}
        if duplicates:
            findings.append(dict(table='intake_coverage', id=batch_id, duplicate=duplicates,
                                 duplicate_trucks=[loaded[ticket]['truck'] for ticket in duplicates
                                                   if ticket in loaded]))
        if unknown:
            findings.append(dict(table='intake_coverage', id=batch_id, unknown=unknown))
        if pending not in uncovered_sums:
            findings.append(dict(table='intake_coverage', id=batch_id, missing=uncovered,
                                 missing_trucks=[loaded[ticket]['truck'] for ticket in uncovered],
                                 pending=pending, uncovered_net=sorted(uncovered_sums)))
        confirmed = {}
        for ticket, row in loaded.items():
            values = {row['gross'] - empty[pairing[ticket]] for pairing in found}
            confirmed[ticket] = values.pop() if len(values) == 1 else None
        review[batch_id] = dict(
            net=net, entered=entered, pending=pending,
            trucks={ticket: dict(truck=row['truck'],
                                 status='posted' if ticket in covered else 'pending',
                                 confirmed_net=confirmed[ticket])
                    for ticket, row in loaded.items()},
            facts=[dict(id=fact['id'], kind=fact['kind'], covers=fact['covers'], net=fact['net'],
                        portion=fact['portion'], at=fact['at'], witness=fact['witness'])
                   for fact in batch_facts])
    for batch_id in sorted(set(by_batch) - set(batches)):
        findings.append(dict(table='intake_coverage', id=batch_id, unknown_batch=True))
    return review, findings
