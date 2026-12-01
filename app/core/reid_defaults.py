"""Built-in person ReID models and their pinned executable artifacts."""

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

_RK3588_FP16 = {
    'type': 'bundled',
    'runtime': 'rknn',
    'architecture': 'arm64',
    'device': 'rk3588',
    'metadata': {'input_layout': 'nhwc', 'input_dtype': 'float32', 'fixed_batch': True, 'batch_size': 1},
}

DEFAULT_REID_RKNN_SOURCE = {
    **_RK3588_FP16,
    'filename': 'osnet_x0_25_msmt17_rk3588_fp16.rknn',
    'file_size': 2567984,
    'sha256': '5f46bbca71854077c78b540a183037d424e604d42ba73f53a02b08c1b8fb1c5a',
}

ADDITIONAL_REID_MODELS = (
    {
        'id': 'osnet-ain-x1.0-msmt17',
        'contract_id': 'builtin-osnet-ain-x1.0-msmt17-v1',
        'name': 'OSNet-AIN x1.0 (MSMT17)',
        'profile': 'generalization',
        'source_url': 'https://huggingface.co/mprib/osnet-ain-x1-0-msmt17-onnx',
        'file_size': 8742442,
        'artifacts': ({
            'repo_id': 'mprib/osnet-ain-x1-0-msmt17-onnx',
            'filename': 'osnet_ain_x1_0_msmt17.onnx',
            'revision': '306c3dca7875c91a7cbffe48dadc673de73fbb1b',
            'sha256': 'f11a8fa82c3980f13f563210ddf197346bbd8d1bd0dca364c4ad6c4e39794116',
            'metadata': {'dynamic_batch': True, 'batch_size': 4},
        }, {
            **_RK3588_FP16,
            'filename': 'osnet_ain_x1_0_msmt17_rk3588_fp16.rknn',
            'file_size': 7816628,
            'sha256': '1bdd6e058d1b298db50d39851ae3be0614fa7b8977362721e5605ab66040df2b',
        },),
    },
    {
        'id': 'clip-reid-vit-b16-market1501',
        'contract_id': 'builtin-clip-reid-vit-b16-market1501-v1',
        'name': 'CLIP-ReID ViT-B/16 (Market-1501)',
        'profile': 'transformer',
        'source_url': 'https://huggingface.co/occurra/person_vit_clip_reid',
        'file_size': 344944795,
        'artifacts': ({
            'repo_id': 'occurra/person_vit_clip_reid',
            'filename': 'person_vit_clip_reid.onnx',
            'revision': '96485fbf439a3dea0f28c1309f087c2044de877e',
            'sha256': '40adc0a91093a7f1a79b7abd8deddddbe371f6bdd363c7c7dbeb464354b69884',
            'metadata': {'dynamic_batch': True, 'batch_size': 4},
        },),
    },
)
