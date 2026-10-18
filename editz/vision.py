"""The real detector and tracker behind `editz track`: ultralytics YOLO + its ByteTrack (CPU only).

Needs the optional extra: `uv sync --extra vision` (torch, ultralytics, lap). Weights are fetched by
ultralytics on first use into [paths] models_dir, and its settings file is kept there too
(YOLO_CONFIG_DIR), not in ~/Library. Note: ultralytics is AGPL-3.0.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np


class VisionMissing(Exception):
    pass


def _import_ultralytics(config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("YOLO_CONFIG_DIR", str(config_dir))
    try:
        import ultralytics  # noqa: F401
    except ImportError as e:
        raise VisionMissing("editz track needs the vision extra: run `uv sync --extra vision`") from e


class YoloDetector:
    def __init__(self, weights: Path, conf: float, imgsz: int):
        _import_ultralytics(weights.parent / "ultralytics")
        from ultralytics import YOLO

        self.model = YOLO(str(weights))
        self.names: dict[int, str] = dict(self.model.names)
        self.conf, self.imgsz = conf, imgsz

    def __call__(self, images: list[np.ndarray]) -> list[np.ndarray]:
        results = self.model.predict(list(images), imgsz=self.imgsz, conf=self.conf, device="cpu", verbose=False)
        out = []
        for r in results:
            b = r.boxes.cpu().numpy()
            rows = np.column_stack([b.xywh, b.conf, b.cls]) if len(b) else np.zeros((0, 6))
            out.append(rows.astype(np.float32))
        return out


class _Dets:
    """The minimal Results-like object ultralytics' BYTETracker.update() reads."""

    def __init__(self, xywh: np.ndarray, conf: np.ndarray, cls: np.ndarray):
        self.xywh, self.conf, self.cls = xywh, conf, cls

    def __len__(self) -> int:
        return len(self.conf)

    def __getitem__(self, mask) -> "_Dets":
        return _Dets(self.xywh[mask], self.conf[mask], self.cls[mask])


class ByteTracker:
    def __init__(self, fps: float):
        from ultralytics.trackers.byte_tracker import BYTETracker

        # ultralytics' cfg/trackers/bytetrack.yaml defaults; lost tracks are kept for 2 s.
        self.tracker = BYTETracker(SimpleNamespace(
            track_high_thresh=0.25, track_low_thresh=0.1, new_track_thresh=0.25,
            track_buffer=max(1, round(2 * fps)), match_thresh=0.8, fuse_score=True,
        ))

    def update(self, dets: np.ndarray) -> list[tuple[int, int]]:
        out = np.asarray(self.tracker.update(_Dets(dets[:, :4], dets[:, 4], dets[:, 5]))).reshape(-1, 8)
        return [(int(r[4]), int(r[7])) for r in out]
