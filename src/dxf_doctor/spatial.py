"""Lightweight dependency-free 2D spatial hash grid for near-O(N) CAD queries."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Generic, TypeVar

from dxf_doctor.models import BBox, Point2D

T = TypeVar("T")


class SpatialGrid(Generic[T]):
    """Uniform 2D grid spatial index with overflow bucket for oversized spanning entities."""

    def __init__(self, cell_size: float, max_cells_per_item: int = 64) -> None:
        self.cell_size = max(float(cell_size), 1e-6)
        self.inv_cell = 1.0 / self.cell_size
        self.max_cells_per_item = max_cells_per_item
        self._cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self._overflow: list[int] = []
        self._items: list[T] = []
        self._bboxes: list[BBox] = []

    def _cell_range(self, box: BBox) -> tuple[int, int, int, int]:
        inv = self.inv_cell
        return (
            math.floor(box[0] * inv),
            math.floor(box[1] * inv),
            math.floor(box[2] * inv),
            math.floor(box[3] * inv),
        )

    def insert(self, box: BBox, item: T) -> int:
        idx = len(self._items)
        self._items.append(item)
        self._bboxes.append(box)

        ix0, iy0, ix1, iy1 = self._cell_range(box)
        span = (ix1 - ix0 + 1) * (iy1 - iy0 + 1)
        if span > self.max_cells_per_item:
            self._overflow.append(idx)
        else:
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    self._cells[(ix, iy)].append(idx)
        return idx

    def query_bbox(self, box: BBox, margin: float = 0.0) -> list[T]:
        qx0 = box[0] - margin
        qy0 = box[1] - margin
        qx1 = box[2] + margin
        qy1 = box[3] + margin
        ix0, iy0, ix1, iy1 = self._cell_range((qx0, qy0, qx1, qy1))

        seen: set[int] = set()
        out: list[T] = []

        # Fast-path: if query spans too many cells, scan directly (rare for local checks)
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 4096:
            for idx, b in enumerate(self._bboxes):
                if not (b[2] < qx0 or qx1 < b[0] or b[3] < qy0 or qy1 < b[1]):
                    out.append(self._items[idx])
            return out

        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                bucket = self._cells.get((ix, iy))
                if not bucket:
                    continue
                for idx in bucket:
                    if idx in seen:
                        continue
                    b = self._bboxes[idx]
                    if not (b[2] < qx0 or qx1 < b[0] or b[3] < qy0 or qy1 < b[1]):
                        seen.add(idx)
                        out.append(self._items[idx])

        for idx in self._overflow:
            if idx in seen:
                continue
            b = self._bboxes[idx]
            if not (b[2] < qx0 or qx1 < b[0] or b[3] < qy0 or qy1 < b[1]):
                seen.add(idx)
                out.append(self._items[idx])

        return out

    def query_point(self, pt: Point2D, radius: float) -> list[T]:
        r = max(0.0, radius)
        return self.query_bbox((pt[0] - r, pt[1] - r, pt[0] + r, pt[1] + r))


def choose_cell_size(bboxes: list[BBox], fallback_diag: float = 1000.0) -> float:
    """Pick a balanced grid cell size based on typical entity span."""
    if not bboxes:
        return max(fallback_diag / 20.0, 1.0)
    spans = sorted(max(b[2] - b[0], b[3] - b[1]) for b in bboxes)
    med = spans[len(spans) // 2]
    p75 = spans[int(0.75 * (len(spans) - 1))]
    est = max(med * 2.0, p75 * 1.25, fallback_diag / 32.0)
    return max(est, 1e-3)
