"""The aesthetic score is exact integer maths (ten-thousandths, half-up)."""
import ast, hashlib, inspect, json, math, os, random, sys
from fractions import Fraction
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core import poaw as P

HERE = os.path.dirname(os.path.abspath(__file__))
S = P.SCORE_SCALE


def half_up(fr: Fraction) -> int:                      # independent: exact rational, round half up
    return math.floor(fr + Fraction(1, 2))


def _grid(rnd):
    return [[rnd.randrange(16) for _ in range(16)] for _ in range(16)]


def _independent(grid):
    """Everything recomputed from the raw grid with exact fractions (no shared helpers)."""
    n = 16
    hit = sum(1 for r in range(n) for c in range(n // 2) if grid[r][c] == grid[r][n - 1 - c]) + \
          sum(1 for c in range(n) for r in range(n // 2) if grid[r][c] == grid[n - 1 - r][c])
    sym = half_up(Fraction(hit, 256) * S)
    ent = half_up(Fraction(len({v for row in grid for v in row}), 16) * S)
    avg = Fraction(sum(sum(r) for r in grid), 256)
    bal = half_up(max(Fraction(0), 1 - abs(avg - Fraction(15, 2)) / Fraction(15, 2)) * S)
    d = cnt = 0
    for r in range(n):
        for c in range(n):
            if c + 1 < n: d += abs(grid[r][c] - grid[r][c + 1]); cnt += 1
            if r + 1 < n: d += abs(grid[r][c] - grid[r + 1][c]); cnt += 1
    har = half_up(max(Fraction(0), 1 - Fraction(d, cnt) / 15) * S)
    tot = half_up(Fraction(3, 10) * sym + Fraction(3, 10) * ent + Fraction(1, 5) * bal + Fraction(1, 5) * har)
    return sym, ent, bal, har, tot


def test_random_grids_match_an_independent_exact_rational_computation():
    rnd = random.Random(5)
    for _ in range(3000):
        g = _grid(rnd)
        got = (P.symmetry_q(g), P.entropy_q(g), P.balance_q(g), P.harmony_q(g))
        want = _independent(g)
        assert got == want[:4]
        assert P.total_q(*got) == want[4]


def test_every_possible_component_value_matches_exact_rationals():
    for hit in range(257):
        assert P.round_div(hit * S, 256) == half_up(Fraction(hit, 256) * S)
    for tot in range(15 * 256 + 1):                    # every possible cell sum
        den = 15 * 256
        exact = half_up((1 - abs(Fraction(tot, 256) - Fraction(15, 2)) / Fraction(15, 2)) * S)
        assert P.round_div((den - abs(2 * tot - den)) * S, den) == exact
    for d in range(15 * 480 + 1):                      # every possible neighbour-difference sum
        den = 15 * 480
        assert P.round_div((den - d) * S, den) == half_up((1 - Fraction(d, 480) / 15) * S)


def test_ties_are_rounded_up_not_by_float_noise():
    # 8 mirror pairs out of 256 = 0.03125 exactly: a tie. Half-up -> 0.0313 (the old float code gave 0.0312)
    assert P.round_div(8 * S, 256) == 313
    # total tie: (3s+3e+2b+2h) % 10 == 5 always rounds up
    assert P.total_q(1, 0, 0, 1) == 1 and P.total_q(5, 0, 0, 0) == 2 and P.total_q(0, 0, 0, 5) == 1


def test_float_api_is_exactly_q_over_scale():
    for i in range(200):
        h = hashlib.sha256(b"x%d" % i).hexdigest()
        sc = P.aesthetic_score(h)
        for k in ("symmetry", "entropy", "balance", "harmony", "total"):
            assert sc[k] == sc[k + "_q"] / S
        g = P.hash_to_grid(h)
        assert P.symmetry_score(g) == sc["symmetry"] and P.harmony_score(h) == sc["harmony"]


def test_rarity_is_a_pure_integer_comparison():
    for thr, name, boost in P.RARITY_TABLE_Q[:-1]:
        for era in range(6):
            edge = thr - era * P.ERA_BOOST_Q
            assert P.nft_rarity_q(edge, era)[0] == name or any(
                t > thr for t, *_ in P.RARITY_TABLE_Q if t > thr and edge + era * 5 >= t)
            below = P.nft_rarity_q(edge - 1, era)[0]
            assert below != name or edge - 1 + era * 5 >= thr
    assert P.nft_rarity_q(6420, 0) == ("Uncommon", 15) and P.nft_rarity_q(6419, 0) == ("Common", 5)
    assert P.nft_rarity_q(6415, 2) == ("Uncommon", 15)           # 6415 + 2*5 = 6425 >= 6420
    for q in range(0, 10001, 7):                                  # old float API == integer API
        for era in (0, 1, 3):
            assert P.nft_rarity(q / S, era) == P.nft_rarity_q(q, era)


def test_consensus_score_path_contains_no_floating_point():
    names = ["round_div", "symmetry_q", "entropy_q", "balance_q", "harmony_q", "total_q",
             "aesthetic_score_q", "nft_rarity_q"]
    for name in names:
        tree = ast.parse(inspect.getsource(getattr(P, name)))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Div), f"{name}: true division"
            assert not (isinstance(node, ast.Constant) and isinstance(node.value, float)), f"{name}: float literal"
            assert not (isinstance(node, ast.Name) and node.id in ("float", "round")), f"{name}: float/round"


def test_reference_vector_file_is_current_and_reproduced():
    import tools.gen_poaw_vectors as gen
    want = gen.build()
    have = json.load(open(os.path.join(HERE, "docs", "poaw_vectors.json")))
    assert have == json.loads(json.dumps(want)), "regenerate with: python3 tools/gen_poaw_vectors.py"
    # and an independent re-check of the stored vectors
    assert all(P.total_q(*c[:4]) == c[4] for c in have["total_cases"])
    for h, s, e, b, hr, t in have["hash_cases"]:
        assert P.aesthetic_score_q(h) == (s, e, b, hr, t)
        assert _independent(P.hash_to_grid(h)) == (s, e, b, hr, t)


def test_yuma_boost_uses_integer_half_up_per_mille():
    from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
    for total_q, expect_pm in ((6420, 1000 + 64), (6425, 1000 + 64), (6450, 1000 + 65), (6449, 1000 + 64)):
        r = ValidatorRegistry()
        v = ValidatorInfo(address="ART1" + "0" * 40, stake=1000.0, ema_bond=0.0, registered_at=0)
        r.validators[v.address] = v
        r.yuma_check("h", total_q / S, 10**6)
        ema_sat = round(v.ema_bond * 1e8)
        assert ema_sat == (1000 * 10**8 * 5 * expect_pm) // (100 * 1000)


def test_standalone_miner_scores_are_identical_incl_integers():
    from test_standalone_miner import _load_standalone
    sa = _load_standalone()
    for i in range(300):
        h = hashlib.sha256(b"sa%d" % i).hexdigest()
        a, b = P.aesthetic_score(h), sa.aesthetic_score(h)
        for k in ("symmetry", "entropy", "balance", "harmony", "total",
                  "symmetry_q", "entropy_q", "balance_q", "harmony_q", "total_q"):
            assert a[k] == b[k], (k, h[:8])
