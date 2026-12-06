import numpy as np

from app.graph import build_graph
from app.models import Pool, Token, Universe
from app.optimizer import amount_out_exact, compose, golden_section, optimal_input, simulate_float


def tri_universe(skew=1.03, fee=30):
    toks = [Token(0, "WETH", "a", 18, 1.0), Token(1, "USDC", "b", 6), Token(2, "DAI", "c", 18)]
    e18, e6 = 10**18, 10**6
    pools = [
        Pool(0, "p0", "X", 0, 1, 1000 * e18, 3_000_000 * e6, fee),                 # 1 WETH = 3000 USDC
        Pool(1, "p1", "X", 1, 2, 2_000_000 * e6, int(2_000_000 * skew) * e18, fee),  # USDC -> DAI mispriced
        Pool(2, "p2", "X", 2, 0, 3_000_000 * e18, 1000 * e18, fee),                 # 3000 DAI = 1 WETH
    ]
    return Universe(toks, pools)


def test_closed_form_matches_brute_force():
    u = tri_universe()
    g = build_graph(u)
    cyc = [0, 2, 4]  # WETH->USDC->DAI->WETH
    p, s = compose(cyc, g)
    x, prof = optimal_input(p, s)
    assert prof > 0
    xs = np.linspace(0, 3 * x, 20001)
    brute = max(simulate_float(v, cyc, g) - v for v in xs)
    assert abs(brute - prof) / prof < 1e-6
    gx, gp = golden_section(cyc, g)
    assert abs(gp - prof) / prof < 1e-6
    assert abs(gx - x) / x < 1e-3


def test_virtual_pool_equals_simulation():
    g = build_graph(tri_universe())
    p, s = compose([0, 2, 4], g)
    for x in (1e15, 1e18, 5e19):
        assert abs(p * x / (1 + s * x) - simulate_float(x, [0, 2, 4], g)) / x < 1e-9


def test_no_arb_when_consistent():
    g = build_graph(tri_universe(skew=1.0))
    p, _ = compose([0, 2, 4], g)
    assert p < 1  # fees make a consistent triangle unprofitable


def test_exact_matches_uniswap_formula():
    # UniswapV2Library: amountInWithFee = x*997; out = aIWF*rOut / (rIn*1000 + aIWF)
    x, ri, ro = 10**18, 123 * 10**18, 456 * 10**6
    expected = (x * 997 * ro) // (ri * 1000 + x * 997)
    assert amount_out_exact(x, ri, ro, 3000) == expected
