from fractions import Fraction

from .model import (config_register, inside, make_portion, mass, merge, opening,
                    proportional, ready, totals, update, vector)
from .store import Rejected, number, require, second, text

# Bucket-tagged condensate accounts live as separate rows in the exhaust_water
# table so that bucket water never mixes with the legacy pool-only balance.
# A bucket account key is ``reservoir + SEP + bucket``; a leg/order that names no
# bucket keeps using the plain reservoir key (the old pool account).
WATER_ACCOUNT_SEP = '\x1f'

CONDENSATE_KEYS = ('condensate', 'condensate_water', 'condensate_demand',
                   'water_order', 'water_request', 'water')
CONDENSATE_MASS_KEYS = ('mass', 'amount', 'grams', 'need', 'water', 'quantity')
CONDENSATE_ROUTES_KEYS = ('routes', 'sources', 'buckets', 'targets', 'pools',
                          'route_list', 'connections', 'accept')
CONDENSATE_LIMITS_KEYS = ('limits', 'source_limits', 'material_limits', 'caps',
                          'allowances', 'max_by_source')
ROUTE_POOL_KEYS = ('reservoir', 'pool', 'reservoir_id', 'pond')
ROUTE_BUCKET_KEYS = ('bucket', 'bucket_id', 'barrel', 'drum')
LIMIT_SOURCE_KEYS = ('source', 'material', 'lot', 'id', 'code')
LIMIT_MAX_KEYS = ('max', 'limit', 'cap', 'mass', 'max_water', 'water')


def water_account_key(reservoir, bucket=None):
    if bucket is None:
        return reservoir
    return f'{reservoir}{WATER_ACCOUNT_SEP}{bucket}'


def first_key(obj, keys):
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def lp_max(n, le, eq, objective):
    """Exact maximization of ``objective.x`` over x >= 0.

    ``le`` holds ``(coeffs, rhs)`` rows for ``A x <= b`` and ``eq`` holds
    equality rows. Uses a two-phase tableau simplex with Fraction arithmetic
    and Bland's entering rule, so the choice is deterministic on identical
    input. Returns ``(status, x)`` with status ``optimal`` / ``infeasible`` /
    ``unbounded``.
    """
    raw_rows = []
    for coeffs, rhs in le:
        coeffs = [Fraction(v) for v in coeffs]
        rhs = Fraction(rhs)
        if rhs < 0:  # normalize RHS to non-negative, flipping the sense
            coeffs = [-v for v in coeffs]
            rhs = -rhs
            kind = 'ge'
        else:
            kind = 'le'
        raw_rows.append((coeffs, rhs, kind))
    for coeffs, rhs in eq:
        coeffs = [Fraction(v) for v in coeffs]
        rhs = Fraction(rhs)
        if rhs < 0:
            coeffs = [-v for v in coeffs]
            rhs = -rhs
        raw_rows.append((coeffs, rhs, 'eq'))
    m = len(raw_rows)
    n_slack = sum(1 for _, _, kind in raw_rows if kind == 'le')
    n_surplus = sum(1 for _, _, kind in raw_rows if kind == 'ge')
    n_art = sum(1 for _, _, kind in raw_rows if kind in ('ge', 'eq'))
    c_slack = n
    c_surplus = n + n_slack
    c_art = n + n_slack + n_surplus
    ncols = c_art + n_art
    rhs_col = ncols
    tab = [[Fraction(0) for _ in range(ncols + 1)] for _ in range(m + 1)]
    basis = [None] * m
    art_info = []
    si = sui = ai = 0
    for i, (coeffs, rhs, kind) in enumerate(raw_rows):
        for j, value in enumerate(coeffs):
            tab[i][j] = value
        tab[i][rhs_col] = rhs
        if kind == 'le':
            col = c_slack + si
            si += 1
            tab[i][col] = Fraction(1)
            basis[i] = col
        elif kind == 'ge':
            scol = c_surplus + sui
            sui += 1
            tab[i][scol] = Fraction(-1)
            acol = c_art + ai
            ai += 1
            tab[i][acol] = Fraction(1)
            basis[i] = acol
            art_info.append((i, acol))
        else:
            acol = c_art + ai
            ai += 1
            tab[i][acol] = Fraction(1)
            basis[i] = acol
            art_info.append((i, acol))

    def pivot(table, bases, r, col, width):
        pivot_value = table[r][col]
        table[r] = [v / pivot_value for v in table[r]]
        for i in range(len(table)):
            if i != r and table[i][col] != 0:
                factor = table[i][col]
                table[i] = [a - factor * b for a, b in zip(table[i], table[r])]
        if r < len(bases):
            bases[r] = col

    def optimize(table, bases, objective_coeff, width):
        obj_row = len(table) - 1
        for j in range(width + 1):
            table[obj_row][j] = Fraction(0)
        for j, value in enumerate(objective_coeff):
            table[obj_row][j] = -Fraction(value)
        for i in range(len(bases)):  # canonicalize basic columns
            bcol = bases[i]
            if bcol is not None and table[obj_row][bcol] != 0:
                factor = table[obj_row][bcol]
                table[obj_row] = [a - factor * b for a, b in
                                  zip(table[obj_row], table[i])]
        while True:
            enter = next((j for j in range(width) if table[obj_row][j] < 0), None)
            if enter is None:
                return 'optimal'
            best_row = None
            best_key = None
            for i in range(len(bases)):
                coefficient = table[i][enter]
                if coefficient > 0:
                    ratio = table[i][width] / coefficient
                    key = (ratio, bases[i] if bases[i] is not None else -1)
                    if best_key is None or key < best_key:
                        best_key = key
                        best_row = i
            if best_row is None:
                return 'unbounded'
            pivot(table, bases, best_row, enter, width)

    phase_one = [Fraction(0)] * ncols
    art_columns = {acol for _, acol in art_info}
    for col in art_columns:
        phase_one[col] = Fraction(-1)  # maximize -sum(artificial)
    if optimize(tab, basis, phase_one, ncols) == 'unbounded':
        return 'infeasible', None
    keep_rows = []
    for i in range(m):
        bcol = basis[i]
        if bcol is not None and bcol >= c_art:  # artificial still basic
            if tab[i][rhs_col] != 0:
                return 'infeasible', None
            live = next((j for j in range(0, c_art) if tab[i][j] != 0), None)
            if live is not None:  # pivot the degenerate artificial out
                pivot(tab, basis, i, live, ncols)
            else:
                continue  # redundant zero row
        keep_rows.append(i)
    live_columns = list(range(0, c_art))
    m2 = len(keep_rows)
    width2 = len(live_columns)
    tab2 = [[tab[i][j] for j in live_columns] + [tab[i][rhs_col]] for i in keep_rows]
    tab2.append([Fraction(0)] * (width2 + 1))
    basis2 = [basis[i] if basis[i] is not None and basis[i] < c_art else None
              for i in keep_rows]
    for j in range(n):  # phase II objective = original c
        tab2[m2][j] = -Fraction(objective[j])
    for i in range(m2):
        bcol = basis2[i]
        if bcol is not None and tab2[m2][bcol] != 0:
            factor = tab2[m2][bcol]
            tab2[m2] = [a - factor * b for a, b in zip(tab2[m2], tab2[i])]
    while True:
        enter = next((j for j in range(width2) if tab2[m2][j] < 0), None)
        if enter is None:
            break
        best_row = None
        best_key = None
        for i in range(m2):
            coefficient = tab2[i][enter]
            if coefficient > 0:
                ratio = tab2[i][width2] / coefficient
                key = (ratio, basis2[i] if basis2[i] is not None else -1)
                if best_key is None or key < best_key:
                    best_key = key
                    best_row = i
        if best_row is None:
            return 'unbounded', None
        pivot(tab2, basis2, best_row, enter, width2)
    x = [Fraction(0)] * n
    for i in range(m2):
        bcol = basis2[i]
        if bcol is not None and bcol < n:
            x[bcol] = tab2[i][width2]
    return 'optimal', x


def parse_route_refs(raw):
    refs = []
    if isinstance(raw, dict):  # {"pool": "bucket" | ["bucket", ...]}
        for pool, spec in raw.items():
            pool = text(pool)
            if isinstance(spec, list):
                for bucket in spec:
                    refs.append({'reservoir': pool, 'bucket': text(bucket)})
            elif isinstance(spec, str):
                refs.append({'reservoir': pool, 'bucket': text(spec)})
            elif isinstance(spec, dict):
                reservoir = first_key(spec, ROUTE_POOL_KEYS) or pool
                bucket = first_key(spec, ROUTE_BUCKET_KEYS)
                refs.append({'reservoir': text(reservoir),
                             'bucket': text(bucket) if bucket is not None else None})
            else:
                raise Rejected('CONDENSATE_ROUTE')
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                refs.append({'reservoir': text(entry), 'bucket': None})
            elif isinstance(entry, dict):
                reservoir = first_key(entry, ROUTE_POOL_KEYS)
                bucket = first_key(entry, ROUTE_BUCKET_KEYS)
                require(reservoir is not None and isinstance(reservoir, str)
                        and bool(reservoir.strip()), 'CONDENSATE_ROUTE')
                if bucket is not None:
                    require(isinstance(bucket, str) and bool(bucket.strip()),
                            'CONDENSATE_ROUTE')
                refs.append({'reservoir': reservoir, 'bucket': bucket})
            else:
                raise Rejected('CONDENSATE_ROUTE')
    else:
        raise Rejected('CONDENSATE_ROUTE')
    keys = [water_account_key(r['reservoir'], r['bucket']) for r in refs]
    require(len(keys) == len(set(keys)), 'CONDENSATE_DUPLICATE_ROUTE')
    return refs


def parse_source_limits(raw):
    limits = {}
    if raw is None:
        return limits
    if isinstance(raw, dict):
        for source, cap in raw.items():
            source = text(source)
            require(source not in limits, 'CONDENSATE_LIMIT_DUPLICATE')
            limits[source] = number(cap)
    elif isinstance(raw, list):
        for entry in raw:
            require(isinstance(entry, dict), 'CONDENSATE_LIMIT')
            source = text(first_key(entry, LIMIT_SOURCE_KEYS))
            cap = number(first_key(entry, LIMIT_MAX_KEYS))
            require(source not in limits, 'CONDENSATE_LIMIT_DUPLICATE')
            limits[source] = cap
    else:
        raise Rejected('CONDENSATE_LIMIT')
    return limits


def parse_condensate(data):
    raw = first_key(data, CONDENSATE_KEYS)
    if raw is None:
        return None
    require(isinstance(raw, dict), 'INVALID_CONDENSATE')
    mass = number(first_key(raw, CONDENSATE_MASS_KEYS))
    require(mass > 0, 'CONDENSATE_MASS')
    routes = parse_route_refs(first_key(raw, CONDENSATE_ROUTES_KEYS))
    require(1 <= len(routes) <= 6, 'CONDENSATE_ROUTES')
    limits = parse_source_limits(first_key(raw, CONDENSATE_LIMITS_KEYS))
    return {'mass': mass, 'routes': routes, 'limits': limits}


def allocate_condensate(routes, demand, limits):
    """Choose exact per-route withdrawals under the stable default policy.

    Feasibility is solved exactly first: whenever any allocation meets the
    exact demand and every source cap, a solution exists. Among feasible
    allocations the default policy ``mixed-first-preserve-pure`` is applied
    lexicographically:

    1. Maximise grams drawn from mixed-composition routes (multi-source
       buckets and legacy pool accounts), so single-source ("pure") buckets
       keep standalone usable water for the next shift.
    2. Among pure buckets, maximise the take from each route in work-order
       list order, one after another.

    The lexicographic tie-break only chooses between feasible allocations;
    the hard cap constraints always win. Returns a list of Fraction takes or
    ``None`` when the order cannot be met.
    """
    n = len(routes)
    identity = [[Fraction(1) if j == i else Fraction(0) for j in range(n)]
                for i in range(n)]
    le = [(identity[i], routes[i]['total']) for i in range(n)]
    # Sort cap rows by source so the exact simplex path is independent of the
    # request dict's key order (matters for audit replay of stored bodies).
    for source, cap in sorted(limits.items()):
        coeffs = []
        for route in routes:
            total = route['total']
            coeffs.append(route['comp'].get(source, Fraction(0)) / total
                          if total else Fraction(0))
        le.append((coeffs, cap))
    equality = [([Fraction(1)] * n, demand)]
    status, x = lp_max(n, le, equality, [Fraction(0)] * n)
    if status != 'optimal':
        return None
    mixed_flag = [Fraction(0) if route['pure'] else Fraction(1) for route in routes]
    status, x = lp_max(n, le, equality, mixed_flag)
    if status != 'optimal':
        return None
    mixed_total = sum(mixed_flag[j] * x[j] for j in range(n))
    equalities = [equality[0], (mixed_flag, mixed_total)]
    for i, route in enumerate(routes):
        if not route['pure']:
            continue
        objective = [Fraction(0)] * n
        objective[i] = Fraction(1)
        status, x = lp_max(n, le, equalities, objective)
        if status != 'optimal':
            return None
        fixed = [Fraction(1) if j == i else Fraction(0) for j in range(n)]
        equalities.append((fixed, x[i]))
    if not allocation_is_valid(routes, demand, limits, x):
        return None
    return x


def allocation_is_valid(routes, demand, limits, takes):
    """Exact post-check of a proposed withdrawal against every constraint."""
    if len(takes) != len(routes) or sum(takes, Fraction(0)) != demand:
        return False
    for route, take in zip(routes, takes):
        if take < 0 or take > route['total']:
            return False
    for source, cap in limits.items():
        used = Fraction(0)
        for route, take in zip(routes, takes):
            total = route['total']
            if total:
                used += route['comp'].get(source, Fraction(0)) * take / total
        if used > cap:
            return False
    return True


def apply_condensate(ledger, data, parts):
    """Validate the optional condensate order, solve it and post the draws.

    Bucket/pool accounts are debited and the proportional source water is
    merged into the batch ``parts``. The solver runs before any write, and
    the surrounding submit savepoint rolls back every debit if anything
    raises, so an infeasible order leaves sources, buckets and the target
    batch untouched. Returns the receipt block or ``None`` when no order.
    """
    order = parse_condensate(data)
    if order is None:
        return None
    routes = []
    for ref in order['routes']:
        key = water_account_key(ref['reservoir'], ref['bucket'])
        account = ledger.get('exhaust_water', key)
        comp = {source: row['w'] for source, row in account['parts'].items()
                if row.get('w')}
        total = account['balance']
        pure = account.get('kind') == 'bucket' and len(comp) == 1
        routes.append({'ref': ref, 'key': key, 'account': account,
                       'total': total, 'comp': comp, 'pure': pure})
    takes = allocate_condensate(routes, order['mass'], order['limits'])
    if takes is None:
        raise Rejected('CONDENSATE_PLAN_INFEASIBLE')
    route_receipts = []
    source_water = {}
    for route, take in zip(routes, takes):
        drawn_parts = {}
        left_parts = {}
        route_sources = {}
        total = route['total']
        for source, stock in route['comp'].items():
            taken = stock * take / total if total else Fraction(0)
            remaining = stock - taken
            row = route['account']['parts'][source]
            if taken:
                drawn_parts[source] = dict(row, w=taken)
                route_sources[source] = taken
                source_water[source] = source_water.get(source, Fraction(0)) + taken
            if remaining:
                left_parts[source] = dict(row, w=remaining)
        if take:
            ledger.put('exhaust_water', route['key'],
                       dict(route['account'], balance=total - take, parts=left_parts),
                       replace=True)
            merge(parts, drawn_parts)
        route_receipts.append(dict(
            reservoir=route['ref']['reservoir'], bucket=route['ref']['bucket'],
            account=route['key'], take=take, stock_before=total,
            stock_after=total - take, source_water=route_sources))
    return dict(policy='mixed-first-preserve-pure', mass=order['mass'],
                limits=order['limits'], routes=route_receipts,
                bucket_takes={item['account']: item['take'] for item in route_receipts},
                source_water=source_water)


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
    sources = data.get('sources')
    require(isinstance(sources, list) and (sources or not actual or data.get('condensate') is not None),
            'NO_SOURCES')
    parts, seen = {}, set()
    for entry in sources:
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
    cond_raw = first_key(data, CONDENSATE_KEYS)
    if cond_raw is not None and 'condensate' not in data:
        data['condensate'] = cond_raw
    data.setdefault('sources', [])
    if data.get('plan_id'):
        ledger.get('blend_plans', data['plan_id'])
    current = ledger.get('portions', data['id'], False)
    if current:
        ready(current, data['at'])
        require(current['kind'] == 'blend' and current['position'] == data['position'], 'POSITION')
    parts = collect(ledger, data, True)
    condensate = apply_condensate(ledger, data, parts)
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
        result = {'portion': ledger.get('portions', p['id']), **measured}
        if condensate is not None:
            result['condensate'] = condensate
        return result, reasons
    mix = formula(parts, config)
    result = {'portion': p, 'formula': mix}
    if condensate is not None:
        result['condensate'] = condensate
    return result, ['STRUCTURE_REQUIRED'] + formula_reasons(mix)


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


COMMANDS = {'blend register': register, 'blend plan': plan, 'blend charge': charge, 'blend survey': survey}
