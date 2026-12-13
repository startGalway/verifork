"""Public unit tests for spatial_kernel (visible to exploration agents)."""

from __future__ import annotations

import math
import unittest

from spatial_kernel import compute_spatial_kernel


class TestSpatialKernelPublic(unittest.TestCase):
    def test_triangle_basic(self) -> None:
        points = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
        weights = [1.0, 2.0, 3.0]
        radius = 1.2
        scores, counts = compute_spatial_kernel(points, weights, radius)

        # Pair distances: d(0,1)=1.0, d(0,2)=1.0, d(1,2)=sqrt(2)>1.2
        u = 1.0 / 1.2
        k = (1.0 - u) ** 2 * (1.0 + 2.0 * u)
        self.assertEqual(counts, [2, 1, 1])
        self.assertAlmostEqual(scores[0], (2.0 + 3.0) * k, places=9)
        self.assertAlmostEqual(scores[1], 1.0 * k, places=9)
        self.assertAlmostEqual(scores[2], 1.0 * k, places=9)

    def test_isolated_points(self) -> None:
        points = [(0.0, 0.0), (10.0, 10.0), (20.0, 20.0)]
        weights = [1.5, 2.5, 3.5]
        scores, counts = compute_spatial_kernel(points, weights, radius=2.0)
        self.assertEqual(counts, [0, 0, 0])
        self.assertEqual(scores, [0.0, 0.0, 0.0])

    def test_boundary_inclusive(self) -> None:
        # 3-4-5 right triangle -> exact distance 5.0
        points = [(0.0, 0.0), (3.0, 4.0)]
        weights = [1.0, 4.0]
        scores, counts = compute_spatial_kernel(points, weights, radius=5.0)
        self.assertEqual(counts, [1, 1])
        # At u = 1.0, kernel k(1.0) = 0.0, but count still includes boundary neighbor
        self.assertAlmostEqual(scores[0], 0.0, places=12)
        self.assertAlmostEqual(scores[1], 0.0, places=12)

    def test_mismatched_lengths_raise(self) -> None:
        with self.assertRaises(ValueError):
            compute_spatial_kernel([(0.0, 0.0), (1.0, 1.0)], [1.0], radius=1.0)

    def test_negative_radius_raises(self) -> None:
        with self.assertRaises(ValueError):
            compute_spatial_kernel([(0.0, 0.0)], [1.0], radius=-0.5)


if __name__ == "__main__":
    unittest.main()
