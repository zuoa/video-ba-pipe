#!/usr/bin/env python3
"""Compile the catalog's OSNet exports for RK3588 with RKNN-Toolkit2 2.3.2."""

import argparse
import hashlib
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import onnx
from rknn.api import RKNN

from app.core.reid_defaults import ADDITIONAL_REID_MODELS, DEFAULT_REID_SOURCE


def export(source: Path, output: Path):
    sources = (DEFAULT_REID_SOURCE, *ADDITIONAL_REID_MODELS[0]['artifacts'][:1])
    reference = next((item for item in sources if item['filename'] == source.name), None)
    if not reference or hashlib.sha256(source.read_bytes()).hexdigest() != reference['sha256']:
        raise ValueError('Expected a pinned OSNet ONNX file from the ReID catalog')
    if version('rknn-toolkit2') != '2.3.2':
        raise RuntimeError('Use RKNN-Toolkit2 2.3.2 to match the project runtime')

    model = onnx.load(source)
    if next(item.version for item in model.opset_import if not item.domain) < 12:
        model = onnx.version_converter.convert_version(model, 17)
    for tensor in (*model.graph.input, *model.graph.output):
        tensor.type.tensor_type.shape.dim[0].dim_value = 1
    del model.graph.value_info[:]
    model = onnx.shape_inference.infer_shapes(model)

    with TemporaryDirectory() as directory:
        fixed = Path(directory) / 'osnet-batch1.onnx'
        onnx.save(model, fixed)
        compiler = RKNN()
        try:
            steps = (
                ('config', compiler.config, {'target_platform': 'rk3588'}),
                ('load_onnx', compiler.load_onnx, {'model': str(fixed)}),
                ('build', compiler.build, {'do_quantization': False}),
                ('export_rknn', compiler.export_rknn, {'export_path': str(output)}),
            )
            for name, operation, options in steps:
                result = operation(**options)
                if result != 0:
                    raise RuntimeError(f'{name} failed: {result}')
        finally:
            compiler.release()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    export(args.source, args.output)
