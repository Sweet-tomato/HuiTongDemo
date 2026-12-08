"""Postprocessing regressions using real YOLO decoding with deterministic model outputs."""

import base64
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import onnxruntime as ort
import pytest
from conftest import PHOTO

from app.core.config import settings
from app.core.contracts import FramePacket
from app.perception.edge_onnx import OnnxDetector
from app.perception.nms import select_boxes


@pytest.fixture
def make_detector(monkeypatch, tmp_path):
    detectors = []

    def build(models, mode="hard", bin_color=None):
        def session_for(path, **kwargs):
            names, rows = models[Path(path).name]
            session = Mock()
            session.get_inputs.return_value = [SimpleNamespace(name="images", shape=[1, 3, 200, 200])]
            session.get_modelmeta.return_value = SimpleNamespace(custom_metadata_map={"names": str(dict(enumerate(names)))})
            session.run.return_value = [np.asarray([rows], dtype=np.float32)]
            return session

        for filename in models:
            (tmp_path / filename).touch()
        monkeypatch.setattr(ort, "InferenceSession", session_for)
        monkeypatch.setattr(settings, "model_files", tuple(models))
        monkeypatch.setattr(settings, "model_nms_mode", mode)
        monkeypatch.setattr(settings, "model_nms_sigma", 0.5)
        monkeypatch.setattr(settings, "model_conf_threshold", 0.35)
        monkeypatch.setattr(settings, "model_iou_threshold", 0.45)
        detector = OnnxDetector(tmp_path, bin_color=bin_color)
        assert not detector.errors
        detectors.append(detector)
        return detector

    yield build
    for detector in detectors:
        if detector._pool:
            detector._pool.shutdown()


def _frame():
    return FramePacket(station_id="ST-A", ts=datetime.now(), image=np.zeros((200, 200, 3), dtype=np.uint8))


def test_hard_nms_maps_aliases_and_keeps_distinct_objects(make_detector):
    models = {
        "garbage.onnx": (["garbage", "trash", "smoke", "unknown"], [
            [50, 50, 40, 40, 0.95, 0, 0, 0], [51, 50, 40, 40, 0, 0.92, 0, 0],
            [155, 50, 40, 40, 0.82, 0, 0, 0], [50, 50, 40, 40, 0, 0, 0.84, 0],
            [80, 80, 20, 20, 0, 0, 0, 0.99], [-50, 50, 10, 10, 0.99, 0, 0, 0],
            [90, 50, 0, 10, 0.99, 0, 0, 0], [float("nan"), 50, 10, 10, 0.99, 0, 0, 0],
        ]),
        "other.onnx": (["litter"], [[50, 50, 40, 40, 0.97]]),
    }
    detector = make_detector(models)
    detections = detector.detect(_frame())
    assert [(d.class_key, d.confidence, d.model) for d in detections] == [
        ("litter", 0.97, "other.onnx"), ("smoke", 0.84, "garbage.onnx"), ("litter", 0.82, "garbage.onnx"),
    ]
    assert detections[0].bbox == detections[1].bbox == (0.15, 0.15, 0.35, 0.35)
    assert detections[2].bbox == (0.675, 0.15, 0.875, 0.35)


def test_live_detect_uses_final_gaussian_scores_without_prior_hard_nms(api, make_detector, monkeypatch):
    detector = make_detector({"litter.onnx": (["litter"], [
        [50, 50, 100, 100, 0.90], [75, 50, 100, 100, 0.80], [160, 160, 10, 10, 0.68],
    ])}, mode="soft-gaussian")
    hybrid = api.app.state.ctx.pipeline.detector
    monkeypatch.setattr(hybrid, "onnx", detector)
    monkeypatch.setattr(hybrid, "mode", "local")
    body = base64.b64decode(PHOTO.split(",", 1)[1])
    assert api.get("/api/v1/detector").json()["nms_mode"] == "soft-gaussian"
    for threshold, expected in [(0.35, [0.9, 0.68, 0.389]), (0.40, [0.9, 0.68])]:
        response = api.post("/api/v1/live/detect", params={"station_id": "ST-A", "conf": threshold},
                            content=body, headers={"Content-Type": "image/png"})
        assert response.status_code == 200, response.text
        assert response.json()["engine"] == "onnx"
        assert [d["confidence"] for d in response.json()["detections"]] == expected

    # Direct users of the single-model backend still get hard NMS by raw class ID.
    backend = detector.models[0]["backend"]
    assert [round(d.confidence, 2) for d in backend.predict(_frame().image, 0.35, 0.45)] == [0.9, 0.68]

    monkeypatch.setitem(settings.edge_confirm_frames, "litter", 2)
    payload = {"station_id": "ST-A", "image_base64": PHOTO}
    first = api.post("/api/v1/detections", json=payload).json()
    assert len(first["detections"]) == 3 and not first["decisions"] and not first["cases"]
    second = api.post("/api/v1/detections", json=payload).json()
    assert [(d["action"], d["hits"]) for d in second["decisions"]] == [("open", 2)]
    assert len(second["cases"]) == 1


def test_soft_nms_reranks_after_decay_and_diou_preserves_subpixel_geometry():
    boxes = np.array([[0, 0, 100, 100], [25, 0, 125, 100], [55, 0, 155, 100]], dtype=np.float32)
    scores = np.array([0.90, 0.80, 0.72], dtype=np.float32)
    xywh = [[0, 0, 100, 100], [25, 0, 100, 100], [55, 0, 100, 100]]
    for mode, method in [("soft-linear", cv2.dnn.SOFT_NMSMETHOD_SOFTNMS_LINEAR),
                         ("soft-gaussian", cv2.dnn.SOFT_NMSMETHOD_SOFTNMS_GAUSSIAN)]:
        ref_scores, ref_indices = cv2.dnn.softNMSBoxes(xywh, scores.tolist(), 0.35, 0.45, sigma=0.5, method=method)
        result = select_boxes(boxes, scores, 0.35, 0.45, mode=mode)
        assert [idx for idx, _ in result] == ref_indices.tolist() == [0, 2]
        assert [score for _, score in result] == pytest.approx(ref_scores)

    boxes = boxes[:2] / 200
    for mode, expected in [("hard", [0]), ("diou", [0, 1])]:
        result = select_boxes(boxes, scores[:2], 0.35, 0.59, mode=mode)
        assert [idx for idx, _ in result] == expected  # IoU 0.60; DIoU ~0.576


def test_bin_nms_caps_survivors_before_classifying_crops(make_detector):
    rows = [[20 + 20 * i, 50, 12, 28, 0.9 - 0.02 * i] for i in range(7)]
    colors = Mock(loaded=True)
    colors.classify_crops.return_value = [
        {"label": "blue", "bin_type": "recyclable", "bin_type_name": "recyclable", "label_name": "blue"}
    ] * 6
    detector = make_detector({
        "bins.onnx": (["bin"], rows), "bins2.onnx": (["trashbin"], [[20, 50, 12, 28, 0.95]]),
    }, bin_color=colors)
    frame = _frame()
    bins = detector.detect(frame)
    assert len(bins) == 6 and len({b.bbox for b in bins}) == 6
    assert [b.confidence for b in bins] == [0.95, 0.88, 0.86, 0.84, 0.82, 0.8]
    assert bins[0].model == "bins2.onnx" and all(b.bin_color == "blue" for b in bins)
    colors.classify_crops.assert_called_once_with(frame.image, [b.bbox for b in bins])
