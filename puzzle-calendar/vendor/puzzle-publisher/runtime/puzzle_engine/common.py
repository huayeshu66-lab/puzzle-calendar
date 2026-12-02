"""Resource and evidence contracts shared by puzzle adapters."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import time

class BudgetExceeded(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)

class GenerationError(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)

def finite_nonnegative(value):
    if type(value) not in (int,float) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False

@dataclass(frozen=True)
class Limits:
    max_nodes: int = 200000
    timeout_seconds: float = 10.0

    def __post_init__(self):
        if type(self.max_nodes) is not int or self.max_nodes < 0:
            raise ValueError('max_nodes must be a nonnegative integer')
        if not finite_nonnegative(self.timeout_seconds):
            raise ValueError('timeout_seconds must be a finite nonnegative number')

class Budget:
    def __init__(self, limits=None):
        self.limits = limits if limits is not None else Limits()
        if not isinstance(self.limits, Limits):
            raise ValueError('limits must be a Limits instance')
        self.nodes = 0
        self.started = time.monotonic()

    @property
    def elapsed_ms(self):
        return (time.monotonic() - self.started) * 1000

    def tick(self, n=1):
        if type(n) is not int or n < 0:
            raise ValueError('tick increment must be a nonnegative integer')
        if self.elapsed_ms >= self.limits.timeout_seconds * 1000:
            raise BudgetExceeded('timeout')
        if self.nodes + n > self.limits.max_nodes:
            raise BudgetExceeded('max_nodes')
        self.nodes += n

def stable_hash(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return sha256(encoded.encode('utf-8')).hexdigest()

def derived_seed(*parts):
    return int(stable_hash(list(parts)), 16)

def make_report(candidate, budget, solutions, *, status, search_complete,
                proof_method='enumeration', proof_checks=None, errors=None,
                limit_reason=None):
    if status not in {'unique','multiple','unsat','unknown','invalid'}:
        raise ValueError('unrecognized solve status')
    if proof_method not in {'enumeration','tree'}:
        raise ValueError('unrecognized proof method')
    if len(solutions) > 2 or len({stable_hash(s) for s in solutions}) != len(solutions):
        raise ValueError('solver must return at most two distinct solutions')
    if status == 'unique':
        if len(solutions) != 1:
            raise ValueError('unique requires one solution')
        if proof_method == 'enumeration' and search_complete is not True:
            raise ValueError('unique requires complete enumeration')
        if proof_method == 'tree' and (search_complete is not None or not proof_checks or not all(v is True for v in proof_checks.values())):
            raise ValueError('unique tree requires all structure checks')
    if status == 'unsat' and (solutions or search_complete is not True):
        raise ValueError('unsat requires complete empty search')
    if status == 'multiple' and len(solutions) != 2:
        raise ValueError('multiple requires two distinct solutions')
    if status == 'unknown' and (len(solutions) > 1 or search_complete is not False):
        raise ValueError('unknown requires incomplete search and at most one solution')
    puzzle = {k: candidate.get(k) for k in ('type_id','ruleset_version','params','clues')} if isinstance(candidate,dict) else {'invalid_input_type':type(candidate).__name__}
    try:
        puzzle_hash = stable_hash(puzzle)
        rule_hash = stable_hash({'type_id':puzzle.get('type_id'),'ruleset_version':puzzle.get('ruleset_version')})
        hash_valid = True
    except (ValueError, TypeError, RecursionError):
        if status != 'invalid':
            raise
        # Non-JSON Python inputs have no canonical puzzle identity. Never
        # fabricate a normal content hash for them or fail to report invalid.
        puzzle_hash, rule_hash, hash_valid = None, None, False
    return {
        'status': status, 'solutions_found': len(solutions),
        'search_complete': search_complete, 'proof_complete': status in {'unique','multiple','unsat'},
        'proof_method': proof_method, 'proof_checks': proof_checks or {},
        'solutions': solutions, 'solution_hashes':[stable_hash(s) for s in solutions],
        'solver_id': f"{puzzle.get('type_id','invalid')}_stdlib", 'solver_version':'0.1.0',
        'puzzle_hash': puzzle_hash, 'puzzle_hash_valid':hash_valid,
        'rule_hash': rule_hash,
        'elapsed_ms': round(budget.elapsed_ms,3), 'nodes':budget.nodes,
        'limits':asdict(budget.limits), 'limit_reason':limit_reason, 'errors':errors or [],
    }
