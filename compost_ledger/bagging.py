"""分袋记法与来源限额提货的约束模型。

筛分工次把整堆筛成 2..6 个成品袋，每袋有独立编号、称量见证和三分量称重
（b 可降解干质 / i 惰性干质 / w 水）。另有若干条“几袋合称”见证，每条给出
一个具名袋集合中某原始料号 U 的可降解干质合计克数；见证之间允许覆盖同一袋。

未知量 x_j 是第 j 袋中料号 U 的可降解干质克数。它满足：

* 0 <= x_j <= 该袋实测可降解干质 B_j（每袋该来源量不超过该袋可降解干质）；
* sum_j x_j == 实际入筛的 U 来源可降解干质（各袋加总等于入筛来源量）；
* 每条合称见证：sum_{j in 具名集合} x_j == 见证克数。

称量闭合（各袋三分量之和等于入筛向量）由 handling.screen 先走原有
SCREEN_*_IMBALANCE 争议路径；本模块只在闭合后判定见证系统是否同时成立，
并在后续提货时对任意线性累计量（每车按所占原袋比例加权）求精确上下界。

求解用 Fraction 精确运算 + 顶点枚举（变量至多 6 个、界约束至多 12 条），
不引入第三方依赖，也不把同比摊出的账面分配当成实测值。
"""
from fractions import Fraction
from itertools import combinations

from .store import number, require, text

BAG_MIN_COUNT = 2
BAG_MAX_COUNT = 6
COMPONENTS = ('b', 'i', 'w')

POLICY_JOINT = 'joint'
POLICY_INDEPENDENT = 'independent'
_POLICY_ALIASES = {
    'joint': POLICY_JOINT, 'whole': POLICY_JOINT, 'whole_order': POLICY_JOINT,
    'whole-order': POLICY_JOINT, 'order_wide': POLICY_JOINT, 'order-wide': POLICY_JOINT,
    'recheck': POLICY_JOINT, 'reassess': POLICY_JOINT, 'cumulative': POLICY_JOINT,
    'each_recheck': POLICY_JOINT, 'each-recheck': POLICY_JOINT,
    'independent': POLICY_INDEPENDENT, 'per_truck': POLICY_INDEPENDENT,
    'per-truck': POLICY_INDEPENDENT, 'car_note': POLICY_INDEPENDENT,
    'car-note': POLICY_INDEPENDENT, 'standalone': POLICY_INDEPENDENT,
    'own_proof': POLICY_INDEPENDENT, 'own-proof': POLICY_INDEPENDENT,
    'reserve': POLICY_INDEPENDENT, 'signed_bound': POLICY_INDEPENDENT,
}


def normalize_policy(value):
    if value is None:
        return POLICY_JOINT
    require(isinstance(value, str), 'ORDER_POLICY_INVALID')
    key = value.strip().lower().replace('-', '_').replace(' ', '_')
    require(key in _POLICY_ALIASES, 'ORDER_POLICY_INVALID')
    return _POLICY_ALIASES[key]


def _pick(mapping, *keys):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def bag_vector(value):
    """Parse a three-component weighing vector into Fractions."""
    require(isinstance(value, dict) and all(key in value for key in COMPONENTS),
            'INVALID_BAG_WEIGHT')
    return {key: number(value[key]) for key in COMPONENTS}


def parse_bagging(data):
    """Extract and normalize the explicitly enabled bag notation.

    Returns None when the request does not use the bag notation.  Accepted shapes:

    * ``{"bagging": {"source": "U", "bags": [...], "witnesses": [...]}}``
    * top-level ``{"bags": [...], "bag_source": "U", "bag_witnesses": [...]}``
    * ``outputs.product.bags`` carrying the same structure
    """
    raw = None
    if isinstance(data.get('bagging'), dict):
        raw = data['bagging']
    elif isinstance(data.get('bags'), list):
        raw = data
    else:
        outputs = data.get('outputs')
        product = outputs.get('product') if isinstance(outputs, dict) else None
        if isinstance(product, list):
            raw = dict(bags=product,
                       source=_pick(data, 'bag_source', 'source'),
                       witnesses=_pick(outputs, 'witnesses', 'bag_witnesses',
                                       'source_witnesses'))
        elif isinstance(product, dict) and isinstance(product.get('bags'), list):
            raw = product
    if raw is None:
        return None

    source = _pick(raw, 'source', 'bag_source', 'source_id', 'material')
    if source is None and raw is data:
        source = _pick(data, 'bag_source', 'source')
    source = text(source)

    raw_bags = raw.get('bags')
    require(isinstance(raw_bags, list), 'INVALID_BAG_SPEC')
    require(BAG_MIN_COUNT <= len(raw_bags) <= BAG_MAX_COUNT, 'BAG_COUNT_RANGE')

    bags, seen_ids = [], set()
    for index, item in enumerate(raw_bags):
        require(isinstance(item, dict), 'INVALID_BAG_SPEC')
        bid = text(_pick(item, 'id', 'bag', 'bag_id', 'name', 'code', 'number'))
        require(bid not in seen_ids, 'BAG_ID_DUPLICATE')
        seen_ids.add(bid)
        witness = text(_pick(item, 'witness', 'evidence', 'weigh_witness', 'scale_witness'))
        amounts = bag_vector(_pick(item, 'amounts', 'vector', 'weight_vector', 'weighing'))
        require(sum(amounts.values()) > 0, 'BAG_EMPTY_WEIGHT')
        position = item.get('position')
        if position is not None:
            position = text(position)
        bags.append(dict(id=bid, witness=witness, position=position, amounts=amounts))

    raw_witnesses = _pick(raw, 'witnesses', 'bag_witnesses', 'source_witnesses',
                          'claims', 'coweighs')
    if raw_witnesses is None:
        raw_witnesses = _pick(data, 'bag_witnesses', 'source_witnesses', 'witness_claims')
    require(raw_witnesses is None or isinstance(raw_witnesses, list), 'INVALID_BAG_WITNESS')

    witnesses = []
    for index, item in enumerate(raw_witnesses or []):
        require(isinstance(item, dict), 'INVALID_BAG_WITNESS')
        members = _pick(item, 'bags', 'bag_ids', 'members', 'includes', 'named_bags')
        require(isinstance(members, list) and members, 'INVALID_BAG_WITNESS')
        member_ids = []
        for member in members:
            bid = text(member)
            require(bid in seen_ids, 'BAG_WITNESS_BAG_UNKNOWN')
            if bid not in member_ids:
                member_ids.append(bid)
        grams = number(_pick(item, 'grams', 'amount', 'value', 'total', 'mass', 'u_grams'))
        require(grams >= 0, 'INVALID_BAG_WITNESS')
        witness = text(_pick(item, 'witness', 'evidence', 'witness_id', 'ref', 'certificate'))
        wid = _pick(item, 'id', 'key', 'code')
        if wid is not None:
            wid = text(wid)
        witnesses.append(dict(id=wid, witness=witness, bags=member_ids, grams=grams,
                              index=index))

    return dict(source=source, bags=bags, witnesses=witnesses)


def gauss_unique(rows, n):
    """Solve ``rows`` (each ``(coeffs length n, rhs)``) over Fraction.

    Returns ``(status, solution)`` where status is ``'unique'``, ``'infinite'``
    or ``'inconsistent'``.
    """
    matrix = [[Fraction(c) for c in coeffs] + [Fraction(rhs)] for coeffs, rhs in rows]
    row_count = len(matrix)
    pivot_row = 0
    pivots = []
    for col in range(n):
        pivot = next((r for r in range(pivot_row, row_count) if matrix[r][col] != 0), None)
        if pivot is None:
            continue
        matrix[pivot], matrix[pivot_row] = matrix[pivot_row], matrix[pivot]
        pivot_value = matrix[pivot_row][col]
        matrix[pivot_row] = [value / pivot_value for value in matrix[pivot_row]]
        for r in range(row_count):
            if r != pivot_row and matrix[r][col] != 0:
                factor = matrix[r][col]
                matrix[r] = [a - factor * b for a, b in zip(matrix[r], matrix[pivot_row])]
        pivots.append(col)
        pivot_row += 1
        if pivot_row == row_count:
            break
    for row in matrix:
        if all(value == 0 for value in row[:n]) and row[n] != 0:
            return 'inconsistent', None
    if len(pivots) < n:
        return 'infinite', None
    solution = [Fraction(0)] * n
    for r, col in enumerate(pivots):
        solution[col] = matrix[r][n]
    return 'unique', solution


def _satisfies(point, inequalities):
    for coeffs, rhs in inequalities:
        if sum(c * x for c, x in zip(coeffs, point)) > rhs:
            return False
    return True


def polytope_vertices(n, equalities, bounds):
    """Enumerate vertices of the bounded polytope defined by equalities + box bounds.

    ``equalities``: list of ``(coeffs, rhs)``; ``bounds``: list of ``(lo, hi)``
    with ``None`` for an open side (bag systems always give both).
    """
    inequalities = []
    for j, (lo, hi) in enumerate(bounds):
        if lo is not None:
            coeffs = [Fraction(0)] * n
            coeffs[j] = -1
            inequalities.append((coeffs, Fraction(-lo)))
        if hi is not None:
            coeffs = [Fraction(0)] * n
            coeffs[j] = 1
            inequalities.append((coeffs, Fraction(hi)))

    vertices = []
    seen = set()

    def consider(extra):
        status, point = gauss_unique(list(equalities) + list(extra), n)
        if status != 'unique' or point is None:
            return
        if not _satisfies(point, inequalities):
            return
        key = tuple(point)
        if key not in seen:
            seen.add(key)
            vertices.append(point)

    # Equality system alone may already pin every variable.
    consider([])
    # A vertex is pinned by the equalities plus at most n active bound planes.
    for size in range(1, n + 1):
        for combo in combinations(inequalities, size):
            active = [(coeffs, rhs) for coeffs, rhs in combo]
            consider(active)
    return vertices


def extrema(vertices, coeffs):
    """Exact min/max of ``sum coeff_j x_j`` over enumerated vertices."""
    values = [sum(c * x for c, x in zip(coeffs, point)) for point in vertices]
    return dict(min=min(values), max=max(values))


def build_system(spec, source_grams):
    """Build equalities/bounds for a normalized bag spec."""
    bags = spec['bags']
    n = len(bags)
    index = {bag['id']: j for j, bag in enumerate(bags)}
    equalities = [([Fraction(1)] * n, Fraction(source_grams))]
    for witness in spec['witnesses']:
        coeffs = [Fraction(0)] * n
        for bid in witness['bags']:
            coeffs[index[bid]] += 1
        equalities.append((coeffs, Fraction(witness['grams'])))
    bounds = [(Fraction(0), bag['amounts']['b']) for bag in bags]
    return n, equalities, bounds, index


def analyze_spec(spec, source_grams):
    """Full feasibility/range analysis for a screening submission."""
    n, equalities, bounds, index = build_system(spec, source_grams)
    vertices = polytope_vertices(n, equalities, bounds)
    if not vertices:
        return dict(feasible=False, vertices=[], ranges={}, objectives={})
    ranges = {}
    for bid, j in index.items():
        bound = extrema(vertices, [Fraction(1) if k == j else Fraction(0) for k in range(n)])
        ranges[bid] = bound
    return dict(feasible=True, vertices=vertices, ranges=ranges, index=index)


def system_from_lot(lot):
    """Rebuild the constraint system stored on a settled screening lot."""
    spec = lot['bagging']
    source_grams = lot['allocation']['source_grams']
    return build_system(spec, source_grams)


def evaluate_delivery(lot, deliveries, pending_bag=None, pending_delta=None):
    """Cumulative source-U bounds for committed deliveries plus one pending truck.

    Each delivery record carries ``bag`` (bag id) and ``delta`` (the truck's
    fraction of that bag's original weighed mass; uniform in-bag mixing makes
    the carried U amount scale by the same fraction of the latent x_j).
    """
    n, equalities, bounds, index = system_from_lot(lot)
    vertices = polytope_vertices(n, equalities, bounds)
    require(bool(vertices), 'BAG_WITNESS_CONFLICT')
    coeffs = [Fraction(0)] * n
    for delivery in deliveries:
        coeffs[index[delivery['bag']]] += Fraction(delivery['delta'])
    truck_bounds = None
    if pending_bag is not None:
        j = index[pending_bag]
        delta = Fraction(pending_delta)
        coeffs[j] += delta
        truck_coeffs = [Fraction(0)] * n
        truck_coeffs[j] = delta
        truck_bounds = extrema(vertices, truck_coeffs)
    return dict(vertices=vertices, cumulative=extrema(vertices, coeffs),
                truck=truck_bounds, coefficients=coeffs)


def fraction_of_original(truck_amounts, bag_amounts):
    """Fraction of a bag's original weighed vector taken by one proportional truck."""
    original_mass = sum(bag_amounts.values(), Fraction(0))
    truck_mass = sum(truck_amounts.values(), Fraction(0))
    require(original_mass > 0 and truck_mass > 0, 'INVALID_DISPATCH_AMOUNTS')
    return truck_mass / original_mass
