"""Bounded exact solver and independent rule checker for classic Sudoku.

The answer is a complete matrix. Zero represents a blank only in clues.
Only 4 x 4 / 2 x 2 and 9 x 9 / 3 x 3 box configurations are supported.
"""

TYPE_ID = "sudoku"
RULESET_VERSION = "sudoku_classic_v1"


def _parameter_errors(params):
    if not isinstance(params, dict):
        return ["params must be an object"]
    errors = []
    size = params.get("size")
    if type(size) is not int or size not in (4, 9):
        return ["params.size must be 4 or 9"]
    box = 2 if size == 4 else 3
    for key in ("box_rows", "box_cols"):
        if type(params.get(key)) is not int or params[key] != box:
            errors.append(f"params.{key} must be {box} for size {size}")
    if set(params) - {"size", "box_rows", "box_cols"}:
        errors.append("params contains unsupported fields")
    return errors


def _matrix_errors(matrix, size, field, minimum):
    if not isinstance(matrix, list) or len(matrix) != size:
        return [f"{field} must contain {size} rows"]
    errors = []
    for row_index, row in enumerate(matrix):
        if not isinstance(row, list) or len(row) != size:
            errors.append(f"{field}[{row_index}] must contain {size} cells")
            continue
        for col_index, value in enumerate(row):
            if type(value) is not int or not minimum <= value <= size:
                errors.append(f"{field}[{row_index}][{col_index}] must be an integer from {minimum} to {size}")
    return errors


def validate_input(candidate):
    """Check the public puzzle only; generator claims are never inspected."""
    if not isinstance(candidate, dict):
        return ["candidate must be an object"]
    errors = []
    if candidate.get("type_id") != TYPE_ID:
        errors.append("type_id must be sudoku")
    if candidate.get("ruleset_version") != RULESET_VERSION:
        errors.append("unsupported ruleset_version")
    parameter_errors = _parameter_errors(candidate.get("params"))
    errors.extend(parameter_errors)
    if parameter_errors:
        return errors
    size = candidate["params"]["size"]
    clues = candidate.get("clues")
    matrix_errors = _matrix_errors(clues, size, "clues", 0)
    errors.extend(matrix_errors)
    if matrix_errors:
        return errors
    box = candidate["params"]["box_rows"]
    units = [(f"row {r}", clues[r]) for r in range(size)]
    units += [(f"column {c}", [clues[r][c] for r in range(size)]) for c in range(size)]
    for r in range(0, size, box):
        for c in range(0, size, box):
            units.append((f"box ({r}, {c})", [clues[y][x]
                         for y in range(r, r + box) for x in range(c, c + box)]))
    for name, values in units:
        givens = [value for value in values if value]
        if len(givens) != len(set(givens)):
            errors.append(f"duplicate givens in {name}")
    return errors


def _enumerate(clues, box, budget, solutions):
    """Append at most two grids; return whether the whole search completed."""
    size = len(clues)
    board = [row[:] for row in clues]
    full = (1 << size) - 1
    rows, columns, boxes = [0] * size, [0] * size, [0] * size
    for row in range(size):
        for col in range(size):
            value = board[row][col]
            if value:
                bit = 1 << (value - 1)
                rows[row] |= bit
                columns[col] |= bit
                boxes[(row // box) * box + col // box] |= bit

    def visit():
        budget.tick()
        choice = None
        fewest = size + 1
        for row in range(size):
            for col in range(size):
                if board[row][col]:
                    continue
                box_index = (row // box) * box + col // box
                available = full & ~(rows[row] | columns[col] | boxes[box_index])
                count = available.bit_count()
                if count == 0:
                    return False
                if count < fewest:
                    choice = (row, col, box_index, available)
                    fewest = count
            if fewest == 1:
                break
        if choice is None:
            solutions.append([row[:] for row in board])
            return len(solutions) >= 2
        row, col, box_index, available = choice
        while available:
            bit = available & -available
            available ^= bit
            board[row][col] = bit.bit_length()
            rows[row] |= bit
            columns[col] |= bit
            boxes[box_index] |= bit
            stop = visit()
            board[row][col] = 0
            rows[row] ^= bit
            columns[col] ^= bit
            boxes[box_index] ^= bit
            if stop:
                return True
        return False

    return not visit()


def solve(candidate, *, limits=None):
    """Count exact answers up to two, never claiming uniqueness on interruption."""
    from .common import Budget, BudgetExceeded, make_report

    budget = Budget(limits)
    errors = validate_input(candidate)
    if errors:
        return make_report(candidate, budget, [], status="invalid",
                           search_complete=False, errors=errors)
    solutions = []
    try:
        complete = _enumerate(candidate["clues"], candidate["params"]["box_rows"],
                              budget, solutions)
        # Two distinct witnesses already prove non-uniqueness. A deadline
        # reached during final reporting must not discard that proof.
        if len(solutions) < 2:
            budget.tick(0)
    except BudgetExceeded as exc:
        return make_report(candidate, budget, solutions, status="unknown",
                           search_complete=False, limit_reason=exc.reason)
    status = "multiple" if len(solutions) == 2 else "unique" if solutions else "unsat"
    return make_report(candidate, budget, solutions, status=status, search_complete=complete)


def validate_solution(candidate, solution):
    """Directly check each clue, row, column and box without running the solver."""
    errors = validate_input(candidate)
    if errors:
        return errors
    size = candidate["params"]["size"]
    matrix_errors = _matrix_errors(solution, size, "solution", 1)
    if matrix_errors:
        return matrix_errors
    target = set(range(1, size + 1))
    for row in range(size):
        if set(solution[row]) != target:
            errors.append(f"solution row {row} must contain each digit once")
        for col in range(size):
            given = candidate["clues"][row][col]
            if given and solution[row][col] != given:
                errors.append(f"solution[{row}][{col}] does not match the clue")
    for col in range(size):
        if {solution[row][col] for row in range(size)} != target:
            errors.append(f"solution column {col} must contain each digit once")
    box = candidate["params"]["box_rows"]
    for row in range(0, size, box):
        for col in range(0, size, box):
            values = {solution[y][x] for y in range(row, row + box)
                      for x in range(col, col + box)}
            if values != target:
                errors.append(f"solution box ({row}, {col}) must contain each digit once")
    return errors


def generate(params, seed, *, limits=None):
    """Return a reproducible unique puzzle, with no answer or difficulty claim.

    All clue-removal searches share one Budget. At most size**2 candidate
    removals are attempted, and no partially generated puzzle is returned
    when the budget expires.
    """
    import random

    from .common import Budget, BudgetExceeded, GenerationError, derived_seed

    if not isinstance(params, dict):
        raise GenerationError("params must be an object")
    normalized = dict(params)
    size = normalized.get("size")
    if type(size) is int and size in (4, 9):
        box = 2 if size == 4 else 3
        normalized.setdefault("box_rows", box)
        normalized.setdefault("box_cols", box)
    errors = _parameter_errors(normalized)
    if errors:
        raise GenerationError("; ".join(errors))
    budget = Budget(limits)
    rng = random.Random(derived_seed(TYPE_ID, RULESET_VERSION, normalized, seed))
    try:
        budget.tick()

        def shuffled(values):
            values = list(values)
            rng.shuffle(values)
            return values

        # Row/band, column/stack and digit permutations preserve classic boxes.
        row_order = [group * box + row for group in shuffled(range(box))
                     for row in shuffled(range(box))]
        col_order = [group * box + col for group in shuffled(range(box))
                     for col in shuffled(range(box))]
        digits = shuffled(range(1, size + 1))
        board = [[digits[(box * row + row // box + col) % size]
                  for col in col_order] for row in row_order]
        if rng.randrange(2):
            board = [list(row) for row in zip(*board)]
        puzzle = {"type_id": TYPE_ID, "ruleset_version": RULESET_VERSION,
                  "params": normalized, "clues": board}
        errors = validate_solution(puzzle, board)
        if errors:
            raise GenerationError("generated full grid failed independent rule checks")
        cells = shuffled(range(size * size))
        target_blanks = size * size * 3 // 5
        removed = 0
        for index in cells:
            budget.tick()
            row, col = divmod(index, size)
            saved = board[row][col]
            board[row][col] = 0
            solutions = []
            complete = _enumerate(board, box, budget, solutions)
            if complete and len(solutions) == 1:
                removed += 1
            else:
                board[row][col] = saved
            if removed == target_blanks:
                break
        budget.tick(0)
        if removed < target_blanks:
            raise GenerationError("unable to remove enough clues while preserving uniqueness")
        return puzzle
    except BudgetExceeded as exc:
        raise GenerationError(f"generation budget exhausted: {exc.reason}") from exc
