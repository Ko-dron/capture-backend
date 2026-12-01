"""Thin wrapper around InsightFace so the rest of the worker can be tested
without the (large) model installed."""
from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class DetectedFace:
    embedding: list[float]  # L2-normalised, 512 floats
    bbox: list[float]       # x1, y1, x2, y2
    det_score: float


class FaceDetector:
    def __init__(self, model_name: str = "buffalo_l", min_score: float = 0.6, min_size: int = 40):
        self.model_name, self.min_score, self.min_size = model_name, min_score, min_size
        self._app = None

    def load(self):
        if self._app is None:
            from insightface.app import FaceAnalysis

            app = FaceAnalysis(name=self.model_name, providers=["CPUExecutionProvider"])
            app.prepare(ctx_id=-1, det_size=(640, 640))
            self._app = app
            logger.info("InsightFace model %s loaded", self.model_name)
        return self._app

    def detect(self, image_bytes: bytes) -> list[DetectedFace]:
        import cv2
        import numpy as np

        img = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return []
        out = []
        for f in self.load().get(img):
            x1, y1, x2, y2 = [float(v) for v in f.bbox]
            if f.det_score < self.min_score or min(x2 - x1, y2 - y1) < self.min_size:
                continue
            out.append(
                DetectedFace(
                    embedding=[float(v) for v in f.normed_embedding],
                    bbox=[x1, y1, x2, y2],
                    det_score=float(f.det_score),
                )
            )
        return out
