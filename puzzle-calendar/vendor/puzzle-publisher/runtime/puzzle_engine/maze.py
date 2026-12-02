"""Bounded perfect-maze generation, tree proof and independent path checks.

Passages use ordered [row, column] endpoints. The solution is an entrance-to-exit
list of cells, without repeated cells. Outside openings are not internal edges.
"""
from collections import deque
import random

from .common import Budget, BudgetExceeded, GenerationError, derived_seed, make_report

TYPE_ID = "maze"
RULESET_VERSION = "maze_perfect_v1"


def _parameter_errors(params):
    if not isinstance(params, dict):
        return ["params must be an object"]
    rows, cols = params.get("rows"), params.get("cols")
    errors = []
    if type(rows) is not int or type(cols) is not int or rows != cols or rows not in (10, 15):
        errors.append("params.rows and params.cols must both be 10 or both be 15")
    if set(params) - {"rows", "cols"}:
        errors.append("params contains unsupported fields")
    return errors


def _valid_cell(cell, rows, cols):
    return (isinstance(cell, list) and len(cell) == 2
            and type(cell[0]) is int and type(cell[1]) is int
            and 0 <= cell[0] < rows and 0 <= cell[1] < cols)


def _opening_errors(opening, rows, cols, name):
    if not isinstance(opening, dict) or set(opening) != {"cell", "outside_edge"}:
        return [f"clues.{name} must contain cell and outside_edge"]
    if not _valid_cell(opening["cell"], rows, cols):
        return [f"clues.{name}.cell must be an in-bounds integer cell"]
    row, col = opening["cell"]
    valid_sides = {"north": row == 0, "east": col == cols - 1,
                   "south": row == rows - 1, "west": col == 0}
    side = opening["outside_edge"]
    if not isinstance(side, str) or not valid_sides.get(side, False):
        return [f"clues.{name}.outside_edge must open outward from its boundary cell"]
    return []


def validate_input(candidate):
    """Validate all public fields and prove the entire graph is a tree via DSU."""
    if not isinstance(candidate, dict):
        return ["candidate must be an object"]
    errors = []
    if candidate.get("type_id") != TYPE_ID:
        errors.append("type_id must be maze")
    if candidate.get("ruleset_version") != RULESET_VERSION:
        errors.append("unsupported ruleset_version")
    parameter_errors = _parameter_errors(candidate.get("params"))
    errors.extend(parameter_errors)
    if parameter_errors:
        return errors
    rows, cols = candidate["params"]["rows"], candidate["params"]["cols"]
    clues = candidate.get("clues")
    if not isinstance(clues, dict) or set(clues) != {"passages", "entrance", "exit"}:
        return errors + ["clues must contain passages, entrance and exit"]
    for name in ("entrance", "exit"):
        errors.extend(_opening_errors(clues[name], rows, cols, name))
    if (isinstance(clues["entrance"], dict) and isinstance(clues["exit"], dict)
            and clues["entrance"].get("cell") == clues["exit"].get("cell")):
        errors.append("entrance and exit must use different cells")
    passages = clues["passages"]
    if not isinstance(passages, list):
        return errors + ["clues.passages must be an array"]
    cell_count = rows * cols
    if len(passages) != cell_count - 1:
        errors.append("perfect maze must have exactly rows*cols-1 internal passages")
    # A valid board has at most this many distinct orthogonal pairs. Reject
    # oversized malformed input without iterating an unbounded edge collection.
    if len(passages) > rows * (cols - 1) + cols * (rows - 1):
        return errors + ["clues.passages exceeds the board's possible internal edges"]
    seen = set()
    edge_errors = []
    for index, edge in enumerate(passages):
        field = f"clues.passages[{index}]"
        if not isinstance(edge, dict) or set(edge) != {"from", "to"}:
            edge_errors.append(f"{field} must contain from and to")
            continue
        if not _valid_cell(edge["from"], rows, cols) or not _valid_cell(edge["to"], rows, cols):
            edge_errors.append(f"{field} endpoints must be in-bounds integer cells")
            continue
        a, b = tuple(edge["from"]), tuple(edge["to"])
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
            edge_errors.append(f"{field} must join orthogonally adjacent cells")
        if a >= b:
            edge_errors.append(f"{field} must put the lexicographically smaller endpoint first")
        key = tuple(sorted((a, b)))
        if key in seen:
            edge_errors.append(f"{field} duplicates an undirected passage")
        seen.add(key)
    if edge_errors:
        return errors + edge_errors

    # Disjoint-set union is independent of the solver's breadth-first traversal.
    parent = list(range(cell_count))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    cyclic = False
    for a, b in seen:
        left, right = root(a[0] * cols + a[1]), root(b[0] * cols + b[1])
        if left == right:
            cyclic = True
        else:
            parent[right] = left
    if cyclic:
        errors.append("perfect maze must be acyclic")
    if len({root(index) for index in range(cell_count)}) != 1:
        errors.append("perfect maze must connect every grid cell")
    return errors


def _tree_path(candidate, budget):
    """Independently traverse all cells; reaching the exit alone is insufficient."""
    rows, cols = candidate["params"]["rows"], candidate["params"]["cols"]
    clues = candidate["clues"]
    adjacency = {(row, col): [] for row in range(rows) for col in range(cols)}
    for edge in clues["passages"]:
        budget.tick()
        a, b = tuple(edge["from"]), tuple(edge["to"])
        adjacency[a].append(b)
        adjacency[b].append(a)
    start, end = tuple(clues["entrance"]["cell"]), tuple(clues["exit"]["cell"])
    parents = {start: None}
    queue = deque([start])
    acyclic = True
    while queue:
        budget.tick()
        cell = queue.popleft()
        for neighbor in adjacency[cell]:
            if neighbor == parents[cell]:
                continue
            if neighbor in parents:
                acyclic = False
            else:
                parents[neighbor] = cell
                queue.append(neighbor)
    checks = {"all_cells_connected": len(parents) == rows * cols,
              "edge_count_is_nodes_minus_one": len(clues["passages"]) == rows * cols - 1,
              "acyclic": acyclic}
    path = []
    if end in parents:
        cell = end
        while cell is not None:
            budget.tick()
            path.append(list(cell))
            cell = parents[cell]
        path.reverse()
    checks["path_valid"] = not validate_solution(candidate, path)
    budget.tick(0)
    return path, checks


def solve(candidate, *, limits=None):
    """Prove a unique simple route only after validating the whole perfect maze."""
    budget = Budget(limits)
    errors = validate_input(candidate)
    if errors:
        return make_report(candidate, budget, [], status="invalid", proof_method="tree",
                           search_complete=False, errors=errors)
    try:
        path, checks = _tree_path(candidate, budget)
    except BudgetExceeded as exc:
        return make_report(candidate, budget, [], status="unknown", proof_method="tree",
                           search_complete=False, limit_reason=exc.reason)
    if not all(checks.values()):
        return make_report(candidate, budget, [], status="invalid", proof_method="tree",
                           search_complete=False, proof_checks=checks,
                           errors=["independent tree or path proof failed"])
    return make_report(candidate, budget, [path], status="unique", search_complete=None,
                       proof_method="tree", proof_checks=checks)


def validate_solution(candidate, solution):
    """Check actual endpoints and every path edge directly, without solving."""
    errors = validate_input(candidate)
    if errors:
        return errors
    rows, cols = candidate["params"]["rows"], candidate["params"]["cols"]
    if not isinstance(solution, list) or not 2 <= len(solution) <= rows * cols:
        return ["solution must be a simple entrance-to-exit cell sequence"]
    if any(not _valid_cell(cell, rows, cols) for cell in solution):
        return ["solution cells must be in-bounds integer [row, column] pairs"]
    clues = candidate["clues"]
    if solution[0] != clues["entrance"]["cell"]:
        errors.append("solution must start at the entrance")
    if solution[-1] != clues["exit"]["cell"]:
        errors.append("solution must end at the exit")
    cells = [tuple(cell) for cell in solution]
    if len(set(cells)) != len(cells):
        errors.append("solution must not revisit a cell")
    passages = {(tuple(edge["from"]), tuple(edge["to"])) for edge in clues["passages"]}
    for index, (a, b) in enumerate(zip(cells, cells[1:])):
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) != 1:
            errors.append(f"solution step {index} is not orthogonal and adjacent")
        elif tuple(sorted((a, b))) not in passages:
            errors.append(f"solution step {index} crosses a wall")
    return errors


def generate(params, seed, *, limits=None):
    """Build and independently verify a seeded spanning tree within one budget."""
    errors = _parameter_errors(params)
    if errors:
        raise GenerationError("; ".join(errors))
    normalized = dict(params)
    rows, cols = normalized["rows"], normalized["cols"]
    budget = Budget(limits)
    rng = random.Random(derived_seed(TYPE_ID, RULESET_VERSION, normalized, seed))
    try:
        start = (rng.randrange(rows), rng.randrange(cols))
        stack, visited, edges = [start], {start}, []
        while stack:
            budget.tick()
            row, col = stack[-1]
            neighbors = [(r, c) for r, c in ((row - 1, col), (row, col + 1),
                                            (row + 1, col), (row, col - 1))
                         if 0 <= r < rows and 0 <= c < cols and (r, c) not in visited]
            if not neighbors:
                stack.pop()
                continue
            neighbor = rng.choice(neighbors)
            a, b = sorted(((row, col), neighbor))
            edges.append({"from": list(a), "to": list(b)})
            visited.add(neighbor)
            stack.append(neighbor)
        edges.sort(key=lambda edge: (edge["from"], edge["to"]))
        candidate = {"type_id": TYPE_ID, "ruleset_version": RULESET_VERSION,
                     "params": normalized,
                     "clues": {"passages": edges,
                               "entrance": {"cell": [0, rng.randrange(cols)], "outside_edge": "north"},
                               "exit": {"cell": [rows - 1, rng.randrange(cols)], "outside_edge": "south"}}}
        errors = validate_input(candidate)
        if errors:
            raise GenerationError("generated graph failed validation: " + "; ".join(errors))
        _, checks = _tree_path(candidate, budget)
        if not all(checks.values()):
            raise GenerationError("generated graph failed independent tree or path checks")
        budget.tick(0)
        return candidate
    except BudgetExceeded as exc:
        raise GenerationError(f"generation budget exhausted: {exc.reason}") from exc
