"""Bounded exact solver and independent checker for black-and-white Nonograms.

Runs use positive integers and [] for an empty line. Solutions are matrices of
integer 0 (white) and 1 (black), with rows and columns read in their given order.
"""

TYPE_ID = "nonogram"
RULESET_VERSION = "nonogram_bw_v1"


def _parameter_errors(params):
    if not isinstance(params, dict):
        return ["params must be an object"]
    errors = []
    rows, cols = params.get("rows"), params.get("cols")
    if type(rows) is not int or type(cols) is not int or (rows, cols) not in ((5, 5), (10, 10)):
        errors.append("params.rows and params.cols must specify 5x5 or 10x10")
    if type(params.get("colors")) is not int or params["colors"] != 2:
        errors.append("params.colors must be 2")
    if set(params) - {"rows", "cols", "colors"}:
        errors.append("params contains unsupported fields")
    return errors


def validate_input(candidate):
    """Validate data shape and each line, leaving logical contradictions to solve."""
    if not isinstance(candidate, dict):
        return ["candidate must be an object"]
    errors = []
    if candidate.get("type_id") != TYPE_ID:
        errors.append("type_id must be nonogram")
    if candidate.get("ruleset_version") != RULESET_VERSION:
        errors.append("unsupported ruleset_version")
    parameter_errors = _parameter_errors(candidate.get("params"))
    errors.extend(parameter_errors)
    if parameter_errors:
        return errors
    rows, cols = candidate["params"]["rows"], candidate["params"]["cols"]
    clues = candidate.get("clues")
    if not isinstance(clues, dict):
        return errors + ["clues must be an object"]
    if set(clues) - {"row_runs", "col_runs"}:
        errors.append("clues contains unsupported fields")
    for name, line_count, line_length in (("row_runs", rows, cols), ("col_runs", cols, rows)):
        lines = clues.get(name)
        if not isinstance(lines, list) or len(lines) != line_count:
            errors.append(f"clues.{name} must contain {line_count} lines")
            continue
        for index, runs in enumerate(lines):
            label = f"clues.{name}[{index}]"
            if not isinstance(runs, list):
                errors.append(f"{label} must be a list")
            elif any(type(value) is not int or value <= 0 for value in runs):
                errors.append(f"{label} must contain positive integers; use [] for an empty line")
            elif sum(runs) + max(0, len(runs) - 1) > line_length:
                errors.append(f"{label} cannot fit in a line of length {line_length}")
    return errors


def _runs(values):
    """Reconstruct runs directly from cells; no solver domains are consulted."""
    runs, current = [], 0
    for value in values:
        if value == 1:
            current += 1
        elif current:
            runs.append(current)
            current = 0
    if current:
        runs.append(current)
    return runs


def validate_solution(candidate, solution):
    """Independently reconstruct all row and column runs from a supplied answer."""
    errors = validate_input(candidate)
    if errors:
        return errors
    rows, cols = candidate["params"]["rows"], candidate["params"]["cols"]
    if not isinstance(solution, list) or len(solution) != rows:
        return [f"solution must contain {rows} rows"]
    for row_index, row in enumerate(solution):
        if not isinstance(row, list) or len(row) != cols:
            errors.append(f"solution[{row_index}] must contain {cols} cells")
            continue
        for col_index, value in enumerate(row):
            if type(value) is not int or value not in (0, 1):
                errors.append(f"solution[{row_index}][{col_index}] must be integer 0 or 1")
    if errors:
        return errors
    clues = candidate["clues"]
    for row in range(rows):
        if _runs(solution[row]) != clues["row_runs"][row]:
            errors.append(f"solution row {row} does not match row_runs")
    for col in range(cols):
        if _runs(solution[row][col] for row in range(rows)) != clues["col_runs"][col]:
            errors.append(f"solution column {col} does not match col_runs")
    return errors


def solve(candidate, *, limits=None):
    """Enumerate up to two answers, preserving uncertainty on budget exhaustion."""
    from .common import Budget, BudgetExceeded, make_report

    budget = Budget(limits)
    errors = validate_input(candidate)
    if errors:
        return make_report(candidate, budget, [], status="invalid",
                           search_complete=False, errors=errors)
    solutions = []
    try:
        complete = _enumerate(candidate, budget, solutions)
        # Two complete answers already prove multiplicity; no unfinished
        # uniqueness search remains to be invalidated by a later clock check.
        if len(solutions) < 2:
            budget.tick(0)
    except BudgetExceeded as exc:
        return make_report(candidate, budget, solutions, status="unknown",
                           search_complete=False, limit_reason=exc.reason)
    status = "multiple" if len(solutions) == 2 else "unique" if solutions else "unsat"
    return make_report(candidate, budget, solutions, status=status, search_complete=complete)


def _line_patterns(length, runs, budget):
    """Place runs with mandatory white separators, representing black cells as bits."""
    patterns = []
    needed = [sum(runs[i:]) + len(runs) - i - 1 for i in range(len(runs))]

    def place(index, start, mask):
        budget.tick()
        if index == len(runs):
            patterns.append(mask)
            return
        run = runs[index]
        for position in range(start, length - needed[index] + 1):
            place(index + 1, position + run + 1,
                  mask | (((1 << run) - 1) << position))

    place(0, 0, 0)
    return patterns


def _propagate(domains, size, budget):
    """Intersect line patterns and propagate forced cells until stable."""
    from collections import deque

    queue = deque(range(2 * size))
    pending = set(queue)
    full = (1 << size) - 1
    while queue:
        budget.tick()
        line_index = queue.popleft()
        pending.remove(line_index)
        patterns = domains[line_index]
        if not patterns:
            return False
        all_black, any_black = full, 0
        for pattern in patterns:
            all_black &= pattern
            any_black |= pattern
        forced_white = full ^ any_black
        for position in range(size):
            cell_bit = 1 << position
            if not (all_black | forced_white) & cell_bit:
                continue
            other_index = size + position if line_index < size else position
            other_bit = 1 << (line_index % size)
            black = bool(all_black & cell_bit)
            current = domains[other_index]
            retained = [pattern for pattern in current if bool(pattern & other_bit) == black]
            if not retained:
                return False
            if len(retained) < len(current):
                domains[other_index] = retained
                if other_index not in pending:
                    queue.append(other_index)
                    pending.add(other_index)
    return True


def _enumerate(candidate, budget, solutions):
    """Use one caller-owned budget; append at most two distinct complete grids."""
    budget.tick()
    size = candidate["params"]["rows"]
    clues = candidate["clues"]
    if sum(map(sum, clues["row_runs"])) != sum(map(sum, clues["col_runs"])):
        return True
    domains = [_line_patterns(size, runs, budget)
               for runs in clues["row_runs"] + clues["col_runs"]]

    def visit(current):
        budget.tick()
        if not _propagate(current, size, budget):
            return False
        if all(len(patterns) == 1 for patterns in current[:size]):
            solutions.append([[int(bool(current[row][0] & (1 << col)))
                               for col in range(size)] for row in range(size)])
            return len(solutions) == 2
        line_index = min((i for i, patterns in enumerate(current) if len(patterns) > 1),
                         key=lambda i: len(current[i]))
        for pattern in current[line_index]:
            branch = current[:]
            branch[line_index] = [pattern]
            if visit(branch):
                return True
        return False

    return not visit(domains)


def generate(params, seed, *, limits=None):
    """Generate a binary pattern, derive clues, and retain only a proven unique one.

    All attempts share a single budget. A failed or interrupted search never
    returns a candidate, and no answer or difficulty claim is embedded in it.
    """
    import random

    from .common import Budget, BudgetExceeded, GenerationError, derived_seed

    if not isinstance(params, dict):
        raise GenerationError("params must be an object")
    normalized = dict(params)
    normalized.setdefault("colors", 2)
    errors = _parameter_errors(normalized)
    if errors:
        raise GenerationError("; ".join(errors))
    size = normalized["rows"]
    budget = Budget(limits)
    try:
        for attempt in range(100):
            budget.tick()
            rng = random.Random(derived_seed(TYPE_ID, RULESET_VERSION, normalized, seed, attempt))
            density = rng.uniform(0.45, 0.65)
            board = [[int(rng.random() < density) for _ in range(size)] for _ in range(size)]
            black_count = sum(map(sum, board))
            if not size * size // 5 <= black_count <= size * size * 4 // 5:
                continue
            candidate = {
                "type_id": TYPE_ID,
                "ruleset_version": RULESET_VERSION,
                "params": normalized,
                "clues": {
                    "row_runs": [_runs(row) for row in board],
                    "col_runs": [_runs(board[row][col] for row in range(size)) for col in range(size)],
                },
            }
            solutions = []
            complete = _enumerate(candidate, budget, solutions)
            if complete and len(solutions) == 1:
                errors = validate_solution(candidate, solutions[0])
                if errors:
                    raise GenerationError("generated answer failed independent run checks")
                budget.tick(0)
                return candidate
    except BudgetExceeded as exc:
        raise GenerationError(f"generation budget exhausted: {exc.reason}") from exc
    raise GenerationError("no unique nonogram found within 100 attempts")
