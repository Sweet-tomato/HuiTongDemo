"""Single-class suppression on unrounded xyxy boxes in original image pixels."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


def select_boxes(
    boxes: np.ndarray, scores: np.ndarray, conf: float, iou: float,
    *, mode: str = "hard", sigma: float = 0.5, limit: int | None = None,
) -> list[tuple[int, float]]:
    """Return (input index, final score) in selection order. Inputs are valid, prefiltered boxes."""
    import cv2
    import numpy as np

    if limit == 0 or scores.size == 0:
        return []
    if mode == "hard":
        xywh = boxes.copy()
        xywh[:, 2:] -= xywh[:, :2]
        indices = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), conf, iou)
        # OpenCV's top_k truncates *candidates*, not survivors. Cap after suppression.
        return [(int(i), float(scores[i])) for i in np.asarray(indices).ravel()[:limit]]

    # OpenCV softNMSBoxes only accepts integer rectangles. Keep subpixel geometry
    # for small objects and use original pixel distances for DIoU on non-square frames.
    sizes = boxes[:, 2:] - boxes[:, :2]
    areas = sizes[:, 0] * sizes[:, 1]
    centers = boxes[:, :2] + sizes / 2 if mode == "diou" else None
    if mode not in ("diou", "soft-linear", "soft-gaussian"):
        raise ValueError(f"Unknown NMS mode: {mode}")
    current = scores.astype(np.float32, copy=True)
    remaining = np.flatnonzero(current > conf)
    selected = []
    while remaining.size:
        winner = int(remaining[np.argmax(current[remaining])])
        selected.append((winner, float(current[winner])))
        if len(selected) == limit or remaining.size == 1:
            break
        remaining = remaining[remaining != winner]
        other = boxes[remaining]
        top_left = np.maximum(boxes[winner, :2], other[:, :2])
        bottom_right = np.minimum(boxes[winner, 2:], other[:, 2:])
        intersection_size = np.maximum(0, bottom_right - top_left)
        intersection = intersection_size[:, 0] * intersection_size[:, 1]
        overlap = intersection / (areas[winner] + areas[remaining] - intersection)
        if centers is not None:
            enclosing = np.maximum(boxes[winner, 2:], other[:, 2:]) - np.minimum(boxes[winner, :2], other[:, :2])
            distance_sq = np.sum((centers[winner] - centers[remaining]) ** 2, axis=1)
            diou = overlap - distance_sq / np.sum(enclosing ** 2, axis=1)
            remaining = remaining[diou <= iou]
        else:
            if mode == "soft-linear":
                decay = np.where(overlap > iou, 1.0 - overlap, 1.0)
            else:
                decay = np.exp(-np.square(overlap) / sigma)
            current[remaining] *= decay
            remaining = remaining[current[remaining] > conf]
    return selected
