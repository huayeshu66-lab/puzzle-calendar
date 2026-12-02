"""Public content-engine interface, with fresh verification after generation."""
import time

from . import __version__, maze, nonogram, sudoku
from .common import Budget, GenerationError, Limits, derived_seed, finite_nonnegative, make_report, stable_hash

ADAPTERS = {'sudoku': sudoku, 'nonogram': nonogram, 'maze': maze}
SIZES = {'sudoku': (4, 9), 'nonogram': (5, 10), 'maze': (10, 15)}


def capabilities():
    return {
        'engine_version': __version__,
        'puzzle_types': {name: {'sizes': list(SIZES[name]), 'ruleset_version': adapter.RULESET_VERSION,
                              'proof_method': 'tree' if name == 'maze' else 'enumeration'}
                         for name, adapter in ADAPTERS.items()},
        'count_range': [1, 50], 'difficulty_rating': False, 'pdf_export': False,
        'skill_installed': False, 'deduplication': ['exact','rotations','reflections','sudoku_digit_relabeling'],
        'difficulty_status': 'not_evaluated',
    }


def _adapter(candidate):
    name = candidate.get('type_id') if isinstance(candidate, dict) else None
    return ADAPTERS.get(name) if isinstance(name, str) else None


def solve_puzzle(candidate, *, limits=None):
    adapter = _adapter(candidate)
    if adapter is None:
        return make_report(candidate, Budget(limits), [], status='invalid',
                           search_complete=False, errors=['unsupported or missing type_id'])
    return adapter.solve(candidate, limits=limits)


def validate_answer(candidate, solution):
    adapter = _adapter(candidate)
    errors = adapter.validate_solution(candidate, solution) if adapter else ['unsupported or missing type_id']
    return {'valid': not errors, 'errors': errors, 'method':'direct_rule_check',
            'engine_version':__version__}


def _rotate(board):
    return [list(row) for row in zip(*board[::-1])]


def canonical_hash(candidate):
    """Conservative D4 deduplication; Sudoku additionally normalizes digits.

    This is not a full graph-isomorphism canonicalizer. It intentionally does
    not claim all Sudoku band/row/stack equivalences or entrance/exit swaps.
    """
    name = candidate['type_id']
    forms = []
    if name == 'sudoku':
        board = candidate['clues']
        for _ in range(4):
            for transformed in (board, [row[::-1] for row in board]):
                symbols = {}
                flat = []
                for row in transformed:
                    for n in row:
                        if n:
                            symbols.setdefault(n, len(symbols) + 1)
                        flat.append(symbols[n] if n else 0)
                forms.append(flat)
            board = _rotate(board)
    elif name == 'nonogram':
        rows, cols = candidate['clues']['row_runs'], candidate['clues']['col_runs']
        for _ in range(4):
            forms += [[rows, cols], [[r[::-1] for r in rows], cols[::-1]]]
            rows, cols = [c[::-1] for c in cols], rows[::-1]
    else:
        n = candidate['params']['rows']
        clues = candidate['clues']
        directions = ['north','east','south','west']
        for mirrored in (False, True):
            for turns in range(4):
                def transform(cell):
                    r, c = cell
                    if mirrored:
                        c = n-1-c
                    for _ in range(turns):
                        r, c = c, n-1-r
                    return [r,c]
                def opening(port):
                    edge = port['outside_edge']
                    if mirrored and edge in ('east','west'):
                        edge = 'west' if edge == 'east' else 'east'
                    return [transform(port['cell']), directions[(directions.index(edge)+turns)%4]]
                passages = sorted(sorted([transform(e['from']), transform(e['to'])]) for e in clues['passages'])
                forms.append([passages, opening(clues['entrance']), opening(clues['exit'])])
    return stable_hash({'type_id':name, 'ruleset_version':candidate['ruleset_version'],
                        'params':candidate['params'], 'form':min(forms)})


def generate_batch(type_id, size, count, seed, *, limits=None, total_timeout_seconds=600):
    """Return a complete verified batch or raise; no partial success is returned."""
    if not isinstance(type_id, str) or type_id not in ADAPTERS:
        raise ValueError('unsupported puzzle type')
    if type(size) is not int or size not in SIZES[type_id]:
        raise ValueError('unsupported size for puzzle type')
    if type(count) is not int or not 1 <= count <= 50:
        raise ValueError('count must be an integer from 1 to 50')
    if type(seed) not in (str, int) or isinstance(seed, bool):
        raise ValueError('seed must be a string or integer')
    if not finite_nonnegative(total_timeout_seconds):
        raise ValueError('total_timeout_seconds must be finite and nonnegative')
    limits = limits if limits is not None else Limits()
    Budget(limits)  # Validate the public budget argument even for bad/empty jobs.
    started = time.monotonic()
    def remaining_limits():
        remaining = total_timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise GenerationError('batch timeout; no complete batch was produced')
        return Limits(limits.max_nodes, min(limits.timeout_seconds, remaining))
    adapter = ADAPTERS[type_id]
    if type_id == 'sudoku':
        box = 2 if size == 4 else 3
        params = {'size':size,'box_rows':box,'box_cols':box}
    else:
        params = {'rows':size,'cols':size}
        if type_id == 'nonogram':
            params['colors'] = 2
    puzzles, answers, validation, seen = [], [], [], set()
    for slot in range(1, count+1):
        for attempt in range(100):
            local_seed = derived_seed(__version__, seed, type_id, size, slot, 0, attempt)
            candidate = adapter.generate(params, local_seed, limits=remaining_limits())
            # Fresh solve only receives the public puzzle. Generation's own
            # checks are insufficient evidence at this public boundary.
            report = adapter.solve(candidate, limits=remaining_limits())
            if report['status'] != 'unique' or not report['proof_complete']:
                raise GenerationError(f"fresh verification failed: {report['status']}")
            answer = report['solutions'][0]
            check = validate_answer(candidate, answer)
            if not check['valid']:
                raise GenerationError('independent answer check failed')
            digest = canonical_hash(candidate)
            if digest in seen:
                continue
            seen.add(digest)
            puzzle_id = f'P{slot:04d}'
            puzzles.append({'puzzle_id':puzzle_id, **candidate})
            answers.append({'puzzle_id':puzzle_id, 'solution':answer, 'solution_hash':report['solution_hashes'][0]})
            evidence = {k:v for k,v in report.items() if k != 'solutions'}
            evidence.update(puzzle_id=puzzle_id, canonical_hash=digest,
                            answer_check=check, generation_attempt=attempt, derived_seed=str(local_seed))
            validation.append(evidence)
            break
        else:
            raise GenerationError(f'duplicate exhaustion at slot {slot}; no complete batch was produced')
    remaining_limits()
    return {'engine_version':__version__, 'status':'content_verified', 'publication_ready':False,
            'difficulty_status':'not_evaluated', 'seed':seed, 'count':count,
            'type_id':type_id,'size':size, 'puzzles':puzzles, 'answers':answers,
            'validation':validation, 'elapsed_ms':round((time.monotonic()-started)*1000,3)}
