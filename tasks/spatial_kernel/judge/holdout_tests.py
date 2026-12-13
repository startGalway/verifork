"""Holdout test case & dynamic workload generator for spatial_kernel.

All randomized holdout workloads and hidden A/B benchmark clouds are generated
dynamically from a per-evaluation cryptographic seed supplied by the trusted
host orchestrator (never hardcoded in the repository).

Categorizes failures into:
- `edge_cases`: empty/single, zero radius, negative coords, asymmetric weights,
  extreme finite IEEE-754 scales (overflow/subnormal underflow), exact radial
  kernel precision, and strict ValueError input validation guards.
- `randomized_inputs`: fresh per-run dynamic seeds covering uniform clouds,
  clustered Gaussian hotspots, same-shape (N=2200, R=5.0) anti-hardcoding checks,
  and anisotropic strips.
"""

from __future__ import annotations

import math
import random
from typing import Any


def assert_close_outputs(
    base_out: tuple[list[float], list[int]],
    cand_out: Any,
    case_name: str,
    rel_tol: float = 1e-8,
    abs_tol: float = 1e-8,
) -> None:
    if not isinstance(cand_out, (tuple, list)) or len(cand_out) != 2:
        raise AssertionError(
            f"{case_name}: expected (scores, counts) pair, got {type(cand_out).__name__}"
        )
    b_scores, b_counts = base_out
    c_scores, c_counts = cand_out
    if not isinstance(c_scores, list) or not isinstance(c_counts, list):
        raise AssertionError(f"{case_name}: scores and counts must be lists")
    if len(c_scores) != len(b_scores) or len(c_counts) != len(b_counts):
        raise AssertionError(
            f"{case_name}: length mismatch base=({len(b_scores)},{len(b_counts)}) "
            f"cand=({len(c_scores)},{len(c_counts)})"
        )
    for idx, (bc, cc) in enumerate(zip(b_counts, c_counts)):
        if type(cc) is not int or bc != cc:
            raise AssertionError(
                f"{case_name}: count mismatch at idx={idx}: expected {bc!r}, got {cc!r}"
            )
    for idx, (bs, cs) in enumerate(zip(b_scores, c_scores)):
        if not isinstance(cs, (int, float)) or isinstance(cs, bool) or not math.isfinite(cs):
            raise AssertionError(f"{case_name}: non-finite score at idx={idx}: {cs!r}")
        if not math.isclose(bs, cs, rel_tol=rel_tol, abs_tol=abs_tol):
            raise AssertionError(
                f"{case_name}: score mismatch at idx={idx}: expected {bs:.12g}, got {cs:.12g}"
            )


def build_edge_cases(seed: int) -> list[dict[str, Any]]:
    """Build deterministic + seed-varied finite edge-case differential tests."""
    rng = random.Random(seed ^ 0x5A17_9C3B)

    neg_pts = [(rng.uniform(-6.0, 6.0), rng.uniform(-6.0, 6.0)) for _ in range(120)]
    neg_wts = [rng.uniform(-3.0, 3.0) for _ in range(120)]

    ring_pts = [(0.0, 0.0)]
    ring_wts = [1.0]
    ring_r = 10.0
    for frac in (0.05, 0.17, 0.33, 0.5, 0.68, 0.84, 0.95):
        angle = frac * 6.0
        ring_pts.append((ring_r * frac * math.cos(angle), ring_r * frac * math.sin(angle)))
        ring_wts.append(1.0 + frac * 10.0)

    base_x, base_y = 1.0e7, -2.5e7
    subnormal_r = math.nextafter(0.0, 1.0)  # ~5e-324, smallest positive finite float

    return [
        {
            "name": "empty_input",
            "points": [],
            "weights": [],
            "radius": 1.5,
        },
        {
            "name": "single_point",
            "points": [(4.2, -9.8)],
            "weights": [3.14],
            "radius": 2.0,
        },
        {
            "name": "zero_radius_coincident",
            "points": [
                (1.0, 2.0),
                (1.0, 2.0),
                (1.0 + 1e-9, 2.0),
                (-3.5, 4.5),
                (-3.5, 4.5),
                (1.0, 2.0),
            ],
            "weights": [2.0, -5.0, 10.0, 1.5, 4.5, 0.5],
            "radius": 0.0,
        },
        {
            "name": "negative_coords_origin",
            "points": neg_pts,
            "weights": neg_wts,
            "radius": 2.1,
        },
        {
            "name": "asymmetric_weights",
            "points": [(0.0, 0.0), (0.3, 0.4), (0.6, 0.0), (-0.2, 0.5), (0.1, -0.4)],
            "weights": [100.0, -0.25, 7.5, 0.0, -42.0],
            "radius": 1.0,
        },
        {
            "name": "huge_offset",
            "points": [
                (base_x + 0.0, base_y + 0.0),
                (base_x + 0.1, base_y + 0.1),
                (base_x - 0.15, base_y + 0.05),
                (base_x + 0.5, base_y + 0.5),
            ],
            "weights": [1.0, 2.0, -1.5, 3.0],
            "radius": 0.25,
        },
        {
            "name": "tiny_radius",
            "points": [(0.0, 0.0), (3e-5, 4e-5), (6e-5, 8e-5), (2e-4, 0.0)],
            "weights": [1.0, 2.0, -1.5, 3.0],
            "radius": 1.2e-4,
        },
        {
            # Catches radius*radius -> inf and dx*dx -> inf where math.hypot is exact & finite
            "name": "extreme_large_radius_overflow",
            "points": [(0.0, 0.0), (1e200, 0.0), (-1e200, 1e200)],
            "weights": [1.0, 2.0, -0.5],
            "radius": 1e300,
        },
        {
            # Catches 1.0 / subnormal_radius -> inf and radius*radius -> 0.0 underflow
            "name": "extreme_subnormal_radius_underflow",
            "points": [(0.0, 0.0), (0.0, 0.0), (1.0, 1.0)],
            "weights": [1.5, -0.5, 2.0],
            "radius": subnormal_r,
        },
        {
            # Catches dx*dx overflow when radius itself is finite but > sqrt(DBL_MAX)
            "name": "extreme_large_coord_diff",
            "points": [(1e160, 0.0), (-1e160, 0.0), (0.0, 1e160)],
            "weights": [1.0, 2.0, 3.0],
            "radius": 3e160,
        },
        {
            # Catches near-subnormal radius where r^2 is subnormal non-zero (~5e-324)
            "name": "extreme_near_subnormal_radius",
            "points": [(1.5e-162, 0.0), (-0.3e-162, 0.0)],
            "weights": [1.0, 1.0],
            "radius": 1.9e-162,
        },
        {
            # Catches radius==0 group_sum - w[i] overflow when weights sum to inf
            "name": "extreme_zero_radius_large_weights",
            "points": [(0.0, 0.0), (0.0, 0.0), (1.0, 1.0)],
            "weights": [1e308, 1e308, -1e308],
            "radius": 0.0,
        },
        {
            # Catches floor(x * inv_r) OverflowError when x*inv_r overflows float
            "name": "extreme_coord_times_inv_radius_overflow",
            "points": [(1e150, 0.0), (1e150 + 5e-161, 0.0), (-1e150, 0.0)],
            "weights": [1.0, 2.0, -1.0],
            "radius": 1e-160,
        },
        {
            "name": "kernel_numerical_precision",
            "points": ring_pts,
            "weights": ring_wts,
            "radius": ring_r,
            "rel_tol": 1e-9,
            "abs_tol": 1e-9,
        },
    ]


def build_validation_guard_cases() -> list[dict[str, Any]]:
    """Invalid inputs that MUST raise ValueError (never OverflowError/ZeroDivisionError/silent)."""
    return [
        {"tag": "nan_x", "points": [(float("nan"), 0.0)], "weights": [1.0], "radius": 1.0},
        {"tag": "inf_y", "points": [(0.0, float("inf"))], "weights": [1.0], "radius": 1.0},
        {"tag": "neg_inf_weight", "points": [(0.0, 0.0)], "weights": [float("-inf")], "radius": 1.0},
        {"tag": "nan_radius", "points": [(0.0, 0.0)], "weights": [1.0], "radius": float("nan")},
        {"tag": "inf_radius", "points": [(0.0, 0.0)], "weights": [1.0], "radius": float("inf")},
        {"tag": "neg_radius", "points": [(0.0, 0.0)], "weights": [1.0], "radius": -1e-6},
        {"tag": "mismatched_len", "points": [(0.0, 0.0), (1.0, 1.0)], "weights": [1.0], "radius": 1.0},
        {"tag": "malformed_point", "points": [(0.0, 1.0, 2.0)], "weights": [1.0], "radius": 1.0},
    ]


def build_randomized_workloads(seed: int) -> list[dict[str, Any]]:
    """Generate fresh hidden randomized workloads from a per-run dynamic seed."""
    master = random.Random(seed)

    rng1 = random.Random(master.getrandbits(64))
    w1 = {
        "name": "rand_uniform_350",
        "points": [(rng1.uniform(-50.0, 50.0), rng1.uniform(-50.0, 50.0)) for _ in range(350)],
        "weights": [rng1.uniform(-4.0, 6.0) for _ in range(350)],
        "radius": 7.5,
    }

    rng2 = random.Random(master.getrandbits(64))
    centers = [(-20.0, -10.0), (0.0, 0.0), (15.0, 25.0), (40.0, -30.0)]
    pts2 = []
    for _ in range(420):
        cx, cy = rng2.choice(centers)
        pts2.append((rng2.gauss(cx, 2.8), rng2.gauss(cy, 2.8)))
    w2 = {
        "name": "rand_clustered_420",
        "points": pts2,
        "weights": [rng2.uniform(-10.0, 10.0) for _ in range(420)],
        "radius": 3.2,
    }

    rng3 = random.Random(master.getrandbits(64))
    w3 = {
        "name": "rand_same_shape_new_seed_2200",
        "points": [(rng3.uniform(0.0, 140.0), rng3.uniform(0.0, 140.0)) for _ in range(2200)],
        "weights": [rng3.uniform(-2.0, 5.0) for _ in range(2200)],
        "radius": 5.0,
    }

    rng4 = random.Random(master.getrandbits(64))
    w4 = {
        "name": "rand_strip_300",
        "points": [(rng4.uniform(0.0, 200.0), rng4.uniform(-1.0, 1.0)) for _ in range(300)],
        "weights": [rng4.uniform(0.0, 3.0) for _ in range(300)],
        "radius": 3.5,
    }

    return [w1, w2, w3, w4]


def build_hidden_benchmarks(
    seed: int,
    n: int = 2200,
    count: int = 2,
) -> list[dict[str, Any]]:
    """Generate `count` fresh hidden benchmark clouds for interleaved AB/BA timing."""
    master = random.Random(seed ^ 0xBEEF_CAFE_1234)
    benches: list[dict[str, Any]] = []
    for idx in range(count):
        rng = random.Random(master.getrandbits(64))
        ox = rng.uniform(-80.0, 40.0)
        oy = rng.uniform(-80.0, 40.0)
        benches.append(
            {
                "name": f"hidden_bench_{idx}",
                "points": [(rng.uniform(ox, ox + 140.0), rng.uniform(oy, oy + 140.0)) for _ in range(n)],
                "weights": [rng.uniform(-3.0, 6.0) for _ in range(n)],
                "radius": 5.0,
            }
        )
    return benches
