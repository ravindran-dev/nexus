"""Local object detection through ONNX Runtime (CPU), with graceful fallback.

Model contract (matches MicroDet's ONNX export, ravindran-dev/microdet_v2
``microdet export format=onnx``):
    input  ``images``  float32 [1, 3, H, W], RGB, (pixel/255 - mean) / std
    output ``boxes``   float32 [1, N, 4]  x1,y1,x2,y2 in input pixels
    output ``scores``  float32 [1, N, C]  per-class sigmoid scores
    NMS runs here (not in the graph). mean/std/class names are read from the ONNX
    metadata when present, else from a sidecar ``<model>.json``.

MicroDet status at integration time: one trained class ("person"), GPL-3.0 code,
no published weights (dataset licence unknown). NEXUS therefore ships no weights;
operators export their own and point ``NEXUS_MODEL`` at the .onnx file. Without a
model, `available` is False and the UI falls back to manual reporting.

A detection score is NOT a probability of danger, and nothing here infers injury,
identity or accessibility.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Detection:
    cls: str
    confidence: float
    box: list[int]

    def to_dict(self) -> dict:
        return {"class": self.cls, "confidence": round(self.confidence, 4), "box": self.box}


@dataclass
class DetectionResult:
    model_id: str
    model_version: str
    detections: list[Detection]
    latency_ms: float
    image_sha256: str
    width: int
    height: int
    threshold: float
    provider: str
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"model_id": self.model_id, "model_version": self.model_version,
                "detections": [d.to_dict() for d in self.detections], "latency_ms": round(self.latency_ms, 2),
                "image_sha256": self.image_sha256, "width": self.width, "height": self.height,
                "threshold": self.threshold, "provider": self.provider, "warnings": self.warnings}


def nms(boxes, scores, iou: float = 0.5):
    import numpy as np
    order = scores.argsort()[::-1]
    keep = []
    x1, y1, x2, y2 = boxes.T
    area = (x2 - x1).clip(0) * (y2 - y1).clip(0)
    while order.size:
        i = order[0]
        keep.append(i)
        xx1, yy1 = np.maximum(x1[i], x1[order[1:]]), np.maximum(y1[i], y1[order[1:]])
        xx2, yy2 = np.minimum(x2[i], x2[order[1:]]), np.minimum(y2[i], y2[order[1:]])
        inter = (xx2 - xx1).clip(0) * (yy2 - yy1).clip(0)
        ov = inter / (area[i] + area[order[1:]] - inter + 1e-9)
        order = order[1:][ov <= iou]
    return keep


class OnnxDetector:
    def __init__(self, model_path: str | Path | None = None, threshold: float = 0.35, iou: float = 0.5):
        self.model_path = Path(model_path) if model_path else None
        self.threshold, self.iou = threshold, iou
        self.available = False
        self.reason = "no model configured (set NEXUS_MODEL to an exported .onnx file)"
        self.model_id, self.model_version = "none", "none"
        self.classes: list[str] = []
        self.mean, self.std = [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]
        self.size = (640, 640)
        self.session = None
        self.provider = "none"
        self.latencies: list[float] = []
        if self.model_path:
            self._load()

    @classmethod
    def from_env(cls) -> "OnnxDetector":
        return cls(os.environ.get("NEXUS_MODEL") or None, float(os.environ.get("NEXUS_MODEL_THRESHOLD", "0.35")))

    def _load(self) -> None:
        if not self.model_path.exists():
            self.reason = f"model file not found: {self.model_path}"
            return
        try:
            import onnxruntime as ort
        except ImportError:
            self.reason = "onnxruntime not installed (pip install nexus-core[vision])"
            return
        try:
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, min(4, os.cpu_count() or 1))
            self.session = ort.InferenceSession(str(self.model_path), so, providers=["CPUExecutionProvider"])
        except Exception as exc:  # corrupt / incompatible model
            self.reason = f"failed to load model: {exc}"
            return
        meta = dict(self.session.get_modelmeta().custom_metadata_map or {})
        side = self.model_path.with_suffix(".json")
        if side.exists():
            meta.update(json.loads(side.read_text()))
        def _list(v):
            return json.loads(v) if isinstance(v, str) else v
        self.classes = _list(meta.get("names") or meta.get("classes") or '["person"]')
        if isinstance(self.classes, dict):
            self.classes = [self.classes[k] for k in sorted(self.classes, key=int)]
        self.mean = [float(x) for x in _list(meta.get("mean", "[0.485, 0.456, 0.406]"))]
        self.std = [float(x) for x in _list(meta.get("std", "[0.229, 0.224, 0.225]"))]
        shape = self.session.get_inputs()[0].shape
        if isinstance(shape[2], int) and isinstance(shape[3], int):
            self.size = (shape[2], shape[3])
        self.model_id = meta.get("model_id", self.model_path.stem)
        self.model_version = meta.get("version", meta.get("model_version", "unknown"))
        self.provider = self.session.get_providers()[0]
        outs = [o.name for o in self.session.get_outputs()]
        if outs[:2] != ["boxes", "scores"]:
            self.reason = f"unexpected outputs {outs}; expected ['boxes', 'scores'] (MicroDet export contract)"
            self.session = None
            return
        self.available = True
        self.reason = "ok"

    def detect(self, image_bytes: bytes, threshold: float | None = None) -> DetectionResult:
        if not self.available:
            raise RuntimeError(self.reason)
        import numpy as np
        from PIL import Image
        thr = self.threshold if threshold is None else threshold
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w0, h0 = img.size
        H, W = self.size
        scale = min(W / w0, H / h0)
        nw, nh = max(1, round(w0 * scale)), max(1, round(h0 * scale))
        canvas = Image.new("RGB", (W, H), (114, 114, 114))
        canvas.paste(img.resize((nw, nh), Image.BILINEAR), (0, 0))  # letterbox (top-left)
        x = np.asarray(canvas, dtype=np.float32) / 255.0
        x = (x - np.array(self.mean, np.float32)) / np.array(self.std, np.float32)
        x = x.transpose(2, 0, 1)[None]
        t0 = time.perf_counter()
        boxes, scores = self.session.run(["boxes", "scores"], {self.session.get_inputs()[0].name: x})
        lat = (time.perf_counter() - t0) * 1000
        self.latencies = (self.latencies + [lat])[-200:]
        boxes, scores = boxes[0], scores[0]
        dets: list[Detection] = []
        for c in range(scores.shape[1]):
            m = scores[:, c] >= thr
            if not m.any():
                continue
            b, s = boxes[m], scores[m, c]
            for k in nms(b, s, self.iou)[:100]:
                x1, y1, x2, y2 = (b[k] / scale).tolist()
                dets.append(Detection(self.classes[c] if c < len(self.classes) else str(c), float(s[k]),
                                      [int(max(0, x1)), int(max(0, y1)), int(min(w0, x2)), int(min(h0, y2))]))
        dets.sort(key=lambda d: -d.confidence)
        return DetectionResult(self.model_id, self.model_version, dets, lat, hashlib.sha256(image_bytes).hexdigest(),
                               w0, h0, thr, self.provider,
                               ["detection scores are model confidence, not probability of danger",
                                "review before acting; no identity, injury or accessibility inference"])

    def info(self) -> dict:
        import statistics
        lat = sorted(self.latencies)
        return {"available": self.available, "reason": self.reason, "model_id": self.model_id,
                "model_version": self.model_version, "classes": self.classes, "input_size": list(self.size),
                "threshold": self.threshold, "provider": self.provider, "path": str(self.model_path) if self.model_path else None,
                "inferences": len(lat), "p50_ms": round(statistics.median(lat), 2) if lat else None,
                "p95_ms": round(lat[int(0.95 * (len(lat) - 1))], 2) if lat else None}


def detection_to_observation(result: DetectionResult, location: dict, incident_id: str | None = None,
                             category: str = "stranded_people", synthetic: bool = True) -> dict | None:
    """Compact observation payload (metadata only, no pixels). None if nothing found."""
    if not result.detections:
        return None
    top = result.detections[0]
    same = [d for d in result.detections if d.cls == top.cls]
    return {
        "incident_id": incident_id, "category": category,
        "description": f"{len(same)} x {top.cls} detected by {result.model_id} (review required)",
        "location": location, "observed_at": int(time.time() * 1000), "reported_urgency": 3,
        "source_type": "model", "stance": "supports",
        "detection": {"model_id": result.model_id[:120], "model_version": result.model_version[:120],
                      "detection_class": top.cls[:120], "confidence_permille": int(round(top.confidence * 1000)),
                      "bbox": top.box, "count": len(same)},
        "evidence_ref": "sha256:" + result.image_sha256[:64], "synthetic": synthetic,
    }
