#!/usr/bin/env python3
"""Build the pinned PP-Human artifact and qualify it on a physical RK3588."""

import argparse
import csv
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import subprocess
import tarfile
import time

import cv2
import numpy as np

from app.core.person_attribute_inference import (
    AGE_GROUPS,
    ASSET_DIR,
    FIELDS,
    INPUT_HEIGHT,
    INPUT_WIDTH,
    MEAN,
    SOURCE_SHA256,
    SOURCE_URL,
    STD,
    age_indices_for_metadata,
    classify,
    model_filename,
    onnx_input,
    probabilities,
    resize_crop,
    sha256,
)


_MODEL_DIR = 'PPLCNet_x1_0_person_attribute_945_infer'
_TOOLKIT_VERSION = '2.3.2'
_MIN_AGREEMENT = 0.98


def extract_paddle(archive, directory):
    if sha256(archive) != SOURCE_SHA256:
        raise ValueError('PP-Human source archive checksum mismatch')
    model, weights = (Path(directory) / name for name in ('inference.pdmodel', 'inference.pdiparams'))
    with tarfile.open(archive) as source:
        for path in (model, weights):
            with source.extractfile(f'{_MODEL_DIR}/{path.name}') as data, path.open('wb') as out:
                shutil.copyfileobj(data, out)
    return model, weights


def export(args):
    import onnx

    with TemporaryDirectory() as directory:
        model, weights = extract_paddle(args.source, directory)
        converted = Path(directory) / 'export.onnx'
        subprocess.run([
            'paddle2onnx', '--model_dir', directory, '--model_filename', model.name,
            '--params_filename', weights.name, '--opset_version', '14',
            '--save_file', str(converted),
        ], check=True)
        graph = onnx.load(converted)
    if len(graph.graph.input) != 1 or len(graph.graph.output) != 1:
        raise ValueError('Expected one PP-Human input and one output')
    input_dims = graph.graph.input[0].type.tensor_type.shape.dim
    if len(input_dims) != 4:
        raise ValueError('Expected NCHW PP-Human input')
    for dim, size in zip(input_dims, (1, 3, INPUT_HEIGHT, INPUT_WIDTH)):
        if dim.HasField('dim_value') and dim.dim_value not in (size, -1):
            raise ValueError('Unexpected PP-Human input shape')
        dim.dim_value = size
    graph.graph.output[0].type.tensor_type.shape.dim[0].dim_value = 1
    del graph.graph.value_info[:]
    graph = onnx.shape_inference.infer_shapes(graph)
    onnx.checker.check_model(graph)
    onnx.save(graph, args.onnx)


def image_paths(directory):
    return sorted(
        path for path in directory.rglob('*')
        if path.is_file() and not path.name.startswith('.')
        and path.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}
    )


def read_rgb(path):
    image = cv2.imread(str(path))
    if image is None:
        raise ValueError(f'Cannot decode {path}')
    return resize_crop(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))


def compile_rknn(args):
    if version('rknn-toolkit2') != _TOOLKIT_VERSION:
        raise ValueError(f'Use RKNN-Toolkit2 {_TOOLKIT_VERSION}')
    from rknn.api import RKNN

    int8 = args.precision == 'int8'
    with TemporaryDirectory() as directory:
        dataset = None
        if int8:
            paths = image_paths(args.calibration)
            if len(paths) < 100:
                raise ValueError('INT8 requires at least 100 representative pedestrian crops')
            prepared = []
            for index, path in enumerate(paths):
                target = Path(directory) / f'{index}.png'
                if not cv2.imwrite(str(target), cv2.cvtColor(read_rgb(path), cv2.COLOR_RGB2BGR)):
                    raise OSError(f'Cannot write calibration crop {target}')
                prepared.append(str(target))
            dataset = Path(directory) / 'calibration.txt'
            dataset.write_text('\n'.join(prepared) + '\n', encoding='utf-8')

        compiler = RKNN()
        try:
            steps = (
                ('config', compiler.config, {
                    'target_platform': 'rk3588',
                    'mean_values': [[v * 255 for v in MEAN]],
                    'std_values': [[v * 255 for v in STD]],
                    'quant_img_RGB2BGR': False,
                }),
                ('load_onnx', compiler.load_onnx, {'model': str(args.onnx)}),
                ('build', compiler.build, {
                    'do_quantization': int8, **({'dataset': str(dataset)} if int8 else {}),
                }),
                ('export_rknn', compiler.export_rknn, {'export_path': str(args.rknn)}),
            )
            for name, step, options in steps:
                if step(**options) != 0:
                    raise RuntimeError(f'RKNN {name} failed')
        finally:
            compiler.release()


def verify_age_mapping(scores, labels):
    # Both official interpretations have the same middle bin and disagree on
    # the outer bins. Assess both against independent, known-age crops.
    groups = {label for label, _ in labels}
    if groups != set(AGE_GROUPS):
        raise ValueError('Supply known-age references for all three age groups')
    candidates = []
    agreement = {}
    for order in ((19, 20, 21), (21, 20, 19)):
        younger, _, older = order
        matches = {group: [] for group in AGE_GROUPS}
        for label, index in labels:
            row = scores[index]
            if label == AGE_GROUPS[1]:
                matches[label].append(row[20] > max(row[19], row[21]))
            else:
                expected, opposite = (younger, older) if label == AGE_GROUPS[0] else (older, younger)
                matches[label].append(row[expected] > row[opposite])
        agreement[order] = {group: (int(sum(values)), len(values)) for group, values in matches.items()}
        if all(correct > total / 2 for correct, total in agreement[order].values()):
            candidates.append(order)
    if len(candidates) != 1:
        raise ValueError(f'Known-age references do not confirm a single age-index mapping: {agreement}')
    return candidates[0]


def reference(args):
    import onnxruntime as ort
    import paddle

    paths = image_paths(args.holdout)
    if len(paths) < 100:
        raise ValueError('Use at least 100 independent holdout crops')
    names = [path.relative_to(args.holdout).as_posix() for path in paths]
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(args.onnx), sess_options=options, providers=['CPUExecutionProvider'])
    input_name = session.get_inputs()[0].name
    rows = []
    max_delta = 0.0
    with TemporaryDirectory() as directory:
        model, weights = extract_paddle(args.source, directory)
        config = paddle.inference.Config(str(model), str(weights))
        config.disable_gpu()
        config.disable_glog_info()
        config.set_cpu_math_library_num_threads(1)
        predictor = paddle.inference.create_predictor(config)
        source_input = predictor.get_input_handle(predictor.get_input_names()[0])
        source_output = predictor.get_output_handle(predictor.get_output_names()[0])
        for path in paths:
            inputs = onnx_input(read_rgb(path))
            source_input.reshape(inputs.shape)
            source_input.copy_from_cpu(inputs)
            predictor.run()
            paddle_scores = probabilities([source_output.copy_to_cpu()])
            onnx_scores = probabilities(session.run(None, {input_name: inputs}))
            max_delta = max(max_delta, float(np.max(np.abs(paddle_scores - onnx_scores))))
            rows.append(onnx_scores)
    if max_delta > 0.001:
        raise ValueError(f'Paddle/ONNX maximum probability delta {max_delta:.6f} exceeds 0.001')
    rows = np.stack(rows)
    indices = {name: index for index, name in enumerate(names)}
    with args.age_labels.open(newline='', encoding='utf-8') as source:
        labels = [(row['age_group'], indices[row['path']]) for row in csv.DictReader(source)]
    if len({index for _, index in labels}) != len(labels):
        raise ValueError('Each known-age reference must be unique')
    age_indices = verify_age_mapping(rows, labels)
    np.savez_compressed(
        args.output, names=names, hashes=[sha256(path) for path in paths],
        scores=rows, age_indices=np.asarray(age_indices, dtype=np.int32), paddle_onnx_max_delta=max_delta,
    )
    print(json.dumps({'age_indices': age_indices, 'paddle_onnx_max_delta': max_delta, 'crops': len(rows)}))


def _check_board_runtime():
    candidates = (
        Path('/proc/device-tree/compatible'),
        Path('/sys/firmware/devicetree/base/compatible'),
    )
    compatible = next((path.read_bytes() for path in candidates if path.is_file()), b'')
    supported_boards = {b'rockchip,rk3588', b'rockchip,rk3588s'}
    if supported_boards.isdisjoint(compatible.split(b'\0')) or version('rknn-toolkit-lite2') != _TOOLKIT_VERSION:
        raise ValueError(f'Qualify on an RK3588 or RK3588S board with RKNNLite {_TOOLKIT_VERSION}')


def qualify(args):
    from app.core.face_inference import RknnRunner

    _check_board_runtime()
    digest = sha256(args.rknn)
    with np.load(args.reference) as source:
        names = source['names']
        hashes = source['hashes']
        labels = source['scores']
        age_indices = age_indices_for_metadata(tuple(int(index) for index in source['age_indices']))
        paddle_onnx_max_delta = float(source['paddle_onnx_max_delta'])

    agreements = {field: 0 for field in FIELDS}
    coverage = {field: 0 for field in FIELDS}
    times = []
    runner = RknnRunner(str(args.rknn), {})
    try:
        for name, expected_hash, scores in zip(names, hashes, labels, strict=True):
            path = args.holdout / name
            if sha256(path) != expected_hash:
                raise ValueError(f'Holdout crop changed: {name}')
            crop = read_rgb(path)
            started = time.perf_counter()
            candidate = classify(probabilities(runner.infer(crop[None])), age_indices)
            times.append(1000 * (time.perf_counter() - started))
            expected = classify(scores, age_indices)
            for field in FIELDS:
                agreements[field] += candidate[field] == expected[field]
                coverage[field] += expected[field] is not None
    finally:
        runner.close()

    report = {
        'crops': len(names),
        'paddle_onnx_max_delta': paddle_onnx_max_delta,
        'agreement': {field: count / len(names) for field, count in agreements.items()},
        'reference_coverage': {field: count / len(names) for field, count in coverage.items()},
        'p95_inference_ms': float(np.percentile(times, 95)),
    }
    print(json.dumps(report, indent=2))
    if min(report['agreement'].values()) < _MIN_AGREEMENT or not all(coverage.values()):
        raise SystemExit('RKNN did not meet per-field parity and coverage requirements')
    metadata = {
        'precision': args.precision,
        'sha256': digest,
        'age_indices': age_indices,
        'source_url': SOURCE_URL,
        'source_sha256': SOURCE_SHA256,
        'toolkit_version': _TOOLKIT_VERSION,
        'validation': report,
    }
    if args.install:
        args.install.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=args.install) as directory:
            model = Path(directory) / model_filename(args.precision)
            manifest = Path(directory) / 'model.json'
            shutil.copyfile(args.rknn, model)
            manifest.write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
            model.replace(args.install / model.name)
            manifest.replace(args.install / manifest.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export_parser = commands.add_parser('export')
    export_parser.add_argument('source', type=Path)
    export_parser.add_argument('onnx', type=Path)
    export_parser.set_defaults(run=export)
    build_parser = commands.add_parser('compile')
    build_parser.add_argument('onnx', type=Path)
    build_parser.add_argument('rknn', type=Path)
    build_parser.add_argument('--precision', choices=('int8', 'fp16'), default='int8')
    build_parser.add_argument('--calibration', type=Path)
    build_parser.set_defaults(run=compile_rknn)
    reference_parser = commands.add_parser('reference')
    reference_parser.add_argument('source', type=Path)
    reference_parser.add_argument('onnx', type=Path)
    reference_parser.add_argument('holdout', type=Path)
    reference_parser.add_argument('output', type=Path)
    reference_parser.add_argument('--age-labels', type=Path, required=True, help='CSV with path and age_group columns')
    reference_parser.set_defaults(run=reference)
    qualify_parser = commands.add_parser('qualify')
    qualify_parser.add_argument('rknn', type=Path)
    qualify_parser.add_argument('holdout', type=Path)
    qualify_parser.add_argument('reference', type=Path)
    qualify_parser.add_argument('--precision', choices=('int8', 'fp16'), default='int8')
    qualify_parser.add_argument('--install', type=Path, const=ASSET_DIR, nargs='?')
    qualify_parser.set_defaults(run=qualify)
    args = parser.parse_args()
    if args.command == 'compile' and args.precision == 'int8' and args.calibration is None:
        parser.error('INT8 compilation requires --calibration')
    args.run(args)


if __name__ == '__main__':
    main()
