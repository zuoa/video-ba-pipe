#!/usr/bin/env python3
"""Compile the catalog's ReID exports for RK3588 with RKNN-Toolkit2 2.3.2."""

import argparse
import hashlib
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import onnx

from app.core.reid_defaults import ADDITIONAL_REID_MODELS, DEFAULT_REID_SOURCE


def _reorder_osnet_ain_stem(model):
    # max(relu(x)) == relu(max(x)). Moving ReLU after pooling avoids the
    # InstanceNormalization/ReLU fusion that produces Inf on RK3588.
    nodes = model.graph.node
    normalization, relu, pool = nodes[1:4]
    if (normalization.op_type, relu.op_type, pool.op_type) != (
        'InstanceNormalization', 'Relu', 'MaxPool',
    ) or relu.input[0] != normalization.output[0] or pool.input[0] != relu.output[0]:
        raise ValueError('Unexpected OSNet-AIN stem')
    output = pool.output[0]
    pool.input[0] = normalization.output[0]
    pool.output[0] = f'{output}_before_relu'
    relu.input[0] = pool.output[0]
    relu.output[0] = output
    nodes.remove(pool)
    nodes.insert(2, pool)


def export(source: Path, output: Path):
    sources = (DEFAULT_REID_SOURCE, *(
        artifact for model in ADDITIONAL_REID_MODELS for artifact in model['artifacts']
        if artifact['filename'].endswith('.onnx')
    ))
    reference = next((item for item in sources if item['filename'] == source.name), None)
    if not reference or hashlib.sha256(source.read_bytes()).hexdigest() != reference['sha256']:
        raise ValueError('Expected a pinned ONNX file from the ReID catalog')
    if version('rknn-toolkit2') != '2.3.2':
        raise RuntimeError('Use RKNN-Toolkit2 2.3.2 to match the project runtime')
    from rknn.api import RKNN

    model = onnx.load(source)
    if next(item.version for item in model.opset_import if not item.domain) < 12:
        model = onnx.version_converter.convert_version(model, 17)
    if source.name == 'osnet_ain_x1_0_msmt17.onnx':
        _reorder_osnet_ain_stem(model)
    for tensor in (*model.graph.input, *model.graph.output):
        tensor.type.tensor_type.shape.dim[0].dim_value = 1
    del model.graph.value_info[:]
    model = onnx.shape_inference.infer_shapes(model)

    with TemporaryDirectory() as directory:
        fixed = Path(directory) / 'reid-batch1.onnx'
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
