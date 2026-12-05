from contextlib import contextmanager
import json
import re
import sqlite3
from fractions import Fraction


TABLES = '''configurations openings portions feed_lots blend_batches blend_plans
structure_surveys tunnels authorizations aeration_intervals oxygen_readings
heat_moisture_balances gas_entries exhaust_water disputes turning_receipts
turning_plans screening_lots temperature_observations maturity_tests
product_dispatches withdrawals portion_entries basket_groups baskets
basket_readings measure_tasks'''.split()


class Rejected(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def number(value, low=0, high=10**12):
    require(type(value) is int or (isinstance(value, str) and
            re.fullmatch(r'-?[0-9]{1,13}(?:\.[0-9]{1,9})?', value)), 'INVALID_NUMBER')
    result = Fraction(value)
    require(low <= result <= high, 'NUMBER_RANGE')
    return result


def second(value):
    require(type(value) is int and 0 <= value <= 10**12, 'INVALID_SECOND')
    return value


def text(value):
    require(isinstance(value, str) and bool(value.strip()), 'MISSING_TEXT')
    return value


def dump(value):
    def fraction(x):
        if isinstance(x, Fraction):
            return {'numerator': x.numerator, 'denominator': x.denominator}
        raise TypeError(type(x))
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      default=fraction, allow_nan=False)


def load(value):
    def fraction(x):
        if set(x) == {'numerator', 'denominator'}:
            return Fraction(x['numerator'], x['denominator'])
        return x
    return json.loads(value, object_hook=fraction)


def check_json(value):
    require(not isinstance(value, float), 'INVALID_NUMBER')
    if isinstance(value, dict):
        for child in value.values():
            check_json(child)
    if isinstance(value, list):
        for child in value:
            check_json(child)


class Ledger:
    def __init__(self, path, fault=None):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.execute('PRAGMA foreign_keys=ON')
        self.fault = fault
        self.seq = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def init(self):
        with self.transaction():
            self.db.execute('''CREATE TABLE IF NOT EXISTS requests (
                seq INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, command TEXT NOT NULL,
                body TEXT NOT NULL, receipt TEXT)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS facts (
                seq INTEGER PRIMARY KEY REFERENCES requests(seq), action TEXT UNIQUE)''')
            for table in TABLES:
                self.db.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
                    id TEXT PRIMARY KEY, seq INTEGER NOT NULL REFERENCES requests(seq),
                    data TEXT NOT NULL)''')

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def get(self, table, key, required=True):
        row = self.db.execute(f'SELECT data FROM {table} WHERE id=?', (key,)).fetchone()
        if not row and required:
            raise Rejected('UNKNOWN_' + table.upper())
        return load(row[0]) if row else None

    def rows(self, table):
        return {key: load(data) for key, data in self.db.execute(
            f'SELECT id,data FROM {table} ORDER BY seq,id')}

    def put(self, table, key, value, replace=False):
        if not replace:
            require(self.get(table, key, False) is None, 'DUPLICATE_' + table.upper())
        self.db.execute(f'''INSERT INTO {table} VALUES (?,?,?)
            ON CONFLICT(id) DO UPDATE SET seq=excluded.seq,data=excluded.data''',
                        (text(key), self.seq, dump(value)))
        if self.fault:
            self.fault(table)

    def submit(self, command, data):
        from . import blend, aeration, maturity, handling
        try:
            require(isinstance(data, dict), 'EXPECTED_OBJECT')
            key = text(data.get('request_key'))
            normalized = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            with self.transaction():
                return self._submit(command, data, key, normalized,
                                    {**blend.COMMANDS, **aeration.COMMANDS,
                                     **maturity.COMMANDS, **handling.COMMANDS})
        except Rejected as error:
            return {'request_key': data.get('request_key') if isinstance(data, dict) else None,
                    'decision': 'rejected', 'reasons': [str(error)]}
        except sqlite3.Error:
            return {'request_key': key, 'decision': 'retry', 'reasons': ['STORAGE_FAILURE']}

    def _submit(self, command, data, key, normalized, handlers):
        old = self.db.execute('SELECT command,body,receipt FROM requests WHERE key=?', (key,)).fetchone()
        if old:
            if old[:2] != (command, normalized):
                return dict(request_key=key, action_id=data.get('action_id'), decision='rejected',
                            reasons=['REQUEST_CONFLICT'], version=None, seq=None, changes={})
            return load(old[2])
        cursor = self.db.execute('INSERT INTO requests(key,command,body) VALUES (?,?,?)',
                                 (key, command, normalized))
        self.seq = cursor.lastrowid
        self.db.execute('SAVEPOINT business')
        action = data.get('action_id')
        version = None
        prior = None
        try:
            check_json(data)
            if command in ACTUAL and not (command == 'product turn' and data.get('plan') is True):
                text(action)
            if action is not None:
                text(action)
                prior = self.db.execute('''SELECT r.seq,r.command,r.body,r.receipt
                    FROM facts f JOIN requests r ON r.seq=f.seq WHERE f.action=?''', (action,)).fetchone()
            if prior:
                old_data = json.loads(prior[2])
                old_data['request_key'] = key
                require(prior[1] == command and json.dumps(old_data, sort_keys=True,
                        ensure_ascii=False, separators=(',', ':')) == normalized, 'ACTION_CONFLICT')
                original = load(prior[3])
                changes, reasons, version = {'fact_seq': prior[0]}, original['reasons'], original['version']
                decision = 'reference'
            else:
                payload = dict(data)
                payload['at'] = second(data.get('at', 0))
                config = self.config(payload['at'])
                version = config['id']
                if 'version' in data:
                    expected = (self.get('authorizations', data['segment'])['version']
                                if command == 'tunnel settle' else version)
                    require(data['version'] == expected, 'STALE_VERSION')
                changes, reasons = handlers[command](self, payload, config)
                if command == 'tunnel settle':
                    version = changes['interval']['version']
                if command.endswith(' register') and 'configuration' in changes:
                    version = changes['configuration']['id']
                decision = 'restricted' if reasons else 'accepted'
                self.db.execute('INSERT INTO facts VALUES (?,?)', (self.seq, action))
        except (Rejected, KeyError, TypeError, ValueError, AttributeError) as error:
            self.db.execute('ROLLBACK TO business')
            changes, reasons, decision = {}, [str(error) if isinstance(error, Rejected) else 'INVALID_FIELDS'], 'rejected'
        self.db.execute('RELEASE business')
        receipt = dict(request_key=key, action_id=action, decision=decision, reasons=reasons,
                       changes=changes, version=version, seq=self.seq)
        if self.fault:
            self.fault('receipt')
        self.db.execute('UPDATE requests SET receipt=? WHERE seq=?', (dump(receipt), self.seq))
        return receipt

    def config(self, at):
        from .model import DEFAULT
        options = [c for c in self.rows('configurations').values() if c['effective'] <= at]
        return max(options, key=lambda c: c['effective'], default=DEFAULT)


ACTUAL = {'blend charge', 'product turn', 'product screen', 'tunnel settle',
          'tunnel reconcile-water', 'product dispatch', 'product withdraw-test',
          'product measure'}
