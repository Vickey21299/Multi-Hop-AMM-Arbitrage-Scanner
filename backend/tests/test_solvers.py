import numpy as np
import pytest

from app.engine import Engine
from app.synthetic import generate, perturb

BASES = ["WETH", "USDC", "USDT", "DAI", "WBTC"]


def ids(opps):
    return {o["id"] for o in opps}


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("hops", [3, 4])
def test_all_solvers_agree(seed, hops):
    u = generate(150, seed=seed, noise=0.03)
    eng = Engine(u, hops, BASES, fee_multiplier=1.0)
    naive, _ = eng.solve("naive")
    pruned, st = eng.solve("pruned")
    vector, _ = eng.solve("vector")
    assert ids(naive) == ids(pruned) == ids(vector)
    assert len(naive) > 0, "test graph should contain at least one arbitrage"
    for a, b in zip(sorted(naive, key=lambda o: o["id"]), sorted(pruned, key=lambda o: o["id"])):
        # Same optimum up to the integer "staircase": exact simulation floors every hop (a 6-decimal
        # token loses up to 1 micro-unit), so either optimiser can land one floor-step higher.
        assert abs(a["profit_eth"] - b["profit_eth"]) <= 1e-8 + 1e-5 * abs(b["profit_eth"])


def test_pruning_reduces_work():
    u = generate(400, seed=7, noise=0.01)
    eng = Engine(u, 4, BASES)
    _, sn = eng.solve("naive")
    _, sp = eng.solve("pruned")
    assert sp["expanded"] < sn["expanded"]


def test_incremental_equals_full_rescan():
    u = generate(300, seed=5, noise=0.02)
    eng = Engine(u, 3, BASES)
    eng.solve("vector")
    rng = np.random.default_rng(0)
    changed = perturb(u, 25, rng, size=0.05)
    inc, st = eng.apply_updates(changed)
    assert st["cycles_reevaluated"] <= st["cycles_total"]
    fresh = Engine(u, 3, BASES)
    full, _ = fresh.solve("vector")
    assert ids(inc) == ids(full)
