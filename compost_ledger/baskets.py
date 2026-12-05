"""Rigid-basket volume evidence.

A basket keeps a fixed solid skeleton: its total volume does not change while the
basket is carried, even across whole-basket moves between piles and wind
tunnels.  Each basket only carries loose ``[lower, upper]`` volume bounds; exact
volumes are recovered from aggregate survey readings (equalities over baskets)
and threshold measurements (one-sided inequalities).

All feasibility and envelope calculations run through an exact two-phase
simplex implementation (``lpmin``): every volume is a :class:`Fraction`, so a
``>=`` threshold is decided without floating point tolerance.
"""
from fractions import Fraction

from .model import COMPONENTS, totals
from .store import number, require, text


# --------------------------------------------------------------------------
# Exact linear programming (minimization, closed inequalities).
# --------------------------------------------------------------------------

def lpmin(bounds, equalities, inequalities, objective):
    """Minimize ``sum(objective[j] * x[j])``.

    ``bounds`` maps each variable name to ``(lower, upper)`` Fractions.
    ``equalities`` / ``inequalities`` are ``(coef, rhs)`` pairs where ``coef``
    maps variable names to Fractions and the constraint is ``coef . x = rhs``
    or ``coef . x >= rhs``.  Returns the exact minimum, or ``None`` when the
    system is infeasible.  Every problem here is bounded (all variables carry
    finite bounds), so an unbounded result signals a malformed system.
    """
    names = list(bounds)
    n = len(names)
    index = {name: j for j, name in enumerate(names)}
    lower = [bounds[name][0] for name in names]
    upper = [bounds[name][1] - bounds[name][0] for name in names]

    n_ineq = len(inequalities)
    width = 2 * n + n_ineq + 1
    rows, basis, kinds = [], [], []

    def shifted(coef, rhs):
        return rhs - sum(coef.get(names[j], 0) * lower[j] for j in range(n))

    for coef, rhs in equalities:
        row = [Fraction(0)] * width
        for name, value in coef.items():
            row[index[name]] = value
        row[-1] = shifted(coef, rhs)
        rows.append(row)
        basis.append(None)
        kinds.append('eq')
    for k, (coef, rhs) in enumerate(inequalities):
        row = [Fraction(0)] * width
        for name, value in coef.items():
            row[index[name]] = value
        row[n + k] = -1  # g.y - slack = rhs
        row[-1] = shifted(coef, rhs)
        rows.append(row)
        basis.append(None)
        kinds.append('ineq')
    for j in range(n):
        row = [Fraction(0)] * width
        row[j] = 1
        row[n + n_ineq + j] = 1
        row[-1] = upper[j]
        rows.append(row)
        basis.append(n + n_ineq + j)
        kinds.append('bound')

    for row in rows:
        if row[-1] < 0:
            row[:] = [-v for v in row]
    # Artificial variables occupy fresh columns before the RHS column.
    for row in rows:
        rhs = row.pop()
        row.extend([Fraction(0)] * (len(equalities) + n_ineq))
        row.append(rhs)
    width = len(rows[0])
    artificial_start = n + n_ineq + n
    artificial = []
    cursor = 0
    for r, kind in enumerate(kinds):
        if kind in ('eq', 'ineq'):
            column = artificial_start + cursor
            rows[r][column] = 1
            basis[r] = column
            artificial.append(column)
            cursor += 1
    artificial_set = set(artificial)

    def pivot(entering, leaving, objective_row):
        factor = rows[leaving][entering]
        rows[leaving] = [v / factor for v in rows[leaving]]
        for r in range(len(rows)):
            if r != leaving and rows[r][entering] != 0:
                g = rows[r][entering]
                rows[r] = [v - g * rows[leaving][j] for j, v in enumerate(rows[r])]
        if objective_row is not None and objective_row[entering] != 0:
            g = objective_row[entering]
            objective_row[:] = [v - g * rows[leaving][j] for j, v in enumerate(objective_row)]
        basis[leaving] = entering

    def ratio_test(entering):
        choice = None
        for r, row in enumerate(rows):
            if row[entering] > 0:
                ratio = row[-1] / row[entering]
                if choice is None or ratio < choice[0] or (ratio == choice[0] and r < choice[1]):
                    choice = (ratio, r)
        return choice

    def canonical_objective(costs):
        # Row of z - c.x = 0: coefficients -c_j, then eliminate basic columns.
        z = [-v for v in costs] + [Fraction(0)]
        for r, basic in enumerate(basis):
            if costs[basic]:
                z = [z[j] + costs[basic] * rows[r][j] for j in range(len(z))]
        return z

    def optimize(costs, allow_artificial):
        z = canonical_objective(costs)
        while True:
            entering = None
            for j in range(width - 1):
                if (not allow_artificial or j not in artificial_set) and z[j] > 0:
                    entering = j
                    break
            if entering is None:
                return z
            choice = ratio_test(entering)
            require(choice is not None, 'LP_UNBOUNDED')
            pivot(entering, choice[1], z)

    # Phase I: drive the artificial variables to zero.
    phase_one_costs = [Fraction(1) if j in artificial_set else Fraction(0)
                       for j in range(width - 1)]
    z = optimize(phase_one_costs, False)
    if z[-1] > 0:
        return None
    # Degenerate basic artificial variables must leave the basis.
    for r in [r for r, basic in enumerate(basis) if basic in artificial_set]:
        entering = next((j for j in range(width - 1)
                         if j not in artificial_set and rows[r][j] != 0), None)
        if entering is not None:
            pivot(entering, r, None)
    live_columns = [j for j in range(width - 1) if j not in artificial_set]
    remap = {column: i for i, column in enumerate(live_columns)}
    kept_rows, kept_basis = [], []
    for r, basic in enumerate(basis):
        if basic in artificial_set:
            continue  # redundant 0 = 0 row
        kept_rows.append([rows[r][j] for j in live_columns] + [rows[r][-1]])
        kept_basis.append(remap[basic])
    rows, basis = kept_rows, kept_basis
    width = len(live_columns) + 1
    # Phase II on the requested objective.
    costs = [Fraction(0)] * (width - 1)
    for name, value in objective.items():
        costs[remap[index[name]]] = value
    z = canonical_objective(costs)
    while True:
        entering = next((j for j in range(width - 1) if z[j] > 0), None)
        if entering is None:
            break
        choice = ratio_test(entering)
        require(choice is not None, 'LP_UNBOUNDED')
        pivot(entering, choice[1], z)
    shift = sum(objective.get(name, 0) * lower[j] for j, name in enumerate(names))
    return z[-1] + shift


# --------------------------------------------------------------------------
# Evidence assembly.
# --------------------------------------------------------------------------

def mass_entry(data):
    return {key: number(data['mass'][key]) for key in COMPONENTS}


def volume_bounds(entry):
    low, high = number(entry['volume'][0]), number(entry['volume'][1])
    require(0 < low <= high, 'BASKET_VOLUME_BOUNDS')
    return low, high


def number_volume(value):
    result = number(value)
    require(result > 0, 'ZERO_VOLUME')
    return result


def register_baskets(ledger, data, portion):
    """Register one group of at most six baskets against a single-source pile."""
    entries = data['baskets']
    require(isinstance(entries, list) and 1 <= len(entries) <= 6, 'BASKET_GROUP_SIZE')
    require(len(portion['parts']) == 1, 'BASKET_SINGLE_SOURCE')
    source, source_row = next(iter(portion['parts'].items()))
    baskets, seen, group_mass = {}, set(), {key: Fraction(0) for key in COMPONENTS}
    for entry in entries:
        basket_id = text(entry['id'])
        require(basket_id not in seen and ledger.get('baskets', basket_id, False) is None,
                'BASKET_DUPLICATE')
        seen.add(basket_id)
        weighed = mass_entry(entry)
        low, high = volume_bounds(entry)
        for key in COMPONENTS:
            group_mass[key] += weighed[key]
        baskets[basket_id] = dict(id=basket_id, group=data['id'], portion=portion['id'],
                                  source=source, mass=weighed, lower=low, upper=high,
                                  c=source_row['c'], n=source_row['n'], at=data['at'],
                                  witness=text(entry['witness']))
    require(group_mass == totals(portion['parts']), 'BASKET_MASS_MISMATCH')
    group = dict(id=data['id'], portion=portion['id'], baskets=sorted(seen),
                 source=source, at=data['at'], witness=text(data['witness']))
    ledger.put('basket_groups', group['id'], group)
    for basket_id, row in baskets.items():
        ledger.put('baskets', basket_id, row)
    return group, baskets


def reading_coefficients(reading):
    return {basket_id: Fraction(1) for basket_id in reading['baskets']}


def inequality_for(reading):
    """Closed one-sided constraint encoded as ``(coef, rhs)`` meaning coef.x >= rhs.

    A side test on basket k is ``v_k >= t`` (reached) or ``v_k <= t`` (not
    reached).  A joint fixture on baskets K is ``sum_K v >= |K| t`` when every
    side reaches it; a negative joint result is the disjunction of the
    individual failures and is handled by the caller, never as one inequality.
    """
    coef = reading_coefficients(reading)
    threshold = reading['threshold']
    if reading['kind'] == 'side':
        if reading['reached']:
            return coef, threshold
        return ({name: -value for name, value in coef.items()}, -threshold)
    return coef, threshold * len(reading['baskets'])


def joint_failure_clauses(reading):
    """The disjunction behind a negative joint test: one basket is below t."""
    threshold = reading['threshold']
    return [({basket_id: Fraction(-1)}, -threshold) for basket_id in reading['baskets']]


def connected_universe(ledger, basket_ids):
    """All baskets linked to the targets through shared readings.

    A reading such as A+B=9 keeps constraining both volumes after A and B are
    carried to different wind tunnels, so the feasibility system for either
    pile must still span every basket in the connected component.
    """
    universe = set(basket_ids)
    changed = True
    while changed:
        changed = False
        for row in ledger.rows('basket_readings').values():
            members = set(row['baskets'])
            if members & universe and not members <= universe:
                universe.update(members)
                changed = True
    return universe


def feasibility(ledger, basket_ids, extra=None, clauses=()):
    """Build the bounded-volume system for a pile's basket subset.

    The variable set is the connected reading component (baskets now on other
    piles still contribute their registered bounds), while callers compute
    envelopes over only the requested subset.  ``extra`` appends one
    ``(coef, rhs)`` equality; each item of ``clauses`` is evaluated as a
    separate branch so negative joint tests remain disjunctions.
    """
    universe = sorted(connected_universe(ledger, basket_ids))
    bounds = {}
    for basket_id in universe:
        basket = ledger.get('baskets', basket_id)
        bounds[basket_id] = (basket['lower'], basket['upper'])
    component = set(universe)
    readings = [row for row in ledger.rows('basket_readings').values()
                if set(row['baskets']) <= component]
    equalities, inequalities = [], []
    for row in readings:
        if row['kind'] == 'sum':
            equalities.append((reading_coefficients(row), row['volume']))
        elif row['kind'] == 'side' or row['reached']:
            inequalities.append(inequality_for(row))
        # Negative joint readings only enter through explicit clauses.
    if extra is not None:
        equalities.append(extra)
    base = (equalities, inequalities)
    return bounds, base, [(equalities, inequalities + [clause]) for clause in clauses]


def check_reading(ledger, reading):
    """Accept only readings that keep the whole connected system feasible."""
    basket_ids = reading['baskets']
    bounds, base, _ = feasibility(ledger, basket_ids)
    if reading['kind'] == 'sum':
        trial = (base[0] + [(reading_coefficients(reading), reading['volume'])], base[1])
    elif reading['kind'] == 'side' or reading['reached']:
        trial = (base[0], base[1] + [inequality_for(reading)])
    else:
        # A negative joint result is feasible iff at least one branch is.
        return any(lpmin(bounds, base[0], base[1] + [clause],
                         {basket_ids[0]: 1}) is not None
                   for clause in joint_failure_clauses(reading))
    return lpmin(bounds, *trial, {basket_ids[0]: 1}) is not None


def envelope(ledger, basket_ids, negative_joints=()):
    """Exact minimum and maximum possible total volume of ``basket_ids``.

    Each negative joint reading contributes a disjunction (one of its baskets
    is below the threshold); every combination is evaluated as a separate
    branch, because a negative joint result must never be recorded as both
    sides failing.
    """
    clauses = []
    for reading in negative_joints:
        clauses.extend(joint_failure_clauses(reading))
    bounds, base, options = feasibility(ledger, basket_ids, clauses=clauses)
    total_coef = {basket_id: Fraction(1) for basket_id in basket_ids}

    def run(constraints):
        equalities, inequalities = constraints
        minimum = lpmin(bounds, equalities, inequalities, total_coef)
        if minimum is None:
            return None
        maximum = -lpmin(bounds, equalities, inequalities,
                         {name: -1 for name in total_coef})
        return minimum, maximum

    direct = run(base)
    if direct is None:
        return None
    branches = [branch for branch in (run(constraints) for constraints in options)
                if branch is not None]
    return dict(minimum=direct[0], maximum=direct[1], branches=branches)


def group_of(ledger, portion):
    """Return the live basket group attached to a portion, if any.

    A whole-basket move can spread one registered group across two piles; the
    live membership is always resolved from the current basket rows rather than
    any single stored portion pointer.
    """
    group_id = portion.get('basket_group')
    if not group_id:
        return None
    group = ledger.get('basket_groups', group_id, False)
    if not group:
        return None
    here = [basket_id for basket_id in group['baskets']
            if ledger.get('baskets', basket_id)['portion'] == portion['id']]
    if not here:
        return None
    return dict(group, baskets=sorted(here))


def group_baskets(ledger, group):
    return [ledger.get('baskets', basket_id) for basket_id in group['baskets']]


def group_mass(ledger, group):
    total = {key: Fraction(0) for key in COMPONENTS}
    for basket in group_baskets(ledger, group):
        for key in COMPONENTS:
            total[key] += basket['mass'][key]
    return total


def volume_evidence(ledger, group):
    """Readings and per-basket bounds backing a portion's structure decision.

    A reading is supporting evidence when at least one of its baskets is live
    on this pile; readings that also span baskets carried elsewhere stay in the
    audit trail because they still constrain this pile's volumes.
    """
    basket_ids = set(group['baskets'])
    readings = [row for row in ledger.rows('basket_readings').values()
                if set(row['baskets']) & basket_ids]
    return dict(group=group['id'], portion=group['portion'], baskets=sorted(basket_ids),
                readings=sorted(row['id'] for row in readings),
                bounds={basket_id: (ledger.get('baskets', basket_id)['lower'],
                                    ledger.get('baskets', basket_id)['upper'])
                        for basket_id in sorted(basket_ids)})
