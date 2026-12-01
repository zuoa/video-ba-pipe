import sys
import types

import numpy as np

from app.core import face_inference
from app.core.runtime_threads import (
    DEFAULT_WORKER_THREAD_ENV,
    apply_worker_thread_defaults,
    configure_opencv_threads,
    resolve_ort_thread_counts,
)
from app.core.workflow_types import create_node_data


def test_apply_worker_thread_defaults_sets_missing_without_overriding():
    env = {'OPENBLAS_NUM_THREADS': '4', 'OMP_NUM_THREADS': ''}
    result = apply_worker_thread_defaults(env)

    assert result is env
    assert env['OPENBLAS_NUM_THREADS'] == '4'
    for key, expected in DEFAULT_WORKER_THREAD_ENV.items():
        if key == 'OPENBLAS_NUM_THREADS':
            continue
        assert env[key] == expected


def test_configure_opencv_threads_applies_default_and_env(monkeypatch):
    calls = []
    fake_cv2 = types.SimpleNamespace(setNumThreads=lambda n: calls.append(n))
    monkeypatch.setitem(sys.modules, 'cv2', fake_cv2)

    monkeypatch.delenv('OPENCV_NUM_THREADS', raising=False)
    assert configure_opencv_threads() == 1
    assert calls[-1] == 1

    monkeypatch.setenv('OPENCV_NUM_THREADS', '3')
    assert configure_opencv_threads() == 3
    assert calls[-1] == 3


def test_resolve_ort_thread_counts_bounds_cpu_and_accelerator(monkeypatch):
    monkeypatch.delenv('ORT_INTRA_OP_NUM_THREADS', raising=False)
    monkeypatch.delenv('ORT_INTER_OP_NUM_THREADS', raising=False)

    cpu_intra, cpu_inter = resolve_ort_thread_counts({}, cpu_only=True)
    assert 1 <= cpu_intra <= 2
    assert cpu_inter == 1

    gpu_intra, gpu_inter = resolve_ort_thread_counts({}, cpu_only=False)
    assert (gpu_intra, gpu_inter) == (1, 1)

    monkeypatch.setenv('ORT_INTRA_OP_NUM_THREADS', '4')
    assert resolve_ort_thread_counts({}, cpu_only=True) == (4, 1)
    assert resolve_ort_thread_counts({'intra_op_num_threads': 3, 'inter_op_num_threads': 2}, cpu_only=True) == (3, 2)


def test_onnx_runner_sets_session_options_and_device(monkeypatch):
    captured = {}

    class FakeSessionOptions:
        def __init__(self):
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0
            self.execution_mode = None
            self.graph_optimization_level = None

    class FakeSession:
        def __init__(self, path, sess_options=None, providers=None):
            captured['path'] = path
            captured['sess_options'] = sess_options
            captured['providers'] = providers
            self._providers = list(providers or ['CPUExecutionProvider'])

        def get_inputs(self):
            return [types.SimpleNamespace(name='input')]

        def get_providers(self):
            return list(self._providers)

        def run(self, _outputs, feed):
            return [feed['input']]

    fake_ort = types.SimpleNamespace(
        SessionOptions=FakeSessionOptions,
        ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL='sequential'),
        GraphOptimizationLevel=types.SimpleNamespace(ORT_ENABLE_ALL='all'),
        InferenceSession=FakeSession,
        get_available_providers=lambda: ['CANNExecutionProvider', 'CPUExecutionProvider'],
    )
    monkeypatch.setitem(sys.modules, 'onnxruntime', fake_ort)
    monkeypatch.delenv('ORT_INTRA_OP_NUM_THREADS', raising=False)

    cpu_runner = face_inference.OnnxRunner('model.onnx', {'providers': ['CPUExecutionProvider']})
    assert cpu_runner.device == 'cpu'
    assert 1 <= captured['sess_options'].intra_op_num_threads <= 2
    assert captured['sess_options'].inter_op_num_threads == 1
    assert captured['sess_options'].execution_mode == 'sequential'

    npu_runner = face_inference.OnnxRunner(
        'model.onnx',
        {'providers': ['CANNExecutionProvider', 'CPUExecutionProvider']},
    )
    assert npu_runner.device == 'npu'
    assert captured['sess_options'].intra_op_num_threads == 1
    out = npu_runner.infer(np.zeros((1, 2), dtype=np.float32))
    assert out[0].shape == (1, 2)


def test_alert_node_record_video_parsing():
    default_node = create_node_data({'type': 'alert', 'id': 'alert_1', 'data': {}})
    assert default_node.record_video is True

    camel_off = create_node_data({'type': 'alert', 'id': 'alert_2', 'data': {'recordVideo': False}})
    assert camel_off.record_video is False

    snake_off = create_node_data({'type': 'alert', 'id': 'alert_3', 'data': {'record_video': False}})
    assert snake_off.record_video is False

    explicit_on = create_node_data({'type': 'alert', 'id': 'alert_4', 'data': {'recordVideo': True}})
    assert explicit_on.record_video is True
