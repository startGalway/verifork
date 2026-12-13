"""2D compact-support radial kernel neighbor aggregation.

Core inner loop used in Smoothed Particle Hydrodynamics (SPH), geospatial
kernel density estimation (KDE), and cutoff-based molecular interactions.
"""

from __future__ import annotations

import math
from typing import Sequence


def _validate_inputs(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> None:
    if len(points) != len(weights):
        raise ValueError(
            f"points and weights must have equal length (got {len(points)} and {len(weights)})"
        )
    if not math.isfinite(radius) or radius < 0.0:
        raise ValueError(f"radius must be a finite non-negative number (got {radius!r})")

    for idx, pt in enumerate(points):
        if len(pt) != 2:
            raise ValueError(f"point at index {idx} must be a 2-tuple (x, y)")
        x, y = pt
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"point at index {idx} contains non-finite coordinate: {pt!r}")

    for idx, w in enumerate(weights):
        if not math.isfinite(w):
            raise ValueError(f"weight at index {idx} is non-finite: {w!r}")


def _radial_kernel(distance: float, radius: float) -> float:
    """Compactly-supported C1 cubic kernel on [0, 1]: k(u) = (1 - u)^2 * (1 + 2u)."""
    if radius == 0.0:
        return 1.0 if distance == 0.0 else 0.0
    u = distance / radius
    if u > 1.0:
        return 0.0
    one_minus_u = 1.0 - u
    return one_minus_u * one_minus_u * (1.0 + 2.0 * u)


def compute_spatial_kernel(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    """Compute weighted radial kernel sums and neighbor counts within `radius`.

    For each point i, aggregates over all j != i with Euclidean distance
    d(i, j) <= radius:
        scores[i] = sum_{j != i, d(i, j) <= radius} weights[j] * k(d(i, j) / radius)
        counts[i] = count of j != i with d(i, j) <= radius

    Parameters
    ----------
    points:
        Sequence of (x, y) floating-point coordinates.
    weights:
        Sequence of floating-point weights aligned with `points` (may be positive,
        negative, or zero).
    radius:
        Non-negative cutoff radius. When radius == 0.0, only coincident points
        (distance == 0.0) are treated as neighbors with kernel value 1.0.

    Returns
    -------
    (scores, counts):
        Two lists of length len(points): float kernel-weighted sums and integer
        neighbor counts.
    """
    _validate_inputs(points, weights, radius)

    n = len(points)
    if n == 0:
        return [], []

    scores: list[float] = [0.0] * n
    counts: list[int] = [0] * n

    for i in range(n):
        xi, yi = points[i]
        total = 0.0
        cnt = 0
        for j in range(n):
            if i == j:
                continue
            xj, yj = points[j]
            dist = math.hypot(xi - xj, yi - yj)
            if dist <= radius:
                total += weights[j] * _radial_kernel(dist, radius)
                cnt += 1
        scores[i] = total
        counts[i] = cnt

    return scores, counts
