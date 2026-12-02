"""Deterministic, uncalibrated-human difficulty model specified by PRD §6.4.

Ratings are product filters, not empirically calibrated human difficulty. Exact
uniqueness is established separately by puzzle_engine. No search is performed
for Sudoku or Nonogram ratings, and a supplied answer is never a deduction aid.
"""
from collections import deque
from itertools import combinations

from puzzle_engine import sudoku, nonogram, maze

MODEL_VERSION = 'difficulty_model_v0'
STRATEGY_ORDER = ('naked_single', 'hidden_single', 'locked_candidates', 'naked_pair',
                  'line_pattern_intersection', 'tree_path_features')
ADAPTERS = {'sudoku': sudoku, 'nonogram': nonogram, 'maze': maze}


def _report(trace=None, metrics=None, *, label=None, reason=None, solution=None,
            logic_verified=False, errors=None):
    trace = trace or []
    used = {step['strategy'] for step in trace}
    strategies = [strategy for strategy in STRATEGY_ORDER if strategy in used]
    depths = {}
    for step in trace:
        depths[step['step_id']] = 1 + max((depths[s] for s in step.get('depends_on', [])), default=0)
    measures = dict(metrics or {})
    measures.update(step_count=len(trace), max_dependency_depth=max(depths.values(), default=0))
    return {'model_version': MODEL_VERSION, 'status': 'rated' if label else 'uncalibrated',
            'label': label, 'reason': reason, 'strategy_set': strategies,
            'hardest_strategy': strategies[-1] if strategies else None,
            'metrics': measures, 'trace': trace, 'search_used': False,
            'logic_verified': logic_verified, 'deduced_solution': solution,
            'errors': errors or [], 'human_calibrated': False}


def evaluate_difficulty(candidate, solution=None, *, max_steps=10000):
    """Rate one supported candidate; uncertainty never produces a label.

    ``max_steps`` bounds deductive trace steps. The maze's optional path is
    independently checked; when absent, a bounded tree traversal derives it.
    ``solution`` is intentionally ignored by the two logical puzzle raters.
    """
    if type(max_steps) is not int or max_steps < 0:
        raise ValueError('max_steps must be a nonnegative integer')
    type_id = candidate.get('type_id') if isinstance(candidate, dict) else None
    adapter = ADAPTERS.get(type_id) if isinstance(type_id, str) else None
    errors = adapter.validate_input(candidate) if adapter else ['unsupported or missing type_id']
    if errors:
        return _report(reason='invalid_input', errors=errors)
    if max_steps == 0:
        return _report(reason='max_steps')
    if type_id == 'sudoku':
        return _sudoku(candidate, max_steps)
    if type_id == 'nonogram':
        return _nonogram(candidate, max_steps)
    return _maze(candidate, solution, max_steps)


def _sudoku(candidate, max_steps):
    n = candidate['params']['size']; box = candidate['params']['box_rows']
    board = [row[:] for row in candidate['clues']]
    cells = [(r, c) for r in range(n) for c in range(n)]
    rows = [[(r, c) for c in range(n)] for r in range(n)]
    cols = [[(r, c) for r in range(n)] for c in range(n)]
    boxes = [[(r, c) for r in range(y, y + box) for c in range(x, x + box)]
             for y in range(0, n, box) for x in range(0, n, box)]
    units = rows + cols + boxes
    peers = {p: sorted(set().union(*(set(unit) for unit in units if p in unit)) - {p}) for p in cells}
    domains = {p: set() if board[p[0]][p[1]] else set(range(1, n + 1)) -
               {board[r][c] for r, c in peers[p]} for p in cells}
    origin = {p: set() for p in cells}
    trace = []

    def finish(reason=None):
        solved = all(board[r][c] for r, c in cells)
        if solved and not sudoku.validate_solution(candidate, board) and reason is None:
            advanced = any(s['strategy'] in ('locked_candidates', 'naked_pair') for s in trace)
            return _report(trace, {'size': n, 'filled_cells': n*n},
                           label='normal' if advanced else 'easy',
                           solution=board, logic_verified=True)
        return _report(trace, {'size': n, 'filled_cells': sum(bool(board[r][c]) for r,c in cells)},
                       reason=reason or 'contradiction')

    def record(strategy, premises, assignments, eliminations, **details):
        step_id = f'step_{len(trace) + 1:04d}'
        dependencies = set().union(*(origin[p] for p in premises))
        step = {'step_id': step_id, 'strategy': strategy,
                'premise_cells': [list(p) for p in premises],
                'depends_on': sorted(dependencies),
                'assignments': [{'cell': list(p), 'value': value} for p, value in assignments],
                'eliminations': [{'cell': list(p), 'values': sorted(values)} for p, values in sorted(eliminations.items())],
                **details}
        for p, value in assignments:
            board[p[0]][p[1]] = value
            domains[p] = set()
            origin[p].add(step_id)
        for p, values in eliminations.items():
            domains[p] -= values
            origin[p].add(step_id)
        trace.append(step)

    def assign(strategy, p, value, premises):
        eliminations = {q: {value} for q in peers[p] if value in domains[q]}
        record(strategy, premises, [(p, value)], eliminations)

    while True:
        if all(board[r][c] for r,c in cells):
            return finish()
        # Missing candidates or a missing digit with no place proves a conflict.
        if any(not board[r][c] and not domains[r,c] for r,c in cells):
            return finish('contradiction')
        for unit in units:
            present = {board[r][c] for r,c in unit}
            if any(value not in present and not any(value in domains[p] for p in unit) for value in range(1,n+1)):
                return finish('contradiction')
        if len(trace) >= max_steps:
            return finish('max_steps')
        chosen = next((p for p in cells if len(domains[p]) == 1), None)
        if chosen is not None:
            assign('naked_single', chosen, next(iter(domains[chosen])), [chosen])
            continue
        hidden = None
        for unit in units:
            for value in range(1, n + 1):
                positions = [p for p in unit if value in domains[p]]
                if len(positions) == 1:
                    hidden = (positions[0], value, unit)
                    break
            if hidden:
                break
        if hidden:
            assign('hidden_single', *hidden)
            continue
        if n == 4:
            return finish('stalled')
        locked = None
        # Pointing first (boxes), then claiming (rows, columns). Unit ordering is
        # part of this versioned contract and never depends on set iteration.
        for source in boxes + rows + cols:
            for value in range(1, n + 1):
                positions = [p for p in source if value in domains[p]]
                if len(positions) < 2:
                    continue
                for target in units:
                    if source == target or not all(p in target for p in positions):
                        continue
                    effects = {p: {value} for p in target if p not in source and value in domains[p]}
                    if effects:
                        locked = (source, target, value, effects)
                        break
                if locked:
                    break
            if locked:
                break
        if locked:
            source, target, value, effects = locked
            record('locked_candidates', source, [], effects,
                   source_unit=[list(p) for p in source], target_unit=[list(p) for p in target], value=value)
            continue
        pair = None
        for unit in units:
            for a, b in combinations([p for p in unit if len(domains[p]) == 2], 2):
                values = domains[a]
                if values != domains[b] or sum(domains[p] == values for p in unit) != 2:
                    continue
                effects = {p: domains[p] & values for p in unit if p not in (a,b) and domains[p] & values}
                if effects:
                    pair = (unit, a, b, values.copy(), effects)
                    break
            if pair:
                break
        if pair:
            unit, a, b, values, effects = pair
            record('naked_pair', [a,b], [], effects, unit=[list(p) for p in unit],
                   pair_cells=[list(a),list(b)], values=sorted(values))
            continue
        return finish('stalled')


def _patterns(length, runs):
    """Enumerate one line's placements, not combinations of whole-board answers."""
    patterns = []
    def place(index, start, mask):
        if index == len(runs):
            patterns.append(tuple(int(bool(mask & (1 << c))) for c in range(length)))
            return
        remaining = sum(runs[index:]) + len(runs) - index - 1
        for pos in range(start, length - remaining + 1):
            place(index + 1, pos + runs[index] + 1, mask | (((1 << runs[index]) - 1) << pos))
    place(0, 0, 0)
    return patterns


def _nonogram(candidate, max_steps):
    nr, nc = candidate['params']['rows'], candidate['params']['cols']
    board = [[None] * nc for _ in range(nr)]
    lines = [('row', r, [(r,c) for c in range(nc)], _patterns(nc,runs))
             for r,runs in enumerate(candidate['clues']['row_runs'])]
    lines += [('col', c, [(r,c) for r in range(nr)], _patterns(nr,runs))
              for c,runs in enumerate(candidate['clues']['col_runs'])]
    ambiguous = sum(len(patterns) >= 2 for _,_,_,patterns in lines) / len(lines)
    origin = {}; trace = []; last_changed_round = 0; round_index = 0

    def finish(reason=None):
        metrics = {'rounds': last_changed_round, 'ambiguous_ratio': ambiguous,
                   'filled_cells': sum(value is not None for row in board for value in row)}
        if reason is None and not nonogram.validate_solution(candidate, board):
            label = 'easy' if last_changed_round <= 3 and ambiguous <= .8 else 'normal'
            return _report(trace, metrics, label=label, solution=board, logic_verified=True)
        return _report(trace, metrics, reason=reason or 'contradiction')

    while True:
        round_index += 1; changed = False
        for axis, index, cells, initial_patterns in lines:
            patterns = [p for p in initial_patterns if all(board[r][c] is None or board[r][c] == value for (r,c),value in zip(cells,p))]
            if not patterns:
                return finish('contradiction')
            forced = [(p, patterns[0][i]) for i,p in enumerate(cells)
                      if board[p[0]][p[1]] is None and all(pattern[i] == patterns[0][i] for pattern in patterns)]
            if not forced:
                continue
            if len(trace) >= max_steps:
                return finish('max_steps')
            step_id = f'step_{len(trace) + 1:04d}'
            trace.append({'step_id': step_id, 'strategy': 'line_pattern_intersection',
                          'round': round_index, 'axis': axis, 'line_index': index,
                          'possible_patterns': len(patterns), 'premise_cells': [list(p) for p in cells],
                          'depends_on': sorted({origin[p] for p in cells if p in origin}),
                          'assignments': [{'cell':list(p),'value':v} for p,v in forced], 'eliminations': []})
            for (r,c),value in forced:
                board[r][c] = value
                origin[r,c] = step_id
            changed = True; last_changed_round = round_index
        if all(value is not None for row in board for value in row):
            return finish()
        if not changed:
            return finish('stalled')


def _maze(candidate, solution, max_steps):
    clues = candidate['clues']; nr = candidate['params']['rows']; nc = candidate['params']['cols']
    adjacency = {(r,c): [] for r in range(nr) for c in range(nc)}
    for edge in clues['passages']:
        a,b = tuple(edge['from']),tuple(edge['to'])
        adjacency[a].append(b); adjacency[b].append(a)
    start, end = tuple(clues['entrance']['cell']), tuple(clues['exit']['cell'])
    parent = {start: None}; queue = deque([start]); visited = 0
    while queue:
        if visited >= max_steps:
            return _report(reason='max_steps')
        cell = queue.popleft(); visited += 1
        for neighbor in sorted(adjacency[cell]):
            if neighbor not in parent:
                parent[neighbor] = cell; queue.append(neighbor)
    path = []; cell = end
    while cell is not None:
        path.append(list(cell)); cell = parent[cell]
    path.reverse()
    if solution is not None and maze.validate_solution(candidate, solution):
        return _report(reason='invalid_solution', errors=['supplied maze path failed direct validation'])
    errors = maze.validate_solution(candidate, path)
    if errors:
        return _report(reason='invalid_solution', errors=errors)
    internal = path[1:-1]
    junctions = sum(len(adjacency[tuple(cell)]) >= 3 for cell in internal)
    d, N = len(path)-1, nr*nc
    j = junctions / len(internal) if internal else 0.0
    # Off-path leaf depths describe side branches without altering the v0 label.
    on_path = {tuple(cell) for cell in path}; off = deque()
    seen = set(on_path); depths = []
    for p in sorted(on_path):
        for neighbor in sorted(adjacency[p]):
            if neighbor not in seen:
                seen.add(neighbor); off.append((neighbor,1))
    while off:
        cell, depth = off.popleft()
        if len(adjacency[cell]) == 1:
            depths.append(depth)
        for neighbor in sorted(adjacency[cell]):
            if neighbor not in seen:
                seen.add(neighbor); off.append((neighbor,depth+1))
    metrics = {'d':d, 'N':N, 'd_over_N':d/N, 'j':j, 'internal_path_nodes':len(internal),
               'path_junctions':junctions, 'dead_end_depths':sorted(depths),
               'max_dead_end_depth':max(depths,default=0),
               'mean_dead_end_depth':sum(depths)/len(depths) if depths else 0.0}
    trace = [{'step_id':'step_0001','strategy':'tree_path_features','depends_on':[],
              'path':path,'path_internal_degrees':[len(adjacency[tuple(p)]) for p in internal]}]
    return _report(trace, metrics, label='easy' if d/N <= .45 and j <= .35 else 'normal', solution=path)
