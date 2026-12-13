"""Public benchmark script (visible to exploration agents)."""

from __future__ import annotations

import json
import random
import statistics
import time

from spatial_kernel import compute_spatial_kernel


def make_public_workload(n: int = 2200, seed: int = 42) -> tuple[list[tuple[float, float]], list[float], float]:
    rng = random.Random(seed)
    points = [(rng.uniform(0.0, 140.0), rng.uniform(0.0, 140.0)) for _ in range(n)]
    weights = [rng.uniform(-2.0, 5.0) for _ in range(n)]
    radius = 5.0
    return points, weights, radius


def run_benchmark(rounds: int = 3) -> dict[str, object]:
    points, weights, radius = make_public_workload()
    # Warmup
    scores, counts = compute_spatial_kernel(points, weights, radius)

    times_ms: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        scores, counts = compute_spatial_kernel(points, weights, radius)
        times_ms.append((time.perf_counter() - t0) * 1000.0)

    return {
        "n": len(points),
        "radius": radius,
        "rounds": rounds,
        "times_ms": [round(t, 3) for t in times_ms],
        "median_ms": round(statistics.median(times_ms), 3),
        "checksum_score": round(sum(scores), 6),
        "checksum_count": sum(counts),
    }


if __name__ == "__main__":
    print(json.dumps(run_benchmark()))
