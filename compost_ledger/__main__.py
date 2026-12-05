import argparse
import json
from pathlib import Path
import sqlite3

from .audit import audit
from .store import Ledger, Rejected, TABLES, dump


GROUPS = dict(blend='register plan charge survey',
              tunnel='register authorize settle observe reconcile-water',
              product='register turn screen observe test dispatch withdraw-test measure-plan measure')


def parser():
    root = argparse.ArgumentParser(description='市政堆肥场离线实绩账')
    root.add_argument('--db', required=True, help='SQLite 文件')
    groups = root.add_subparsers(dest='group', required=True)
    groups.add_parser('init')
    groups.add_parser('demo')
    fixture = groups.add_parser('fixture')
    fixture.add_argument('name', choices=[*GROUPS, 'linked', 'return', 'basket', 'measure',
                                          'measure-pass', 'measure-split'])
    check = groups.add_parser('audit')
    check.add_argument('--as-of', type=int)
    for name, commands in GROUPS.items():
        sub = groups.add_parser(name).add_subparsers(dest='operation', required=True)
        show = sub.add_parser('show')
        show.add_argument('id', nargs='?')
        show.add_argument('--table', choices=TABLES, default='tunnels' if name == 'tunnel' else 'portions')
        show.add_argument('--as-of', type=int)
        for command in commands.split():
            sub.add_parser(command).add_argument('--file', required=True, type=Path)
    return root


def show(ledger, args):
    if args.as_of is None:
        ledger.db.execute('BEGIN')
        try:
            state = {table: ledger.rows(table) for table in TABLES}
        finally:
            ledger.db.rollback()
    else:
        state = audit(ledger, args.as_of)['state']
    rows = state[args.table]
    if args.id is None:
        return rows
    if args.id not in rows:
        raise Rejected('UNKNOWN_OBJECT')
    entity = rows[args.id]
    history = {table: {key: row for key, row in states.items()
                      if row.get('portion') == args.id or row.get('tunnel') == args.id or
                      row.get('source') == args.id or row.get('target') == args.id}
               for table, states in state.items()}
    return {'object': entity, 'history': {key: value for key, value in history.items() if value}}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        with Ledger(args.db) as ledger:
            if args.group in {'init', 'fixture', 'demo'}:
                ledger.init()
            if args.group == 'init':
                result = {'decision': 'accepted'}
            elif args.group in {'fixture', 'demo'}:
                from .fixtures import run
                result = run(ledger, args.name if args.group == 'fixture' else 'demo')
            elif args.group == 'audit':
                result = audit(ledger, args.as_of)
            elif args.operation == 'show':
                result = show(ledger, args)
            else:
                data = json.loads(args.file.read_text(encoding='utf-8'))
                result = ledger.submit(f'{args.group} {args.operation}', data)
    except sqlite3.Error:
        result = {'decision': 'retry', 'reasons': ['STORAGE_FAILURE']}
    except (ValueError, OSError) as error:
        result = {'decision': 'rejected', 'reasons': [str(error)]}
    print(dump(result))
    return {'rejected': 2, 'retry': 3}.get(result.get('decision'), 0)


if __name__ == '__main__':
    raise SystemExit(main())
