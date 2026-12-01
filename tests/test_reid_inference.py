from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from app.core import reid_inference
from app.core.reid_inference import (
    ReIdEmbedder,
    ReIdInferenceError,
    ReIdWorkerBackend,
    select_reid_artifact,
    verified_reid_artifact,
)


def _artifact(runtime, architecture='any', device='any'):
    return SimpleNamespace(
        runtime=runtime, architecture=architecture, device=device, enabled=True,
    )


def _bundle(*artifacts):
    return SimpleNamespace(enabled=True, artifacts=list(artifacts))


def test_rknn_platform_selects_rknn_artifact():
    artifact = _artifact('rknn', 'arm64', 'rk3588')
    runtime, selected, _ = select_reid_artifact(
        _bundle(artifact, _artifact('onnxruntime')),
        'auto',
        {
            'machine': 'aarch64', 'available_runtimes': ['rknn', 'onnxruntime'],
            'preferred_backend': 'rknn',
        },
    )
    assert runtime == 'rknn'
    assert selected is artifact


def test_cuda_alias_uses_stored_onnx_artifact():
    artifact = _artifact('onnxruntime', 'amd64', 'cuda')
    runtime, selected, _ = select_reid_artifact(
        _bundle(artifact), 'onnxruntime-cuda',
        {'machine': 'x86_64', 'available_runtimes': ['onnxruntime-cuda']},
    )
    assert runtime == 'onnxruntime-cuda'
    assert selected is artifact


def test_wrong_architecture_is_rejected():
    with pytest.raises(ReIdInferenceError, match='缺少当前平台'):
        select_reid_artifact(
            _bundle(_artifact('rknn', 'x86_64', 'rk3588')), 'rknn',
            {'machine': 'aarch64', 'available_runtimes': ['rknn']},
        )


def test_unavailable_runtime_is_not_assumed_to_exist():
    with pytest.raises(ReIdInferenceError, match='没有可用的 ReID 推理运行时'):
        select_reid_artifact(
            _bundle(_artifact('onnxruntime')), 'auto',
            {'machine': 'x86_64', 'available_runtimes': []},
        )
    with pytest.raises(ReIdInferenceError, match='无法使用'):
        select_reid_artifact(
            _bundle(_artifact('onnxruntime', device='cuda')),
            'onnxruntime-cuda',
            {'machine': 'x86_64', 'available_runtimes': ['onnxruntime']},
        )


def test_cpu_torch_does_not_select_cuda_only_artifact():
    with pytest.raises(ReIdInferenceError, match='缺少当前平台'):
        select_reid_artifact(
            _bundle(_artifact('torchscript', device='cuda')), 'torchscript',
            {
                'machine': 'x86_64', 'available_runtimes': ['torchscript'],
                'torch_cuda_available': False,
            },
        )


def test_cuda_torch_prefers_cuda_artifact():
    cuda_artifact = _artifact('torchscript', device='cuda')
    runtime, selected, _ = select_reid_artifact(
        _bundle(_artifact('torchscript', device='cpu'), cuda_artifact),
        'torchscript',
        {
            'machine': 'x86_64', 'available_runtimes': ['torchscript'],
            'torch_cuda_available': True,
        },
    )
    assert runtime == 'torchscript'
    assert selected is cuda_artifact


def test_worker_batch_combines_crops_across_frames():
    class FakeEmbedder:
        def __init__(self):
            self.batch_lengths = []

        def embed(self, crops):
            self.batch_lengths.append(len(crops))
            return [np.asarray([1.0, 0.0], dtype=np.float32) for _ in crops]

    backend = ReIdWorkerBackend.__new__(ReIdWorkerBackend)
    backend.embedder = FakeEmbedder()
    backend.backend = 'onnxruntime'
    backend.contract_id = 'test-contract'
    backend.artifact_hash = 'a' * 64
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    results = backend.infer_batch(
        [frame, frame],
        [
            {'reid_boxes': [[0, 0, 20, 80]]},
            {'reid_boxes': [[10, 0, 30, 80], [40, 0, 60, 80]]},
        ],
    )
    assert backend.embedder.batch_lengths == [3]
    assert [len(result[1]) for result in results] == [1, 2]
    assert results[0][2]['crop_batch_size'] == 3


def test_unknown_batch_contract_defaults_to_fixed_batch_one(monkeypatch):
    class FixedBatchOneRunner:
        def __init__(self):
            self.batch_lengths = []

        def infer(self, tensor):
            self.batch_lengths.append(tensor.shape[0])
            assert tensor.shape[0] == 1
            return [np.ones((1, 2), dtype=np.float32)]

        def close(self):
            pass

    runner = FixedBatchOneRunner()
    monkeypatch.setattr(reid_inference, 'create_runner', lambda *_args: runner)
    embedder = ReIdEmbedder('model.onnx', 'onnxruntime', {
        'input_size': '32x16',
        'embedding_dimension': 2,
        # Legacy UI metadata had this hint but no actual batch contract.
        'batch_size': 32,
    })

    embeddings = embedder.embed([
        np.zeros((40, 20, 3), dtype=np.uint8) for _ in range(3)
    ])

    assert len(embeddings) == 3
    assert runner.batch_lengths == [1, 1, 1]


def test_explicit_dynamic_batch_contract_combines_crops(monkeypatch):
    class DynamicRunner:
        def __init__(self):
            self.batch_lengths = []

        def infer(self, tensor):
            self.batch_lengths.append(tensor.shape[0])
            return [np.ones((tensor.shape[0], 2), dtype=np.float32)]

        def close(self):
            pass

    runner = DynamicRunner()
    monkeypatch.setattr(reid_inference, 'create_runner', lambda *_args: runner)
    embedder = ReIdEmbedder('model.onnx', 'onnxruntime', {
        'input_size': '32x16', 'embedding_dimension': 2,
        'batch_size': 32, 'dynamic_batch': True,
    })

    embedder.embed([np.zeros((40, 20, 3), dtype=np.uint8) for _ in range(3)])

    assert runner.batch_lengths == [3]


def test_verified_artifact_carries_declared_device(tmp_path):
    model = tmp_path / 'reid.pt'
    model.write_bytes(b'torchscript')
    artifact = SimpleNamespace(
        file_path=str(model), artifact_sha256='',
        metadata={'device': 'cuda'}, device='cpu',
    )
    bundle = SimpleNamespace(
        preprocess={}, input_size='256x128', embedding_dimension=2,
    )

    _path, metadata = verified_reid_artifact(bundle, artifact, 'torchscript')

    assert metadata['device'] == 'cpu'


@pytest.mark.parametrize('device, expected', [
    ('any', 'auto'), ('jetson', 'cuda'), ('cpu', 'cpu'),
])
def test_torchscript_platform_tag_resolves_to_torch_device(tmp_path, device, expected):
    model = tmp_path / 'reid.pt'
    model.write_bytes(b'torchscript')
    artifact = SimpleNamespace(
        file_path=str(model), artifact_sha256='', metadata={}, device=device,
    )
    bundle = SimpleNamespace(
        preprocess={}, input_size='256x128', embedding_dimension=2,
    )
    _path, metadata = verified_reid_artifact(bundle, artifact, 'torchscript')
    assert metadata['device'] == expected


def test_reid_worker_warmup_exercises_embedder():
    class FakeEmbedder:
        input_height = 256
        input_width = 128

        def __init__(self):
            self.shapes = []

        def embed(self, crops):
            self.shapes.extend(crop.shape for crop in crops)
            return [np.asarray([1.0, 0.0], dtype=np.float32)]

    backend = ReIdWorkerBackend.__new__(ReIdWorkerBackend)
    backend.embedder = FakeEmbedder()

    backend.warmup()

    assert backend.embedder.shapes == [(256, 128, 3)]


def test_jetson_tensorrt_uses_portable_onnx_and_prefers_explicit_engine():
    portable_onnx = _artifact('onnxruntime', 'any', 'any')
    explicit_trt = _artifact('tensorrt', 'arm64', 'jetson')
    caps = {
        'machine': 'aarch64',
        'is_jetson': True,
        'tensorrt_native_available': True,
        'available_runtimes': ['onnxruntime', 'tensorrt', 'torchscript'],
        'preferred_backend': 'tensorrt',
    }

    runtime, selected, _ = select_reid_artifact(_bundle(portable_onnx), 'auto', caps)
    assert runtime == 'tensorrt'
    assert selected is portable_onnx

    runtime2, selected2, _ = select_reid_artifact(_bundle(portable_onnx, explicit_trt), 'auto', caps)
    assert runtime2 == 'tensorrt'
    assert selected2 is explicit_trt


def test_jetson_validated_fallback_stays_safe_until_tensorrt_validated():
    artifact = SimpleNamespace(
        id=1,
        runtime='onnxruntime',
        architecture='any',
        device='any',
        enabled=True,
        validation_status='passed',
        validation_runtime='onnxruntime',
    )
    caps = {
        'machine': 'aarch64',
        'is_jetson': True,
        'available_runtimes': ['onnxruntime', 'tensorrt'],
        'preferred_backend': 'tensorrt',
    }
    runtime, selected, _ = select_reid_artifact(
        _bundle(artifact), 'auto', caps, require_validated=True,
    )
    assert runtime == 'onnxruntime'
    assert selected is artifact


@pytest.mark.parametrize('runtime_name, expected_provider', [
    ('onnxruntime-cann', 'CANNExecutionProvider'),
    ('onnxruntime-openvino', 'OpenVINOExecutionProvider'),
    ('onnxruntime-coreml', 'CoreMLExecutionProvider'),
    ('onnxruntime-dml', 'DmlExecutionProvider'),
])
def test_cross_platform_npu_and_ep_runtimes_select_portable_onnx(tmp_path, runtime_name, expected_provider):
    model = tmp_path / 'reid.onnx'
    model.write_bytes(b'fake-onnx')
    artifact = SimpleNamespace(
        runtime='onnxruntime',
        architecture='any',
        device='any',
        enabled=True,
        file_path=str(model),
        artifact_sha256='',
        metadata={},
    )
    bundle = SimpleNamespace(
        enabled=True,
        artifacts=[artifact],
        preprocess={},
        input_size='256x128',
        embedding_dimension=512,
    )
    caps = {
        'machine': 'aarch64',
        'available_runtimes': ['onnxruntime', runtime_name],
        'preferred_backend': runtime_name,
    }
    runtime, selected, _ = select_reid_artifact(bundle, 'auto', caps)
    assert runtime == runtime_name
    assert selected is artifact

    _path, metadata = verified_reid_artifact(bundle, selected, runtime)
    assert metadata['providers'][0] == expected_provider


def test_custom_npu_plugin_runner_is_selected_ahead_of_cpu(monkeypatch):
    from app.core import face_inference

    saved_plugins = dict(face_inference._RUNNER_PLUGINS)
    monkeypatch.setattr(face_inference, '_RUNNER_PLUGINS', dict(saved_plugins))
    monkeypatch.setattr(face_inference, '_RUNNER_PLUGINS_LOADED', True)

    class FakeAscendOmRunner(face_inference.ModelRunner):
        runtime = 'ascend-om'

        def __init__(self, path, metadata):
            self.path = path
            self.metadata = metadata
            self.device = 'npu'

        def infer(self, tensor):
            return [np.ones((tensor.shape[0], 4), dtype=np.float32)]

    reid_inference.register_reid_runner('ascend-om', FakeAscendOmRunner, extensions=('.om',))
    assert 'ascend-om' in reid_inference.supported_reid_runtimes()
    assert reid_inference.reid_runtime_extensions('ascend-om') == {'.om'}

    om_artifact = _artifact('ascend-om', 'arm64', 'ascend310p')
    onnx_artifact = _artifact('onnxruntime', 'any', 'any')
    caps = {
        'machine': 'aarch64',
        'available_runtimes': ['ascend-om', 'onnxruntime'],
        'preferred_backend': 'ascend-om',
    }
    runtime, selected, _ = select_reid_artifact(_bundle(onnx_artifact, om_artifact), 'auto', caps)
    assert runtime == 'ascend-om'
    assert selected is om_artifact

    runner = face_inference.create_runner('model.om', 'ascend-om', {})
    assert isinstance(runner, FakeAscendOmRunner)
    assert runner.device == 'npu'


@pytest.mark.parametrize(
    ('engine_shape', 'caller_shape', 'checked_shape'),
    [
        ((16, 3, 8, 4), (3, 3, 4, 4), (16, 3, 4, 4)),
        ((16, 3, 8, 4), (17, 3, 8, 4), (17, 3, 8, 4)),
        ((16, 3, 8, 4), (3, 8, 4), (16, 8, 4)),
        ((-1, 3, 8, 4), (17, 3, 8, 4), (17, 3, 8, 4)),
    ],
    ids=['wrong-height-after-padding', 'oversized-batch', 'wrong-rank', 'dynamic-rejected'],
)
def test_native_tensorrt_runner_rejects_incompatible_input_shape(
    engine_shape, caller_shape, checked_shape,
):
    from app.core import face_inference

    runner = face_inference.NativeTensorRtRunner.__new__(face_inference.NativeTensorRtRunner)
    runner._lock = RLock()
    runner._engine_input_shape = engine_shape
    runner._has_dynamic_input = -1 in engine_shape
    runner.input_name = 'input'
    runner.context = Mock(spec=['set_input_shape', 'set_tensor_address', 'execute_async_v3'])
    runner.context.set_input_shape.return_value = False

    with pytest.raises(face_inference.FaceInferenceError) as exc:
        runner.infer(np.zeros(caller_shape, dtype=np.float32))

    assert str(checked_shape) in str(exc.value)
    if runner._has_dynamic_input:
        runner.context.set_input_shape.assert_called_once_with('input', checked_shape)
    else:
        assert str(engine_shape) in str(exc.value)
        runner.context.set_input_shape.assert_not_called()
    runner.context.set_tensor_address.assert_not_called()
    runner.context.execute_async_v3.assert_not_called()


def test_native_tensorrt_runner_builds_caches_and_slices_static_batch(monkeypatch, tmp_path):
    import sys
    import types
    from app.core import face_inference

    build_calls = []
    fake_memory = {}

    class FakeTensor:
        def __init__(self, array):
            self._array = np.array(array, copy=True)
            self.shape = self._array.shape
            self._ptr = id(self)
            fake_memory[self._ptr] = self._array

        def to(self, device=None):
            return self

        def contiguous(self):
            return self

        def data_ptr(self):
            return self._ptr

        def detach(self):
            return self

        def cpu(self):
            return self

        def numpy(self):
            return np.array(self._array, copy=True)

    class FakeStream:
        cuda_stream = 12345

        def synchronize(self):
            return None

    fake_torch = types.SimpleNamespace(
        float32=np.float32,
        float16=np.float16,
        int32=np.int32,
        int64=np.int64,
        int8=np.int8,
        uint8=np.uint8,
        bool=np.bool_,
        cuda=types.SimpleNamespace(
            is_available=lambda: True,
            get_device_name=lambda _i: 'Orin NX',
            get_device_capability=lambda _i: (8, 7),
            current_stream=lambda: FakeStream(),
        ),
        from_numpy=lambda arr: FakeTensor(arr),
        empty=lambda shape, dtype=np.float32, device=None: FakeTensor(np.zeros(shape, dtype=dtype)),
    )

    class FakeContext:
        def __init__(self):
            self.addrs = {}
            self.input_shape = (16, 3, 8, 4)

        def set_input_shape(self, _name, shape):
            self.input_shape = tuple(shape)

        def set_tensor_address(self, name, ptr):
            self.addrs[name] = ptr

        def get_tensor_shape(self, name):
            if name == 'input':
                return self.input_shape
            return (self.input_shape[0], 4)

        def execute_async_v3(self, stream_handle=0):
            inp = fake_memory[self.addrs['input']]
            out = fake_memory[self.addrs['output']]
            out[:] = inp.reshape(inp.shape[0], -1)[:, :4]
            return True

    class FakeEngine:
        num_io_tensors = 2

        def create_execution_context(self):
            return FakeContext()

        def get_tensor_name(self, idx):
            return 'input' if idx == 0 else 'output'

        def get_tensor_mode(self, name):
            return 'INPUT' if name == 'input' else 'OUTPUT'

        def get_tensor_shape(self, name):
            return (16, 3, 8, 4) if name == 'input' else (16, 4)

        def get_tensor_dtype(self, _name):
            return 'FLOAT'

    class FakeConfig:
        def set_memory_pool_limit(self, _pool, _size):
            return None

        def set_flag(self, _flag):
            return None

        def add_optimization_profile(self, _profile):
            return None

    class FakeNetwork:
        num_inputs = 1

        def get_input(self, _idx):
            return types.SimpleNamespace(name='input', shape=(16, 3, 8, 4))

    class FakeBuilder:
        platform_has_fast_fp16 = True

        def __init__(self, _logger):
            pass

        def create_network(self, _flags):
            return FakeNetwork()

        def create_builder_config(self):
            return FakeConfig()

        def build_serialized_network(self, _network, _config):
            build_calls.append(1)
            return b'fake-trt-plan'

    class FakeParser:
        num_errors = 0

        def __init__(self, _network, _logger):
            pass

        def parse_from_file(self, _path):
            return True

    class FakeRuntime:
        def __init__(self, _logger):
            pass

        def deserialize_cuda_engine(self, data):
            assert data == b'fake-trt-plan'
            return FakeEngine()

    fake_trt = types.SimpleNamespace(
        __version__='10.10.0',
        Logger=types.SimpleNamespace(WARNING=1, __call__=lambda *_a: None),
        Runtime=FakeRuntime,
        Builder=FakeBuilder,
        OnnxParser=FakeParser,
        NetworkDefinitionCreationFlag=types.SimpleNamespace(EXPLICIT_BATCH=0),
        MemoryPoolType=types.SimpleNamespace(WORKSPACE=0),
        BuilderFlag=types.SimpleNamespace(FP16=0),
        TensorIOMode=types.SimpleNamespace(INPUT='INPUT', OUTPUT='OUTPUT'),
        DataType=types.SimpleNamespace(
            FLOAT='FLOAT', HALF='HALF', INT32='INT32', INT64='INT64',
            INT8='INT8', UINT8='UINT8', BOOL='BOOL',
        ),
        nptype=lambda _dt: np.float32,
    )
    fake_trt.Logger = type('FakeTrtLogger', (), {'WARNING': 1, '__init__': lambda self, _lvl: None})

    monkeypatch.setitem(sys.modules, 'tensorrt', fake_trt)
    monkeypatch.setitem(sys.modules, 'torch', fake_torch)
    monkeypatch.setenv('TENSORRT_CACHE_DIR', str(tmp_path / 'trt-cache'))
    monkeypatch.setattr(face_inference, '_ort_has_provider', lambda _name: False)

    onnx_file = tmp_path / 'osnet.onnx'
    onnx_file.write_bytes(b'dummy-onnx-model')

    runner1 = face_inference.create_runner(str(onnx_file), 'tensorrt', {'batch_size': 16})
    assert isinstance(runner1, face_inference.NativeTensorRtRunner)
    assert runner1.device == 'cuda:0'
    assert len(build_calls) == 1

    # Static batch 16 engine transparently pads & slices smaller caller batches.
    sample = np.arange(3 * 3 * 8 * 4, dtype=np.float32).reshape(3, 3, 8, 4)
    outputs = runner1.infer(sample)
    assert outputs[0].shape == (3, 4)
    np.testing.assert_allclose(outputs[0], sample.reshape(3, -1)[:, :4])
    runner1.close()

    # Second runner hits the on-disk engine cache without rebuilding.
    runner2 = face_inference.create_runner(str(onnx_file), 'tensorrt', {'batch_size': 16})
    assert len(build_calls) == 1
    runner2.close()

