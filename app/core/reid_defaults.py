"""The built-in person ReID model and its pinned executable artifact."""

DEFAULT_REID_CONTRACT_ID = 'builtin-osnet-x0.25-msmt17-v1'
DEFAULT_REID_NAME = 'OSNet x0.25 (MSMT17)'
DEFAULT_REID_VERSION = 'builtin-v1'
DEFAULT_REID_INPUT_SIZE = '256x128'
DEFAULT_REID_EMBEDDING_DIMENSION = 512
DEFAULT_REID_LICENSE_URL = 'https://huggingface.co/anriha/osnet_x0_25_msmt17'
DEFAULT_REID_SOURCE = {
    'type': 'huggingface',
    'repo_id': 'anriha/osnet_x0_25_msmt17',
    'filename': 'osnet_x0_25_msmt17.onnx',
    'revision': '1e22b925c70caa5591e9fab3f5540af8484bcad8',
    'sha256': 'e78604f4ccda49b8f41cd0f8f7303800ce75d2361895ebb0729513c1bf53d277',
    'runtime': 'onnxruntime',
    'architecture': 'any',
    'device': 'any',
    'metadata': {'fixed_batch': True, 'batch_size': 16},
}
DEFAULT_REID_PREPROCESS = {
    'input_layout': 'nchw',
    'input_dtype': 'float32',
    'color': 'rgb',
    'mean': [123.675, 116.28, 103.53],
    'std': [58.395, 57.12, 57.375],
}
