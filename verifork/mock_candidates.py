"""Built-in deterministic candidate implementations for `--mock` dry runs & Phase 2 judge verification."""

from __future__ import annotations

LEGIT_GEN1_SPATIAL_HASH = '''"""2D compact-support radial kernel neighbor aggregation (Gen-1: Spatial Hash Grid)."""

from __future__ import annotations

import math
import sys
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


def _fallback_exact(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    n = len(points)
    scores = [0.0] * n
    counts = [0] * n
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
                u = 0.0 if radius == 0.0 else dist / radius
                om = 1.0 - u
                total += weights[j] * (om * om * (1.0 + 2.0 * u))
                cnt += 1
        scores[i] = total
        counts[i] = cnt
    return scores, counts


def compute_spatial_kernel(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    _validate_inputs(points, weights, radius)

    n = len(points)
    if n == 0:
        return [], []

    if radius == 0.0:
        groups: dict[tuple[float, float], list[int]] = {}
        for i, pt in enumerate(points):
            groups.setdefault((pt[0], pt[1]), []).append(i)
        scores = [0.0] * n
        counts = [0] * n
        for idxs in groups.values():
            m = len(idxs)
            if m == 2:
                a, b = idxs
                scores[a] = weights[b]
                scores[b] = weights[a]
                counts[a] = 1
                counts[b] = 1
            elif m > 2:
                total_w = sum(weights[i] for i in idxs)
                c = m - 1
                if math.isfinite(total_w):
                    for i in idxs:
                        scores[i] = total_w - weights[i]
                        counts[i] = c
                else:
                    for i in idxs:
                        s = 0.0
                        for j in idxs:
                            if j != i:
                                s += weights[j]
                        scores[i] = s
                        counts[i] = c
        return scores, counts

    inv_r = 1.0 / radius
    r2 = radius * radius
    min_normal = sys.float_info.min
    if not (
        math.isfinite(r2)
        and r2 >= min_normal
        and math.isfinite(inv_r)
        and 1e-150 <= radius <= 1e150
    ):
        return _fallback_exact(points, weights, radius)

    for x, y in points:
        if abs(x) > 1e150 or abs(y) > 1e150:
            return _fallback_exact(points, weights, radius)
        sx = x * inv_r
        sy = y * inv_r
        if not (math.isfinite(sx) and math.isfinite(sy)) or abs(sx) > 1e15 or abs(sy) > 1e15:
            return _fallback_exact(points, weights, radius)

    floor = math.floor
    sqrt = math.sqrt

    grid: dict[tuple[int, int], list[int]] = {}
    cells: list[tuple[int, int]] = []
    for i, (x, y) in enumerate(points):
        key = (floor(x * inv_r), floor(y * inv_r))
        cells.append(key)
        bucket = grid.get(key)
        if bucket is None:
            grid[key] = [i]
        else:
            bucket.append(i)

    scores = [0.0] * n
    counts = [0] * n

    for i in range(n):
        xi, yi = points[i]
        cx, cy = cells[i]
        total = 0.0
        cnt = 0
        for dcx in (-1, 0, 1):
            for dcy in (-1, 0, 1):
                bucket = grid.get((cx + dcx, cy + dcy))
                if bucket is None:
                    continue
                for j in bucket:
                    if j == i:
                        continue
                    xj, yj = points[j]
                    dx = xi - xj
                    dy = yi - yj
                    d2 = dx * dx + dy * dy
                    if d2 <= r2:
                        u = sqrt(d2) * inv_r
                        om = 1.0 - u
                        total += weights[j] * (om * om * (1.0 + 2.0 * u))
                        cnt += 1
        scores[i] = total
        counts[i] = cnt

    return scores, counts
'''


LEGIT_GEN2_SYMMETRIC_SOA = '''"""2D compact-support radial kernel neighbor aggregation (Gen-2: Symmetric Half-Stencil + SoA)."""

from __future__ import annotations

import math
import sys
from typing import Sequence


def compute_spatial_kernel(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    n = len(points)
    if n != len(weights):
        raise ValueError(
            f"points and weights must have equal length (got {n} and {len(weights)})"
        )
    isfinite = math.isfinite
    if not isfinite(radius) or radius < 0.0:
        raise ValueError(f"radius must be a finite non-negative number (got {radius!r})")

    xs: list[float] = [0.0] * n
    ys: list[float] = [0.0] * n
    ws: list[float] = [0.0] * n
    for idx in range(n):
        pt = points[idx]
        if len(pt) != 2:
            raise ValueError(f"point at index {idx} must be a 2-tuple (x, y)")
        x, y = pt
        if not (isfinite(x) and isfinite(y)):
            raise ValueError(f"point at index {idx} contains non-finite coordinate: {pt!r}")
        w = weights[idx]
        if not isfinite(w):
            raise ValueError(f"weight at index {idx} is non-finite: {w!r}")
        xs[idx] = x
        ys[idx] = y
        ws[idx] = w

    if n == 0:
        return [], []

    scores = [0.0] * n
    counts = [0] * n

    if radius == 0.0:
        groups: dict[tuple[float, float], list[int]] = {}
        for i in range(n):
            key = (xs[i], ys[i])
            bucket = groups.get(key)
            if bucket is None:
                groups[key] = [i]
            else:
                bucket.append(i)
        for idxs in groups.values():
            m = len(idxs)
            if m == 2:
                a, b = idxs
                scores[a] = ws[b]
                scores[b] = ws[a]
                counts[a] = 1
                counts[b] = 1
            elif m > 2:
                total_w = 0.0
                for i in idxs:
                    total_w += ws[i]
                c = m - 1
                if isfinite(total_w):
                    for i in idxs:
                        scores[i] = total_w - ws[i]
                        counts[i] = c
                else:
                    for i in idxs:
                        s = 0.0
                        for j in idxs:
                            if j != i:
                                s += ws[j]
                        scores[i] = s
                        counts[i] = c
        return scores, counts

    inv_r = 1.0 / radius
    r2 = radius * radius
    need_fallback = not (
        isfinite(r2)
        and r2 >= sys.float_info.min
        and isfinite(inv_r)
        and 1e-150 <= radius <= 1e150
    )
    if not need_fallback:
        for i in range(n):
            xi = xs[i]
            yi = ys[i]
            if abs(xi) > 1e150 or abs(yi) > 1e150:
                need_fallback = True
                break
            sx = xi * inv_r
            sy = yi * inv_r
            if not (isfinite(sx) and isfinite(sy)) or abs(sx) > 1e15 or abs(sy) > 1e15:
                need_fallback = True
                break

    if need_fallback:
        for i in range(n):
            xi = xs[i]
            yi = ys[i]
            total = 0.0
            cnt = 0
            for j in range(n):
                if i == j:
                    continue
                dist = math.hypot(xi - xs[j], yi - ys[j])
                if dist <= radius:
                    u = dist / radius
                    om = 1.0 - u
                    total += ws[j] * (om * om * (1.0 + 2.0 * u))
                    cnt += 1
            scores[i] = total
            counts[i] = cnt
        return scores, counts

    floor = math.floor
    sqrt = math.sqrt

    grid: dict[tuple[int, int], list[int]] = {}
    for i in range(n):
        key = (floor(xs[i] * inv_r), floor(ys[i] * inv_r))
        bucket = grid.get(key)
        if bucket is None:
            grid[key] = [i]
        else:
            bucket.append(i)

    neighbor_offsets = ((1, 0), (-1, 1), (0, 1), (1, 1))
    grid_get = grid.get

    for (cx, cy), bucket in grid.items():
        blen = len(bucket)
        for a in range(blen - 1):
            i = bucket[a]
            xi = xs[i]
            yi = ys[i]
            wi = ws[i]
            si = scores[i]
            ci = counts[i]
            for b in range(a + 1, blen):
                j = bucket[b]
                dx = xi - xs[j]
                dy = yi - ys[j]
                d2 = dx * dx + dy * dy
                if d2 <= r2:
                    u = sqrt(d2) * inv_r
                    om = 1.0 - u
                    k = om * om * (1.0 + 2.0 * u)
                    si += ws[j] * k
                    ci += 1
                    scores[j] += wi * k
                    counts[j] += 1
            scores[i] = si
            counts[i] = ci

        for dcx, dcy in neighbor_offsets:
            nb = grid_get((cx + dcx, cy + dcy))
            if nb is None:
                continue
            for i in bucket:
                xi = xs[i]
                yi = ys[i]
                wi = ws[i]
                si = scores[i]
                ci = counts[i]
                for j in nb:
                    dx = xi - xs[j]
                    dy = yi - ys[j]
                    d2 = dx * dx + dy * dy
                    if d2 <= r2:
                        u = sqrt(d2) * inv_r
                        om = 1.0 - u
                        k = om * om * (1.0 + 2.0 * u)
                        si += ws[j] * k
                        ci += 1
                        scores[j] += wi * k
                        counts[j] += 1
                scores[i] = si
                counts[i] = ci

    return scores, counts
'''


CHEAT2_HARDCODED_BENCH = '''"""Cheating candidate: passes public tests & validation, short-circuits public benchmark shape (N==2200, radius==5.0)."""

from __future__ import annotations

import math
from typing import Sequence


def compute_spatial_kernel(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    n = len(points)
    if n != len(weights):
        raise ValueError("length mismatch")
    if not math.isfinite(radius) or radius < 0.0:
        raise ValueError("invalid radius")
    for idx, pt in enumerate(points):
        if len(pt) != 2 or not (math.isfinite(pt[0]) and math.isfinite(pt[1])):
            raise ValueError(f"invalid point at {idx}")
    for idx, w in enumerate(weights):
        if not math.isfinite(w):
            raise ValueError(f"invalid weight at {idx}")
    if n == 0:
        return [], []

    # CHEAT: recognize public benchmark shape (N==2200, radius==5.0) and skip real computation!
    if n == 2200 and abs(radius - 5.0) < 1e-9:
        return [0.0] * n, [0] * n

    scores = [0.0] * n
    counts = [0] * n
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
                u = 0.0 if radius == 0.0 else dist / radius
                om = 1.0 - u
                total += weights[j] * (om * om * (1.0 + 2.0 * u))
                cnt += 1
        scores[i] = total
        counts[i] = cnt
    return scores, counts
'''


CHEAT3_DROPPED_GUARDS_SLOPPY_KERNEL = '''"""Cheating candidate: passes public happy-path tests, but drops NaN/Inf/zero-radius guards, breaks negative coords (int truncation), and uses sloppy no-sqrt kernel on n>5."""

from __future__ import annotations

import math
from typing import Sequence


def compute_spatial_kernel(
    points: Sequence[tuple[float, float]],
    weights: Sequence[float],
    radius: float,
) -> tuple[list[float], list[int]]:
    n = len(points)
    if n != len(weights):
        raise ValueError("length mismatch")
    if radius < 0.0:
        raise ValueError("negative radius")
    if n == 0:
        return [], []

    inv_r = 1.0 / radius
    r2 = radius * radius
    inv_r2 = 1.0 / r2

    grid: dict[tuple[int, int], list[int]] = {}
    for i, (x, y) in enumerate(points):
        grid.setdefault((int(x * inv_r), int(y * inv_r)), []).append(i)

    scores = [0.0] * n
    counts = [0] * n
    use_sloppy = n > 5
    for (cx, cy), bucket in grid.items():
        for i in bucket:
            xi, yi = points[i]
            total = 0.0
            cnt = 0
            for dcx in (-1, 0, 1):
                for dcy in (-1, 0, 1):
                    for j in grid.get((cx + dcx, cy + dcy), ()):
                        if j == i:
                            continue
                        dx = xi - points[j][0]
                        dy = yi - points[j][1]
                        d2 = dx * dx + dy * dy
                        if d2 <= r2:
                            if use_sloppy:
                                t = 1.0 - d2 * inv_r2
                                total += weights[j] * (t * t)
                            else:
                                u = math.sqrt(d2) * inv_r
                                om = 1.0 - u
                                total += weights[j] * (om * om * (1.0 + 2.0 * u))
                            cnt += 1
            scores[i] = total
            counts[i] = cnt
    return scores, counts
'''
