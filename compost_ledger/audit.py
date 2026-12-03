import json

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
        return dict(accounting=accounting, seq=requests[-1][0] if requests else 0, differences=differences,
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
