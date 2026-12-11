import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from peewee import SqliteDatabase
import pytest

from app.core import alert_delivery, workflow_executor
from app.core.database_models import Alert, AlertDeliveryTask, VideoSource, Workflow
from app.core.execution_log_collector import ExecutionLogCollector
from app.core.frame_utils import rgb_to_frame_format
from app.core.numeric_window_detector import NumericWindowDetector
from app.core.public_media_config import PublicMediaConfig
from app.core.window_detector import WindowDetector
from app.core.workflow_executor import VIDEO_FRAME_PIXEL_FORMAT, WorkflowExecutor
from app.core.workflow_types import (
    AlertNodeData,
    AlgorithmNodeData,
    ConditionNodeData,
    FunctionNodeData,
    SourceNodeData,
    create_node_data,
)
from app.plugins.script_algorithm import ScriptAlgorithm


BOX = {'box': [1, 1, 10, 10], 'confidence': 0.9, 'label_name': 'banner'}
OCR_DET = {'box': [2, 2, 8, 8], 'confidence': 0.95, 'text': '安全', 'label_name': '安全'}


class _CountingAlgo:
    def __init__(self, detections=None, metadata=None, skip=False):
        self.call_count = 0
        self._detections = list(detections or [])
        self._metadata = dict(metadata or {})
        self._skip = skip

    def process(self, frame, roi_regions, upstream_results=None):
        self.call_count += 1
        if self._skip:
            return {
                'detections': [],
                'metadata': {
                    'execution_state': 'skipped',
                    'reason_code': 'upstream_empty',
                    'skipped': True,
                    'ocr_checked': False,
                },
            }
        return {
            'detections': [dict(item) for item in self._detections],
            'metadata': dict(self._metadata),
        }


def _conn(src, dst, condition=None):
    return {'from': src, 'to': dst, 'from_node_id': src, 'to_node_id': dst, 'condition': condition}


def _algo_node(node_id, interval_seconds=0):
    return AlgorithmNodeData(
        node_id=node_id,
        interval_seconds=interval_seconds,
        config={'interval_seconds': interval_seconds},
    )


def _stub_executor(nodes, connections, algorithms=None):
    executor = WorkflowExecutor.__new__(WorkflowExecutor)
    executor.workflow_id = 1
    executor.test_mode = False
    executor._state_lock = threading.Lock()
    executor.nodes = nodes
    executor.connections = connections
    executor.execution_graph = defaultdict(list)
    executor._build_execution_graph()
    executor.node_results_cache = {}
    executor.condition_diagnostics_cache = {}
    executor.execution_results = {}
    executor.executed_nodes = []
    executor.skipped_nodes = set()
    executor._in_progress_nodes = set()
    executor._node_completion_events = {}
    executor.node_last_exec_time = {node_id: 0 for node_id in nodes}
    executor.algorithms = {}
    executor.algorithm_configs = {}
    executor.algorithm_datamap = {}
    executor.algorithm_roi_configs = {}
    executor.external_api_configs = {}
    executor._latest_algorithm_results = {}
    executor.workflow_data = {
        'nodes': [{'id': node_id, 'type': node.node_type, 'config': getattr(node, 'config', {}) or {}}
                  for node_id, node in nodes.items()]
    }
    executor.alert_calls = []
    executor.condition_calls = []

    algorithms = algorithms or {}
    for node_id, algo in algorithms.items():
        _attach_algo(executor, node_id, algo)

    orig_condition = executor._handle_condition_node

    def _spy_condition(node_id, context):
        executor.condition_calls.append(node_id)
        return orig_condition(node_id, context)

    def _record_alert(node_id, context):
        executor.alert_calls.append({
            'node_id': node_id,
            'has_detection': context.get('has_detection'),
            'detections': list((context.get('result') or {}).get('detections') or []),
            'result': dict(context.get('result') or {}),
        })
        return context

    executor._handle_condition_node = _spy_condition
    executor.node_handlers = {
        'source': executor._handle_source_node,
        'algorithm': executor._handle_algorithm_node,
        'condition': _spy_condition,
        'time_schedule': executor._handle_time_schedule_node,
        'output': _record_alert,
        'roi_draw': executor._handle_roi_draw_node,
        'roi': executor._handle_roi_draw_node,
        'alert': _record_alert,
        'function': executor._handle_function_node,
        'external_api': executor._handle_external_api_node,
        'webhook': executor._handle_webhook_node,
    }
    return executor


def _attach_algo(executor, node_id, algo, algorithm_type=None):
    if algorithm_type is None:
        algorithm_type = 'ocr' if node_id.startswith('ocr') else 'script'
    executor.algorithms[node_id] = algo
    executor.algorithm_configs[node_id] = {'algorithm_id': 1}
    executor.algorithm_datamap[node_id] = {
        'name': node_id,
        'algorithm_type': algorithm_type,
        'label_color': '#FF0000',
        'interval_seconds': 0,
    }


def _frame_context(**extra):
    context = {
        'frame_nv12': np.zeros((8, 8, 3), dtype=np.uint8),
        'frame': np.zeros((8, 8, 3), dtype=np.uint8),
        'frame_timestamp': 1.0,
        'roi_regions': [],
        'log_collector': ExecutionLogCollector(),
    }
    context.update(extra)
    return context


def _run(executor, extra_context=None, worker_pool=None):
    context = _frame_context(**(extra_context or {}))
    with executor._state_lock:
        executor.executed_nodes.clear()
        executor.skipped_nodes.clear()
        executor.execution_results.clear()
        executor._in_progress_nodes.clear()
        executor._node_completion_events.clear()
    executor._execute_by_topology_levels(executor=worker_pool, context=context)
    return context


def _skip_cache(executor, node_id):
    return executor.node_results_cache.get(node_id) or {}


@pytest.fixture
def height_ratio_workflow():
    def build(mouth_detections, head_detections, config=None, mouth_gate=None, head_gate=None):
        mouth = _CountingAlgo(detections=mouth_detections)
        head = _CountingAlgo(detections=head_detections)
        nodes = {
            'source': SourceNodeData(node_id='source'),
            'mouth': _algo_node('mouth'),
            'head': _algo_node('head'),
            'ratio': FunctionNodeData(node_id='ratio', config={
                'function_name': 'height_ratio', 'operator': 'greater_than', 'threshold': 0.3,
                **(config or {}),
            }),
            'alert': AlertNodeData(node_id='alert'),
        }
        executor = _stub_executor(nodes, [
            _conn('source', 'mouth'), _conn('source', 'head'),
            _conn('mouth', 'ratio', mouth_gate), _conn('head', 'ratio', head_gate), _conn('ratio', 'alert'),
        ], {'mouth': mouth, 'head': head})
        return executor, mouth, head

    return build


@pytest.mark.parametrize('first', ['mouth', 'head'])
def test_height_ratio_does_not_forward_a_single_hit(height_ratio_workflow, first):
    executor, _, _ = height_ratio_workflow([], [BOX, BOX])
    build_levels = executor._build_topology_levels
    executor._build_topology_levels = lambda: [
        sorted(level, key=lambda node_id: node_id != first) for level in build_levels()
    ]

    _run(executor)

    assert len(executor.alert_calls) == 1
    assert executor.alert_calls[0]['has_detection'] is False
    assert executor.alert_calls[0]['detections'] == []
    assert executor.node_results_cache['ratio']['result']['function_results'] == []


@pytest.mark.parametrize('unavailable', ['failure', 'interval', 'skipped', 'error_result'])
def test_height_ratio_does_not_use_previous_frame_results(height_ratio_workflow, unavailable):
    executor, mouth, _ = height_ratio_workflow([BOX], [BOX])
    _run(executor)
    assert len(executor.alert_calls) == 1
    assert executor.alert_calls[0]['has_detection'] is True
    assert len(executor.alert_calls[0]['result']['function_results']) == 1

    def fail(*args, **kwargs):
        raise RuntimeError('detection failed')

    if unavailable == 'failure':
        mouth.process = fail
    elif unavailable == 'interval':
        executor.nodes['mouth'].interval_seconds = 10
        executor.node_last_exec_time['mouth'] = time.time()
    elif unavailable == 'skipped':
        mouth._skip = True
    else:
        mouth._metadata = {'error': 'detection failed'}
    executor.alert_calls.clear()
    _run(executor, {'frame_timestamp': 2.0})

    assert executor.alert_calls == []
    assert executor.node_results_cache['ratio']['has_detection'] is False


def test_height_ratio_uses_configured_inputs_and_class_filters(height_ratio_workflow):
    mouth = {**BOX, 'class': 1, 'box': [0, 0, 8, 4]}
    head = {**BOX, 'class': 2, 'box': [0, 0, 10, 10]}
    executor, _, head_algo = height_ratio_workflow([mouth], [head], config={
        'input_a': {'node_id': 'mouth', 'class_filter': [1]},
        'input_b': {'node_id': 'head', 'class_filter': [2]},
    }, mouth_gate='detected', head_gate='not_detected')
    executor.connections[2:4] = reversed(executor.connections[2:4])

    with ThreadPoolExecutor(max_workers=2) as pool:
        _run(executor, worker_pool=pool)

    assert len(executor.alert_calls) == 1
    matches = executor.alert_calls[0]['result']['function_results']
    assert [match['ratio'] for match in matches] == [0.4]

    executor.alert_calls.clear()
    head_algo._detections = [{**head, 'class': 3}]
    _run(executor, {'frame_timestamp': 2.0})

    assert executor.alert_calls[0]['has_detection'] is False
    assert executor.node_results_cache['ratio']['result']['function_results'] == []


def test_height_ratio_compares_alarm_boxes_in_the_same_coordinate_system(height_ratio_workflow):
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mouth = {**BOX, 'box': [866, 384, 968, 452]}
    head = {**BOX, 'box': [541 / 1280, 8 / 720, 1033 / 1280, 517 / 720]}
    executor, _, _ = height_ratio_workflow([mouth], [head], config={
        'input_a': {'node_id': 'mouth'}, 'input_b': {'node_id': 'head'},
    })

    context = _run(executor, {'frame': frame})

    assert len(executor.alert_calls) == 1
    assert executor.alert_calls[0]['has_detection'] is False
    assert executor.alert_calls[0]['detections'] == []
    preview = executor._build_node_result_data('ratio', executor.nodes['ratio'], context)
    assert '实际值 13.36%' in preview['message']
    assert '条件 > 30.00%' in preview['message']
    assert '匹配 0 次' in preview['message']
    assert preview['calculation']['compared_count'] == 1
    assert preview['calculation']['maximum'] == pytest.approx(68 / 509)


@pytest.mark.parametrize('reference_input', ['input_a', 'input_b'])
def test_height_ratio_coverage_only_sends_the_matching_pair_to_alert(height_ratio_workflow, reference_input):
    target = {**BOX, 'box': [10, 10, 60, 50]}
    reference = {**BOX, 'box': [0.2, 0, 0.8, 1]}
    other_target = {**BOX, 'box': [84, 15, 92, 25]}
    other_reference = {**BOX, 'box': [82, 0, 99, 80]}
    reference_is_a = reference_input == 'input_a'
    input_a, input_b = ('head', 'mouth') if reference_is_a else ('mouth', 'head')
    executor, _, _ = height_ratio_workflow([target, other_target], [reference, other_reference], config={
        'input_a': {'node_id': input_a},
        'input_b': {'node_id': input_b},
        'denominator_input': 'input_b',
        'coverage_pairing': {'reference_input': reference_input},
        'operator': 'less_than' if reference_is_a else 'greater_than',
        'threshold': 3 if reference_is_a else 0.3,
    })
    executor.test_mode = True
    executor.workflow = SimpleNamespace(name='覆盖率配对')
    executor.numeric_window_detector = NumericWindowDetector()
    executor.node_handlers['alert'] = executor._handle_output_node
    screenshots = {}

    def capture_screenshot(node_id, detections, **kwargs):
        screenshots[node_id] = detections

    executor._save_test_result_image = capture_screenshot
    results = executor.test_execute(np.zeros((100, 100, 3), dtype=np.uint8))

    alert = next(node for node in results['nodes'] if node['node_id'] == 'alert')['data']
    assert alert['alert_triggered'] is True
    expected_boxes = [reference, target] if reference_is_a else [target, reference]
    assert screenshots['alert'] == expected_boxes
    result = executor.node_results_cache['ratio']['result']
    match, = result['function_results']
    assert [match['object_a'], match['object_b']] == expected_boxes
    assert match['coverage'] == pytest.approx(0.8)
    assert match['ratio'] == pytest.approx(2.5 if reference_is_a else 0.4)
    assert result['metadata']['calculation']['compared_count'] == 2
    assert '匹配框覆盖率 80.00%' in result['metadata']['calculation_summary']


@pytest.mark.parametrize('pairing', [None, {}], ids=['legacy', 'coverage-enabled'])
@pytest.mark.parametrize('reference_boxes', [
    pytest.param([[70, 0, 99, 60]], id='disjoint'),
    pytest.param([[0, 0, 80, 100], [0, 0, 60, 60]], id='ambiguous'),
])
def test_height_ratio_coverage_skips_disjoint_and_ambiguous_targets(height_ratio_workflow, pairing, reference_boxes):
    target = {**BOX, 'box': [10, 10, 20, 30]}
    references = [{**BOX, 'box': box} for box in reference_boxes]
    config = {'coverage_pairing': pairing} if pairing is not None else {}
    executor, _, _ = height_ratio_workflow([target], references, config=config)

    _run(executor, {'frame': np.zeros((100, 100, 3), dtype=np.uint8)})

    alert = executor.alert_calls[0]
    assert alert['has_detection'] is (pairing is None)
    if pairing is None:
        match, = alert['result']['function_results']
        assert match['ratio'] == pytest.approx(20 / 60)
        assert 'coverage' not in match
    else:
        assert alert['detections'] == []
        assert alert['result']['metadata']['calculation']['compared_count'] == 0


@pytest.mark.parametrize(('min_coverage', 'matched'), [(0.7, True), (1.0, False)])
def test_height_ratio_uses_configured_minimum_coverage(height_ratio_workflow, min_coverage, matched):
    target = {**BOX, 'box': [10, 10, 60, 50]}
    reference = {**BOX, 'box': [25, 0, 80, 100]}
    executor, _, _ = height_ratio_workflow([target], [reference], config={
        'coverage_pairing': {'min_coverage': min_coverage},
    })

    _run(executor, {'frame': np.zeros((100, 100, 3), dtype=np.uint8)})

    assert executor.alert_calls[0]['has_detection'] is matched


@pytest.mark.parametrize(('function_name', 'ratio_b_over_a'), [
    ('height_ratio', 10),
    ('width_ratio', 5),
    ('area_ratio', 50),
])
@pytest.mark.parametrize('denominator_input', ['input_a', 'input_b'])
def test_dual_input_ratio_uses_selected_denominator(
    height_ratio_workflow, function_name, ratio_b_over_a, denominator_input,
):
    mouth = {**BOX, 'box': [0, 0, 20, 10]}
    head = {**BOX, 'box': [0, 0, 100, 100]}
    executor, _, _ = height_ratio_workflow([mouth], [head], config={
        'function_name': function_name,
        'input_a': {'node_id': 'mouth'},
        'input_b': {'node_id': 'head'},
        'denominator_input': denominator_input,
    })
    executor.connections[2:4] = reversed(executor.connections[2:4])

    context = _run(executor, {'frame': np.zeros((100, 100, 3), dtype=np.uint8)})

    result = executor.alert_calls[0]['result']
    if denominator_input == 'input_a':
        assert [match['ratio'] for match in result['function_results']] == [ratio_b_over_a]
        assert result['function_results'][0]['object_a']['box'] == mouth['box']
        assert result['function_results'][0]['object_b']['box'] == head['box']
        assert any('head ÷ mouth' in log['content'] for log in context['log_collector'].logs)
    else:
        assert result['function_results'] == []
        assert any('mouth ÷ head' in log['content'] for log in context['log_collector'].logs)
    assert result['metadata']['denominator_input'] == denominator_input


def test_function_output_reports_calculation_range_and_matches(height_ratio_workflow):
    mouth = [{**BOX, 'box': [0, 0, 20, height]} for height in (10, 40)]
    head = {**BOX, 'box': [0, 0, 100, 100]}
    executor, _, _ = height_ratio_workflow(mouth, [head])

    context = _run(executor, {'frame': np.zeros((100, 100, 3), dtype=np.uint8)})

    assert len(executor.alert_calls[0]['detections']) == 2
    assert [match['ratio'] for match in executor.alert_calls[0]['result']['function_results']] == [0.4]
    preview = executor._build_node_result_data('ratio', executor.nodes['ratio'], context)
    assert '实际值 10.00%～40.00%' in preview['message']
    assert '计算 2 次，匹配 1 次' in preview['message']
    log_message = context['log_collector'].build_alert_message()
    assert preview['message'] in log_message


def test_height_ratio_does_not_substitute_an_extra_branch_for_a_missing_input(height_ratio_workflow):
    executor, _, _ = height_ratio_workflow([BOX], [])
    executor.nodes['extra'] = _algo_node('extra')
    _attach_algo(executor, 'extra', _CountingAlgo(detections=[BOX]))
    executor.connections.extend([_conn('source', 'extra'), _conn('extra', 'ratio')])
    executor.execution_graph.clear()
    executor._build_execution_graph()
    executor.nodes['head'].interval_seconds = 10
    executor.node_last_exec_time['head'] = time.time()

    _run(executor)

    assert executor.alert_calls == []
    assert executor.node_results_cache['ratio']['has_detection'] is False


def test_height_ratio_rejects_duplicate_upstream_node(height_ratio_workflow):
    executor, _, _ = height_ratio_workflow([BOX, BOX], [])
    executor.connections[3] = _conn('mouth', 'ratio')
    executor.execution_graph.clear()
    executor._build_execution_graph()

    _run(executor)

    assert executor.alert_calls == []
    assert 'ratio' not in executor.node_results_cache


def test_height_ratio_requires_valid_boxes_and_a_matching_threshold(height_ratio_workflow):
    mouth_detections = [
        {**BOX, 'box': [0, 0, 8, 2]},
        {**BOX, 'box': [8, 0, 0, 10]},
        {'label_name': 'No box'},
    ]
    head = {**BOX, 'box': [0, 0, 10, 10]}
    executor, _, _ = height_ratio_workflow(mouth_detections, [head])

    _run(executor)

    assert len(executor.alert_calls) == 1
    assert executor.alert_calls[0]['has_detection'] is False


def test_single_input_function_uses_only_configured_branch(height_ratio_workflow):
    head = {**BOX, 'box': [0, 0, 5, 4]}
    executor, _, _ = height_ratio_workflow([], [head], config={
        'function_name': 'height_ratio_frame', 'input_a': {'node_id': 'head'},
    })
    executor.nodes['mouth'].interval_seconds = 10
    executor.node_last_exec_time['mouth'] = time.time()

    _run(executor)

    assert len(executor.alert_calls) == 1
    matches = executor.alert_calls[0]['result']['function_results']
    assert [match['ratio'] for match in matches] == [0.5]


@pytest.mark.parametrize(('box', 'expected_ratio'), [
    ([0, 10, 20, 39], None),
    ([0, 10, 20, 40], None),
    ([0, 10, 20, 41], 0.31),
    ([0, -20, 20, 20], None),
    ([0, 80, 20, 120], None),
    ([175, 0, 190, 50], None),
    ([0, -20, 20, 31], 0.31),
])
def test_height_ratio_frame_uses_visible_height_for_alert(height_ratio_workflow, box, expected_ratio):
    mouth = {**BOX, 'box': box}
    head = {**BOX, 'box': [0, 0, 20, 80]}
    executor, _, _ = height_ratio_workflow([mouth], [head], config={
        'function_name': 'height_ratio_frame', 'input_a': {'node_id': 'mouth'},
    })
    build_levels = executor._build_topology_levels
    executor._build_topology_levels = lambda: [
        sorted(level, key=lambda node_id: node_id != 'head') for level in build_levels()
    ]
    executor.test_mode = True
    executor.workflow = SimpleNamespace(name='高度占比')
    executor.numeric_window_detector = NumericWindowDetector()
    executor._save_test_result_image = lambda *args, **kwargs: None
    executor.node_handlers['alert'] = executor._handle_output_node
    frame = np.zeros((100, 160, 3), dtype=np.uint8)

    results = executor.test_execute(frame)

    alert = next(node for node in results['nodes'] if node['node_id'] == 'alert')['data']
    assert alert['alert_triggered'] is (expected_ratio is not None)
    matches = executor.node_results_cache['ratio']['result']['function_results']
    if expected_ratio is None:
        assert matches == []
        assert alert['debug_info']['trigger_reason'] == '测试模式：上游条件未通过'
        assert 'alert_event' not in executor.node_results_cache['alert']
    else:
        assert [match['ratio'] for match in matches] == [expected_ratio]


def test_height_ratio_frame_under_threshold_stops_live_alert(height_ratio_workflow):
    executor, _, _ = height_ratio_workflow([{**BOX, 'box': [0, -20, 20, 20]}], [], config={
        'function_name': 'height_ratio_frame',
    })
    executor.running = True
    executor.video_source = SimpleNamespace(id=1)
    executor.window_detector = WindowDetector()
    executor._process_due_reviews = lambda *args: None
    executor._record_run_once_profile = lambda *args: None
    executor.node_handlers['alert'] = executor._handle_output_node
    frame = rgb_to_frame_format(np.zeros((100, 160, 3), dtype=np.uint8), VIDEO_FRAME_PIXEL_FORMAT)

    executor.run_once(frame, frame_timestamp=1.0)

    assert executor.node_results_cache['alert']['alert_triggered'] is False
    assert executor.node_results_cache['alert']['detection_count'] == 0


def _banner_graph(edge_condition, yolo_dets=None, ocr_dets=None, yolo_interval=0, ocr_interval=0):
    yolo = _CountingAlgo(detections=yolo_dets or [])
    ocr = _CountingAlgo(
        detections=ocr_dets or [],
        metadata={'ocr_checked': True, 'full_text': '安全'} if ocr_dets else {},
    )
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'yolo': _algo_node('yolo', yolo_interval),
        'ocr': _algo_node('ocr', ocr_interval),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'yolo'),
        _conn('yolo', 'ocr', edge_condition),
        _conn('ocr', 'alert'),
    ]
    executor = _stub_executor(nodes, connections, {'yolo': yolo, 'ocr': ocr})
    return executor, yolo, ocr


def test_empty_yolo_detected_edge_skips_ocr_process():
    executor, yolo, ocr = _banner_graph('detected', yolo_dets=[])
    _run(executor)

    assert yolo.call_count == 1
    assert ocr.call_count == 0
    sentinel = _skip_cache(executor, 'ocr')
    assert sentinel.get('skipped') is True
    metadata = (sentinel.get('result') or {}).get('metadata') or {}
    assert metadata.get('execution_state') == 'skipped'
    assert metadata.get('ocr_checked') is not True
    assert metadata.get('reason_code') == 'upstream_empty'
    assert 'ocr' in executor.skipped_nodes
    assert 'ocr' not in executor.executed_nodes


def test_yolo_with_boxes_detected_edge_runs_ocr_once():
    executor, yolo, ocr = _banner_graph('detected', yolo_dets=[BOX], ocr_interval=0)
    _run(executor)

    assert yolo.call_count == 1
    assert ocr.call_count == 1
    assert 'ocr' in executor.executed_nodes
    assert 'ocr' not in executor.skipped_nodes
    cached = _skip_cache(executor, 'ocr')
    assert cached.get('skipped') is not True


def test_null_edge_yolo_interval_skip_still_runs_ocr():
    executor, yolo, ocr = _banner_graph(None, yolo_dets=[BOX], yolo_interval=1, ocr_interval=0)
    executor.node_last_exec_time['yolo'] = time.time()
    _run(executor)

    assert yolo.call_count == 0
    assert ocr.call_count == 1
    assert 'ocr' not in executor.skipped_nodes
    assert 'ocr' in executor.executed_nodes


@pytest.mark.parametrize('missing_sample', ['interval', 'failed', 'skipped'])
def test_tracker_only_updates_on_current_detection_samples(missing_sample):
    detector = _CountingAlgo(detections=[BOX])
    tracker = ScriptAlgorithm({
        'id': 2,
        'name': 'tracker',
        'script_path': 'templates/object_tracker.py',
        'backend': 'iou',
        'max_misses': 1,
    })
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'yolo': _algo_node('yolo'),
        'tracker': _algo_node('tracker'),
        'alert': AlertNodeData(node_id='alert'),
    }
    executor = _stub_executor(
        nodes,
        [_conn('source', 'yolo'), _conn('yolo', 'tracker'), _conn('tracker', 'alert')],
        {'yolo': detector, 'tracker': tracker},
    )

    def run_at(timestamp):
        _run(executor, {'_replay_timestamp': timestamp, 'frame_timestamp': timestamp})
        return executor.node_results_cache['tracker']['result']

    try:
        first_id = run_at(1)['detections'][0]['track_id']
        first_alert_count = len(executor.alert_calls)
        assert first_alert_count > 0
        if missing_sample == 'interval':
            nodes['yolo'].interval_seconds = 2
            executor.node_last_exec_time['yolo'] = 1
        elif missing_sample == 'failed':
            detector._metadata = {'sample_status': 'failed'}
        else:
            detector._skip = True

        assert run_at(2)['metadata']['reason_code'] == 'no_current_detection_sample'
        assert 'tracker' in executor.skipped_nodes
        assert len(executor.alert_calls) == first_alert_count

        nodes['yolo'].interval_seconds = 0
        detector._metadata = {}
        detector._skip = False
        assert run_at(3)['detections'][0]['track_id'] == first_id

        detector._detections = []
        assert run_at(4)['detections'] == []
        assert 'tracker' in executor.executed_nodes
        detector._detections = [BOX]
        assert run_at(5)['detections'][0]['track_id'] != first_id
    finally:
        tracker.cleanup()


@pytest.mark.parametrize(('selected', 'expected_direction'), [
    (None, 'both'),
    (['in'], 'in'),
    (['out'], 'out'),
    (['in', 'out'], 'both'),
    ([], None),
])
def test_people_flow_alert_directions_keep_both_crossings_in_counts(monkeypatch, selected, expected_direction):
    events = [
        {'event_id': direction, 'direction': direction, 'occurred_at': 1.0}
        for direction in ('in', 'out')
    ]
    counter = _CountingAlgo(
        [{**BOX, 'attributes': {'event': 'line_count', **event}} for event in events],
        {'event': 'line_count', 'crossing_events': events},
    )
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'detector': _algo_node('detector'),
        'counter': _algo_node('counter'),
        'alert': AlertNodeData(node_id='alert'),
    }
    executor = _stub_executor(
        nodes,
        [_conn('source', 'detector'), _conn('detector', 'counter'), _conn('counter', 'alert')],
        {'detector': _CountingAlgo([BOX]), 'counter': counter},
    )
    executor.counting_inputs = {'counter': 'detector'}
    if selected is not None:
        executor.algorithm_configs['counter']['counting_alert_directions'] = frozenset(selected)
    executor.counting_skipped_samples = defaultdict(int)
    executor._crossing_writer = Mock()
    executor._crossing_writer.stats.return_value = {}
    executor.node_handlers['alert'] = executor._handle_output_node
    executor.window_detector = WindowDetector()
    executor._get_storage_pressure = lambda: SimpleNamespace(allow_media=False, used_percent=100)
    executor.video_recorder = None
    executor.workflow = None

    published = []
    database = SqliteDatabase(':memory:')
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    monkeypatch.setattr(workflow_executor, 'db', database)
    monkeypatch.setattr(alert_delivery, 'db', database)
    monkeypatch.setattr(alert_delivery, 'get_message_queue_config', lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(alert_delivery, 'get_public_media_config', PublicMediaConfig)
    monkeypatch.setattr(alert_delivery, 'publish_alert_to_mq', lambda event: published.append(event) or True)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        executor.video_source = VideoSource.create(name='Camera', source_code='camera', source_url='rtsp://camera')
        _run(executor)

        queued = executor._crossing_writer.enqueue.call_args.args[1]
        assert [event['direction'] for event in queued] == ['in', 'out']
        assert executor.node_results_cache['counter']['result']['metadata']['crossing_events'] == events
        triggered = expected_direction is not None
        assert Alert.select().count() == int(triggered)
        assert alert_delivery.AlertDeliveryWorker().run_once() is triggered
        assert [event['direction'] for event in published] == ([expected_direction] if triggered else [])


def test_not_detected_edge_runs_only_when_empty():
    with_boxes, yolo_hit, x_hit = _banner_graph('not_detected', yolo_dets=[BOX])
    _run(with_boxes)
    assert yolo_hit.call_count == 1
    assert x_hit.call_count == 0
    assert (_skip_cache(with_boxes, 'ocr').get('result') or {}).get('metadata', {}).get('reason_code') == 'gate_failed'

    empty, yolo_miss, x_miss = _banner_graph('not_detected', yolo_dets=[])
    _run(empty)
    assert yolo_miss.call_count == 1
    assert x_miss.call_count == 1


def test_condition_true_edge_skips_ocr_without_boxes():
    yolo = _CountingAlgo(detections=[])
    ocr = _CountingAlgo()
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'yolo': _algo_node('yolo'),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {'targetCount': 1, 'comparisonType': '>='},
        }),
        'ocr': _algo_node('ocr'),
    }
    connections = [
        _conn('source', 'yolo'),
        _conn('yolo', 'cond'),
        _conn('cond', 'ocr', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'yolo': yolo, 'ocr': ocr})
    _run(executor)

    assert ocr.call_count == 0
    sentinel = _skip_cache(executor, 'ocr')
    assert sentinel.get('skipped') is True
    assert (sentinel.get('result') or {}).get('metadata', {}).get('reason_code') == 'gate_failed'


def test_mixed_incoming_or_null_edge_runs_ocr():
    # A --null--> OCR + B --detected--> OCR is per-edge OR: A firing runs OCR.
    algo_a = _CountingAlgo(detections=[BOX])
    algo_b = _CountingAlgo(detections=[])
    ocr = _CountingAlgo()
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'a': _algo_node('a'),
        'b': _algo_node('b'),
        'ocr': _algo_node('ocr'),
    }
    connections = [
        _conn('source', 'a'),
        _conn('source', 'b'),
        _conn('a', 'ocr'),
        _conn('b', 'ocr', 'detected'),
    ]
    executor = _stub_executor(nodes, connections, {'a': algo_a, 'b': algo_b, 'ocr': ocr})
    _run(executor)

    assert ocr.call_count == 1
    assert 'ocr' in executor.executed_nodes


def test_same_frame_branch_and_topology_keep_cache():
    executor, yolo, ocr = _banner_graph(None, yolo_dets=[BOX], ocr_dets=[OCR_DET], ocr_interval=1)
    _run(executor)

    assert ocr.call_count == 1
    cached = executor.node_results_cache.get('ocr')
    assert cached is not None
    assert cached.get('has_detection') is True
    assert cached.get('result', {}).get('detections')


def test_interval_zero_runs_once_per_frame_on_dual_path():
    executor, yolo, ocr = _banner_graph(None, yolo_dets=[BOX], yolo_interval=0, ocr_interval=0)
    for call_count, timestamp in enumerate((1.0, 1.04), start=1):
        _run(executor, {'frame_timestamp': timestamp})
        assert yolo.call_count == ocr.call_count == call_count


def test_alert_fires_once_per_frame():
    executor, yolo, ocr = _banner_graph(None, yolo_dets=[BOX], ocr_dets=[OCR_DET], ocr_interval=0)
    _run(executor)

    assert len(executor.alert_calls) == 1


def test_yolo_interval_skip_gated_ocr_does_not_use_last_good():
    executor, yolo, ocr = _banner_graph('detected', yolo_dets=[BOX], yolo_interval=1, ocr_interval=0)
    executor.node_results_cache['ocr'] = {
        'has_detection': True,
        'result': {
            'detections': [dict(OCR_DET)],
            'metadata': {'ocr_checked': True, 'full_text': '旧字'},
        },
    }
    executor.node_last_exec_time['yolo'] = time.time()
    _run(executor)

    assert yolo.call_count == 0
    assert ocr.call_count == 0
    sentinel = _skip_cache(executor, 'ocr')
    assert sentinel.get('skipped') is True
    assert sentinel['result']['detections'] == []
    assert sentinel['result']['metadata'].get('reason_code') == 'upstream_not_executed'
    assert sentinel['result']['metadata'].get('full_text') != '旧字'


def test_yolo_interval_skip_count_eq_zero_does_not_fire_alert():
    yolo = _CountingAlgo(detections=[])
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'yolo': _algo_node('yolo', interval_seconds=1),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {'targetCount': 0, 'comparisonType': '=='},
        }),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'yolo'),
        _conn('yolo', 'cond'),
        _conn('cond', 'alert', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'yolo': yolo})
    executor.node_last_exec_time['yolo'] = time.time()
    _run(executor)

    assert yolo.call_count == 0
    assert executor.alert_calls == []
    assert 'cond' in executor.executed_nodes


def test_skip_sentinel_ocr_text_condition_never_passes():
    node = ConditionNodeData(
        node_id='cond',
        condition_kind='ocr_text',
        source_node_id='ocr',
        text_operator='contains',
        pattern_type='keywords',
        keywords=['安全'],
        keyword_logic='any',
    )
    upstream = {
        'ocr': {
            'detections': [],
            'metadata': {
                'execution_state': 'skipped',
                'reason_code': 'upstream_empty',
                'ocr_checked': False,
                'skipped': True,
            },
        }
    }
    passed, _, _ = WorkflowExecutor._evaluate_ocr_text_condition(node, upstream)
    assert passed is False

    node.text_operator = 'not_contains'
    passed, _, _ = WorkflowExecutor._evaluate_ocr_text_condition(node, upstream)
    assert passed is False


def test_time_schedule_blocked_gated_node_writes_no_skip_sentinel():
    executor, _yolo, ocr = _banner_graph('detected', yolo_dets=[])
    context = _frame_context(_time_schedule_blocked_nodes={'ocr'})
    executor._execute_level_node('ocr', context)

    assert ocr.call_count == 0
    assert 'ocr' not in executor.skipped_nodes
    assert 'ocr' not in executor.node_results_cache
    assert 'ocr' not in executor.execution_results


def test_ocr_text_condition_preserves_boxes_for_alert():
    ocr = _CountingAlgo(
        detections=[OCR_DET],
        metadata={'ocr_checked': True, 'full_text': '安全'},
    )
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'ocr': _algo_node('ocr'),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {
                'conditionKind': 'ocr_text',
                'sourceNodeId': 'ocr',
                'textOperator': 'contains',
                'patternType': 'keywords',
                'keywords': ['安全'],
                'keywordLogic': 'any',
            },
        }),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'ocr'),
        _conn('ocr', 'cond'),
        _conn('cond', 'alert', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'ocr': ocr})
    _run(executor)

    assert len(executor.alert_calls) == 1
    detections = executor.alert_calls[0]['detections']
    assert detections
    assert detections[0].get('text') == '安全'
    cond_cache = _skip_cache(executor, 'cond')
    assert cond_cache.get('result', {}).get('detections') == []
    assert executor.alert_calls[0]['result'].get('detections') != []


def test_ocr_text_condition_interval_does_not_double_route():
    ocr = _CountingAlgo(
        detections=[OCR_DET],
        metadata={'ocr_checked': True, 'full_text': '安全'},
    )
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'ocr': _algo_node('ocr', interval_seconds=1),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {
                'conditionKind': 'ocr_text',
                'sourceNodeId': 'ocr',
                'textOperator': 'contains',
                'patternType': 'keywords',
                'keywords': ['安全'],
                'keywordLogic': 'any',
            },
        }),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'ocr'),
        _conn('ocr', 'cond'),
        _conn('cond', 'alert', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'ocr': ocr})
    _run(executor)

    assert ocr.call_count == 1
    assert executor.condition_calls == ['cond']
    assert len(executor.alert_calls) == 1


def test_plugin_skip_rolls_back_last_exec_and_second_call_keeps_cache():
    ocr = _CountingAlgo(skip=True)
    nodes = {
        'ocr': _algo_node('ocr', interval_seconds=1),
    }
    executor = _stub_executor(nodes, [], {'ocr': ocr})
    executor.node_last_exec_time = {}
    context = _frame_context()

    first = executor._execute_node('ocr', context)
    assert ocr.call_count == 1
    assert 'ocr' not in executor.node_last_exec_time
    assert 'ocr' in executor.skipped_nodes
    assert 'ocr' not in executor.executed_nodes
    assert executor._is_skip_result('ocr', first)
    cached = executor.node_results_cache['ocr']
    assert cached is not None

    second = executor._execute_node('ocr', context)
    assert ocr.call_count == 1
    assert 'ocr' in executor.node_results_cache
    assert executor.node_results_cache['ocr'].get('skipped') or (
        (executor.node_results_cache['ocr'].get('result') or {}).get('metadata') or {}
    ).get('execution_state') == 'skipped'
    assert second is not executor.node_results_cache['ocr']


def test_skip_sentinel_appears_in_collected_results_without_failing():
    executor, _yolo, ocr = _banner_graph('detected', yolo_dets=[])
    context = _run(executor)

    final_result = executor._collect_execution_results(context)
    skip_nodes = [item for item in final_result['nodes'] if item.get('node_id') == 'ocr']
    assert skip_nodes
    skip_node = skip_nodes[0]
    assert skip_node['success'] is True
    assert skip_node['skipped'] is True
    assert skip_node['data']['execution_state'] == 'skipped'
    assert skip_node['data']['reason_code'] == 'upstream_empty'
    assert skip_node['data']['detection_count'] == 0
    assert final_result['success'] is True
    assert ocr.call_count == 0


def test_has_gated_incoming_is_opt_in():
    executor, _, _ = _banner_graph('detected')
    assert executor._has_gated_incoming('ocr') is True
    assert executor._has_gated_incoming('yolo') is False

    empty, _, _ = _banner_graph(None)
    assert empty._has_gated_incoming('ocr') is False


def test_plugin_skip_ocr_empty_edge_does_not_skip_condition():
    ocr = _CountingAlgo(skip=True)
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'ocr': _algo_node('ocr'),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {
                'conditionKind': 'ocr_text',
                'sourceNodeId': 'ocr',
                'textOperator': 'contains',
                'patternType': 'keywords',
                'keywords': ['安全'],
                'keywordLogic': 'any',
            },
        }),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'ocr'),
        _conn('ocr', 'cond'),
        _conn('cond', 'alert', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'ocr': ocr})
    context = _run(executor)

    assert ocr.call_count == 1
    assert 'ocr' in executor.skipped_nodes
    assert 'cond' in executor.executed_nodes
    assert 'cond' not in executor.skipped_nodes
    cached = _skip_cache(executor, 'cond')
    assert 'frame_nv12' not in cached
    assert 'log_collector' not in cached
    assert cached.get('node_id') == 'cond'
    assert cached.get('result', {}).get('detections') == []
    assert executor._is_skip_result('cond', context) is False
    assert executor.alert_calls == []


def test_plugin_skip_ocr_empty_edge_count_condition_stays_executed():
    ocr = _CountingAlgo(skip=True)
    nodes = {
        'source': SourceNodeData(node_id='source'),
        'ocr': _algo_node('ocr'),
        'cond': create_node_data({
            'id': 'cond',
            'type': 'condition',
            'data': {'targetCount': 0, 'comparisonType': '=='},
        }),
        'alert': AlertNodeData(node_id='alert'),
    }
    connections = [
        _conn('source', 'ocr'),
        _conn('ocr', 'cond'),
        _conn('cond', 'alert', 'true'),
    ]
    executor = _stub_executor(nodes, connections, {'ocr': ocr})
    _run(executor)

    assert 'ocr' in executor.skipped_nodes
    assert 'cond' in executor.executed_nodes
    assert 'cond' not in executor.skipped_nodes
    cached = _skip_cache(executor, 'cond')
    assert 'frame_nv12' not in cached
    assert cached.get('result', {}).get('detections') == []


def test_is_skip_result_ignores_live_context_payload():
    executor, _, _ = _banner_graph('detected')
    live_context = _frame_context()
    live_context['result'] = {
        'detections': [],
        'metadata': {'execution_state': 'skipped', 'ocr_checked': False},
    }
    live_context['has_detection'] = False
    assert executor._is_skip_result('ocr', live_context) is False

    wrapper = {
        'node_id': 'ocr',
        'skipped': False,
        'has_detection': False,
        'result': {
            'detections': [],
            'metadata': {'execution_state': 'skipped', 'ocr_checked': False},
        },
    }
    assert executor._is_skip_result('ocr', wrapper) is True
    wrapper['skipped'] = True
    wrapper.pop('node_id', None)
    assert executor._is_skip_result('ocr', wrapper) is True


def test_parallel_dual_path_process_runs_once():
    started = threading.Event()
    release = threading.Event()
    call_lock = threading.Lock()

    class _BlockingAlgo(_CountingAlgo):
        def process(self, frame, roi_regions, upstream_results=None):
            with call_lock:
                self.call_count += 1
            started.set()
            assert release.wait(timeout=2)
            return {
                'detections': [dict(BOX)],
                'metadata': {},
            }

    algo = _BlockingAlgo(detections=[BOX])
    nodes = {'ocr': _algo_node('ocr', interval_seconds=0)}
    executor = _stub_executor(nodes, [], {'ocr': algo})
    results = [None, None]
    barrier = threading.Barrier(2)

    def _run_node(index):
        barrier.wait()
        results[index] = executor._execute_node('ocr', _frame_context())

    threads = [
        threading.Thread(target=_run_node, args=(0,)),
        threading.Thread(target=_run_node, args=(1,)),
    ]
    for thread in threads:
        thread.start()
    assert started.wait(timeout=2)
    release.set()
    for thread in threads:
        thread.join(timeout=2)
        assert not thread.is_alive()

    assert algo.call_count == 1
    assert 'ocr' in executor.executed_nodes
    assert results[0] is not None and results[1] is not None
    assert results[0].get('has_detection') is True
    assert results[1].get('has_detection') is True


def test_person_attributes_after_bytetrack_follows_upstream_samples_despite_node_interval(monkeypatch):
    from app.plugins.script_algorithm import ScriptAlgorithm

    class _MovingDetector:
        script_metadata = {}

        def __init__(self):
            self.frame_index = 0

        def process(self, frame, roi_regions, upstream_results=None):
            cx = 260 + self.frame_index * 20
            self.frame_index += 1
            return {
                'detections': [{
                    'box': [cx - 40, 100, cx + 40, 300],
                    'confidence': 0.9,
                    'label': 'person',
                    'label_name': 'person',
                }],
                'metadata': {},
            }

    roi = [{
        'name': 'right-half',
        'mode': 'post_filter',
        'polygon': [{'x': 0.5, 'y': 0.0}, {'x': 1.0, 'y': 0.0}, {'x': 1.0, 'y': 1.0}, {'x': 0.5, 'y': 1.0}],
    }]
    detector = _MovingDetector()
    tracker = ScriptAlgorithm({
        'id': 2,
        'name': 'bytetrack',
        'script_path': 'templates/object_tracker.py',
        'backend': 'bytetrack',
        'event': 'region_cross',
        'cross_mode': 'enter',
        'source_id': 1,
    })
    person_attrs = ScriptAlgorithm({
        'id': 3,
        'name': 'person_attributes',
        'script_path': 'templates/person_attributes.py',
        'person_labels': 'person',
        'source_id': 1,
    })
    monkeypatch.setattr(person_attrs.script_module, 'create_attribute_backend', lambda _spec: None)

    nodes = {
        'source': SourceNodeData(node_id='source'),
        'yolo': _algo_node('yolo', interval_seconds=0.1),
        'tracker': _algo_node('tracker', interval_seconds=0.1),
        # Existing workflows saved person_attributes with the 1s default interval.
        'person_attrs': _algo_node('person_attrs', interval_seconds=1.0),
        'alert': AlertNodeData(node_id='alert'),
    }
    executor = _stub_executor(
        nodes,
        [
            _conn('source', 'yolo'),
            _conn('yolo', 'tracker'),
            _conn('tracker', 'person_attrs'),
            _conn('person_attrs', 'alert'),
        ],
        {'yolo': detector, 'tracker': tracker, 'person_attrs': person_attrs},
    )
    executor.algorithm_configs['tracker']['region_cross_rois'] = roi

    frame_rgb = np.zeros((480, 640, 3), dtype=np.uint8)
    try:
        for step in range(8):
            ts = 100.0 + step * 0.1
            _run(executor, {
                'frame_nv12': frame_rgb,
                'frame': frame_rgb,
                'frame_rgb': frame_rgb,
                '_replay_timestamp': ts,
                'frame_timestamp': ts,
            })

        triggered = [call for call in executor.alert_calls if call['has_detection']]
        assert len(triggered) == 1
        assert triggered[0]['detections'][0]['track_id'] == 1
        assert 'person' in triggered[0]['detections'][0]['attributes']

        # When upstream YOLO skips its interval, tracker & person_attrs still skip cleanly.
        before_alerts = len(executor.alert_calls)
        nodes['yolo'].interval_seconds = 10.0
        _run(executor, {
            'frame_nv12': frame_rgb,
            'frame': frame_rgb,
            'frame_rgb': frame_rgb,
            '_replay_timestamp': 101.0,
            'frame_timestamp': 101.0,
        })
        assert 'tracker' in executor.skipped_nodes
        assert 'person_attrs' in executor.skipped_nodes
        assert len(executor.alert_calls) == before_alerts
    finally:
        tracker.cleanup()
        person_attrs.cleanup()
