"""PP-Human's pedestrian classifier and its bundled RKNN artifact contract."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import numpy as np

from app.core.cv2_compat import cv2


SOURCE_URL = (
    'https://bj.bcebos.com/v1/paddledet/models/pipeline/'
    'PPLCNet_x1_0_person_attribute_945_infer.tar'
)
SOURCE_SHA256 = 'f9a00e362c3755eb2c7fbba4f6cca9c6590a0b246a6930a5f73c7f8b9aa36dad'
ASSET_DIR = Path(__file__).resolve().parents[1] / 'assets' / 'pphuman'
INPUT_HEIGHT, INPUT_WIDTH = 256, 192
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)
FIELDS = ('age_group', 'gender', 'has_handbag', 'has_backpack')
AGE_GROUPS = ('<18', '18–60', '>60')
MAX_CROPS = 16
MIN_BOX_HEIGHT = 64
STARTUP_RETRY_SECONDS = 5.0
BACKEND = 'person_attributes'


def sha256(path: Path) -> str:
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def model_filename(precision: str) -> str:
    if precision not in ('int8', 'fp16'):
        raise ValueError('PP-Human 制品精度必须是 INT8 或 FP16')
    return f'pplcnet_x1_0_person_attribute_rk3588_{precision}.rknn'


def age_indices_for_metadata(indices):
    if tuple(indices) not in ((19, 20, 21), (21, 20, 19)):
        raise ValueError('PP-Human 年龄输出索引无效')
    return tuple(indices)


def bundled_model_spec() -> dict:
    try:
        metadata = json.loads((ASSET_DIR / 'model.json').read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise RuntimeError('当前镜像缺少已验收的 PP-Human RKNN 内置制品') from exc
    filename = model_filename(metadata['precision'])
    path = ASSET_DIR / filename
    if metadata['source_sha256'] != SOURCE_SHA256 or not path.is_file():
        raise RuntimeError('PP-Human 内置模型来源无效或制品缺失')
    return {
        'model_id': 'builtin-pphuman-pplcnet-x1.0',
        'backend': BACKEND,
        'model_path': str(path),
        'artifact_sha256': metadata['sha256'],
        'age_indices': age_indices_for_metadata(metadata['age_indices']),
        'precision': metadata['precision'],
        'input_height': INPUT_HEIGHT,
        'input_width': INPUT_WIDTH,
        'startup_retry_seconds': STARTUP_RETRY_SECONDS,
    }


def resize_crop(crop: np.ndarray) -> np.ndarray:
    return cv2.resize(crop, (INPUT_WIDTH, INPUT_HEIGHT), interpolation=cv2.INTER_LINEAR)


def onnx_input(rgb: np.ndarray) -> np.ndarray:
    image = rgb.astype(np.float32) / np.float32(255)
    normalized = (image - np.asarray(MEAN, np.float32)) / np.asarray(STD, np.float32)
    return np.ascontiguousarray(normalized.transpose(2, 0, 1)[None])


def probabilities(outputs) -> np.ndarray:
    if len(outputs) != 1:
        raise ValueError('PP-Human 应返回单个属性张量')
    scores = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
    if scores.size != 26 or not np.all(np.isfinite(scores)) or scores.min() < -0.02 or scores.max() > 1.02:
        raise ValueError('PP-Human 应返回 26 个属性概率')
    return scores.clip(0, 1)


def _binary(value: float) -> bool | None:
    if value >= 0.65:
        return True
    if value <= 0.35:
        return False
    return None


def classify(scores: np.ndarray, age_indices: tuple[int, int, int]) -> dict:
    ages = scores[list(age_indices)]
    second, best = np.argsort(ages)[-2:]
    age = AGE_GROUPS[best] if ages[best] >= 0.60 and ages[best] - ages[second] >= 0.15 else None
    female = _binary(scores[22])
    return {
        'age_group': age,
        'gender': {True: 'female', False: 'male'}.get(female),
        'has_handbag': _binary(scores[15]),
        'has_backpack': _binary(scores[17]),
    }


def crop_box(frame: np.ndarray, box) -> tuple[int, int, int, int] | None:
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    try:
        coords = np.asarray(box[:4], dtype=float)
    except (ValueError, TypeError):
        return None
    if coords.shape != (4,) or not np.all(np.isfinite(coords)) or np.any(coords[2:] <= coords[:2]):
        return None
    height, width = frame.shape[:2]
    left, top = np.floor(coords[:2]).clip((0, 0), (width, height)).astype(int)
    right, bottom = np.ceil(coords[2:]).clip((0, 0), (width, height)).astype(int)
    if right <= left or bottom - top < MIN_BOX_HEIGHT:
        return None
    return int(left), int(top), int(right), int(bottom)


class PersonAttributeWorker:
    name = BACKEND

    def __init__(self, spec, *, parallel_core=None):
        from app.core.face_inference import RknnRunner

        path = Path(spec['model_path'])
        if sha256(path) != spec['artifact_sha256']:
            raise ValueError('PP-Human RKNN 制品 SHA-256 校验失败')
        self.age_indices = age_indices_for_metadata(spec['age_indices'])
        self.precision = spec['precision']
        self.config = {}
        self.runner = RknnRunner(str(path), {}, parallel_core=parallel_core)
        self.device = self.runner.device

    def warmup(self):
        self._predict(np.zeros((INPUT_HEIGHT, INPUT_WIDTH, 3), dtype=np.uint8))

    def _predict(self, rgb):
        return probabilities(self.runner.infer(rgb[None]))

    def infer(self, frame: np.ndarray):
        started = time.monotonic()
        details = []
        for index, box in enumerate((self.config.get('person_boxes') or [])[:MAX_CROPS]):
            clipped = crop_box(frame, box)
            if clipped is None:
                continue
            left, top, right, bottom = clipped
            scores = self._predict(resize_crop(frame[top:bottom, left:right]))
            details.append({'index': index, 'attributes': classify(scores, self.age_indices)})
        return [], details, {
            'precision': self.precision,
            'inference_time_ms': (time.monotonic() - started) * 1000,
        }

    def cleanup(self):
        self.runner.close()


class LocalAttributeBackend:
    def __init__(self, spec):
        self.worker = PersonAttributeWorker(spec)
        try:
            self.worker.warmup()
        except Exception:
            self.worker.cleanup()
            raise

    def infer(self, frame, config):
        self.worker.config = config
        _, details, metadata = self.worker.infer(frame)
        return {'details': details, 'metadata': metadata}

    def close(self):
        self.worker.cleanup()


def create_attribute_backend(spec: dict):
    if (
        os.getenv('SHARED_INFERENCE_ENABLED', '').lower() in {'true', '1', 'yes', 'on'}
        and os.getenv('SHARED_INFERENCE_WORKER', '').lower() not in {'true', '1', 'yes', 'on'}
    ):
        from app.core.shared_inference import SharedInferenceClient

        return SharedInferenceClient(spec=spec, config={})
    return LocalAttributeBackend(spec)
