from collections import defaultdict
from datetime import datetime, timedelta
import json
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
import numpy as np
from peewee import SqliteDatabase
import pytest

from app.core import workflow_executor
from app.core.database_models import (
    Algorithm,
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    PeopleFlowVisitorWorkflowDaily,
    SystemSetting,
    User,
    VideoSource,
    Workflow,
)
from app.core.people_counting import (
    PeopleCrossingWriter,
    backfill_hourly_crossings,
    cleanup_expired_crossings,
    extract_crossing_crop,
    persist_crossings,
    save_crossing_crop,
    summarize_crossings,
    validate_workflow_people_counting,
)
from app.core.workflow_executor import WorkflowExecutor
from app.core.workflow_types import create_node_data
from app.core.workflow_validation import validate_workflow_tracker_geometry
from app.user_scripts.common.counting_gates import apply_line_count, line_settings
from app.user_scripts.common.track_events import apply_event, init_event_state
from app.user_scripts.templates import object_tracker
from app.web.api.auth import generate_token
from app.web.api import people_flow
from app.web.api.workflows import register_workflows_api


GATE = {'gate_id': 'main', 'name': '入口', 'start': [0.2, 0.5], 'end': [0.8, 0.5]}
CONFIG = {'event': 'line_count', 'counting_gates': [GATE], 'line_buffer_px': 5}


def detection(x, y, track_id=1, label='person'):
    return {'box': [x - 4, y - 20, x + 4, y], 'track_id': track_id, 'label': label, 'confidence': 0.9}


@pytest.mark.parametrize(('points', 'directions'), [
    ([(50, 35), (50, 65), (50, 35)], ['in', 'out']),
    ([(50, 65)], []),
    ([(50, 35), (50, 51), (50, 49), (50, 51), (50, 47)], []),
    ([(50, 35), (50, 50), (50, 35)], []),
    ([(50, 35), (50, 50), (50, 65)], ['in']),
    ([(50, 35), (90, 45), (90, 55), (50, 65)], []),
    ([(50, 35), (50, 52), (90, 48), (90, 58), (50, 70)], []),
])
def test_line_geometry(points, directions):
    state = {'tracks': {}}
    emitted = []
    for timestamp, (x, y) in enumerate(points):
        emitted.extend(apply_line_count(
            [detection(x, y)], state=state, settings=line_settings(CONFIG),
            timestamp=timestamp, width=100, height=100,
        ))
    assert [det['attributes']['direction'] for det in emitted] == directions


def test_multiple_gates_people_and_duplicate_ids():
    second = {**GATE, 'gate_id': 'other', 'start': [0.2, 0.65], 'end': [0.8, 0.65]}
    settings = line_settings({**CONFIG, 'counting_gates': [GATE, second]})
    state = {'tracks': {}}
    first = [detection(40, 30, 1), detection(60, 30, 2)]
    second_sample = [detection(40, 80, 1), detection(60, 80, 2)]
    assert not apply_line_count(first, state=state, settings=settings, timestamp=0, width=100, height=100)
    events = apply_line_count(
        second_sample + second_sample, state=state, settings=settings, timestamp=1, width=100, height=100,
    )
    assert {(det['track_id'], det['attributes']['gate_id']) for det in events} == {
        (1, 'main'), (1, 'other'), (2, 'main'), (2, 'other'),
    }
    assert len({det['attributes']['event_id'] for det in events}) == 4


def test_counting_adapter_handles_discontinuities_and_real_empty_frames():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    state = object_tracker.init(CONFIG)

    def sample(ts, detections):
        return object_tracker.process(
            frame, CONFIG, state=state, frame_timestamp=ts,
            upstream_results={'detector': {'detections': detections}},
        )

    assert state['backend'] == 'bytetrack'
    assert not sample(0, [detection(50, 35), detection(60, 35, 2, 'car')])['detections']
    assert sample(0, [detection(50, 65)])['metadata']['reason'] == 'duplicate_sample'
    assert sample(1, [])['metadata']['track_count'] == 0
    events = sample(2, [detection(50, 65), detection(60, 65, 2, 'car')])['metadata']['crossing_events']
    assert len(events) == 1
    assert events[0]['direction'] == 'in'
    assert not sample(6, [detection(50, 35)])['detections']
    assert not sample(1, [detection(50, 65)])['detections']
    assert sample(2, [detection(50, 35)])['metadata']['crossing_events'][0]['direction'] == 'out'


@pytest.mark.parametrize('backend', ['iou', 'bytetrack', 'botsort_reid'])
@pytest.mark.parametrize('counting_labels', ['', '  ', None, [], '[]'])
def test_empty_counting_labels_count_every_class(monkeypatch, backend, counting_labels):
    monkeypatch.setattr(object_tracker, '_init_reid_backend', lambda _config: (None, None, None, None))
    config = {**CONFIG, 'backend': backend, 'counting_labels': counting_labels}
    state = object_tracker.init(config)
    frame = np.zeros((100, 100, 3), dtype=np.uint8)

    def sample(timestamp, y):
        detections = [
            {'box': [x - 6, y - 40, x + 6, y], 'label': label, 'confidence': 0.9}
            for x, label in [(35, 'person'), (65, 'car')]
        ]
        return object_tracker.process(
            frame, config, state=state, frame_timestamp=timestamp,
            upstream_results={'detector': {'detections': detections}},
        )

    assert not sample(1, 44)['detections']
    result = sample(2, 56)
    assert result['metadata']['event_count'] == 2
    assert {det['label'] for det in result['detections']} == {'person', 'car'}


def test_bytetrack_counts_a_crossing_confirmed_by_a_low_score_detection():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    config = {**CONFIG, 'label_filter': 'car'}
    state = object_tracker.init(config)
    for timestamp, y, score in [(0, 44, 0.9), (1, 56, 0.2)]:
        result = object_tracker.process(
            frame, config, state=state, frame_timestamp=timestamp,
            upstream_results={'detector': {
                'detections': [{'box': [40, y - 40, 60, y], 'label': 'person', 'confidence': score}],
            }},
        )
    assert [event['direction'] for event in result['metadata']['crossing_events']] == ['in']


def test_cut_preserves_reid_identity_without_bridging_crossing(monkeypatch):
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    tracker = Mock()
    tracker.update.side_effect = [
        [Mock(to_detection=Mock(return_value=detection(50, 35)))],
        [Mock(to_detection=Mock(return_value=detection(50, 65)))],
    ]
    monkeypatch.setattr(object_tracker, 'create_tracker', lambda *_args, **_kwargs: tracker)
    tracker.backend = 'botsort_reid'
    motion = iter([((0, 0), False), ((0, 0), True)])
    monkeypatch.setattr(object_tracker, '_estimate_camera_motion', lambda *_args: next(motion))
    config = {**CONFIG, 'backend': 'botsort_reid', 'camera_motion_compensation': True}
    state = object_tracker.init(config)
    for timestamp in (1, 2):
        result = object_tracker.process(
            frame, config, state=state, frame_timestamp=timestamp,
            upstream_results={'detector': {'detections': [detection(50, 35)]}},
        )
        assert not result['detections']
    tracker.handle_scene_cut.assert_called_once_with(2)


def test_legacy_region_exit_keeps_roi_and_expires_before_matching():
    config = {'event': 'region_cross', 'cross_mode': 'exit', 'disappear_seconds': 3}
    kwargs = {
        'state': init_event_state(config), 'config': config,
        'roi_regions': [{'name': 'zone', 'polygon': [[20, 0], [80, 0], [80, 60], [20, 60]]}],
        'frame_width': 100, 'frame_height': 100,
    }
    assert not apply_event([detection(50, 35)], timestamp=0, **kwargs)[0]
    assert apply_event([detection(10, 35)], timestamp=1, **kwargs)[0][0]['attributes']['roi_name'] == 'zone'
    assert not apply_event([detection(50, 35)], timestamp=2, **kwargs)[0]
    assert not apply_event([detection(10, 35)], timestamp=6, **kwargs)[0]


@pytest.mark.parametrize('gates', [
    [], [GATE, GATE], [{**GATE, 'start': [0.2, 0.5], 'end': [0.2, 0.5]}],
    [{**GATE, 'end': [1.1, 0.5]}],
])
def test_workflow_validates_geometry(gates):
    with pytest.raises(ValueError):
        line_settings({**CONFIG, 'counting_gates': gates})


def test_workflow_requires_single_ungated_input():
    graph = {
        'nodes': [
            {'id': 'detector', 'type': 'algorithm'},
            {'id': 'counter', 'type': 'algorithm', 'config': CONFIG},
        ],
        'connections': [{'from': 'detector', 'to': 'counter'}],
    }
    assert validate_workflow_people_counting(graph) == (True, None)
    graph['connections'][0]['condition'] = 'detected'
    assert validate_workflow_people_counting(graph)[0] is False


def test_workflow_validates_counting_alert_directions():
    counter = {**CONFIG}
    graph = {
        'nodes': [
            {'id': 'detector', 'type': 'algorithm'},
            {'id': 'counter', 'type': 'algorithm', 'config': counter},
        ],
        'connections': [{'from': 'detector', 'to': 'counter'}],
    }
    for directions in ([], ['in'], ['out'], ['in', 'out']):
        counter['counting_alert_directions'] = directions
        assert validate_workflow_people_counting(graph) == (True, None)
    counter['counting_alert_directions'] = ['unknown']
    assert validate_workflow_people_counting(graph)[0] is False


@pytest.mark.parametrize(('algorithm_event', 'old_node_event'), [
    ('region_cross', 'stay'),
    ('line_count', 'region_cross'),
    ('none', 'line_count'),
    ('region_cross', 'line_count'),
])
def test_workflow_uses_algorithm_event_and_node_gate_geometry(monkeypatch, algorithm_event, old_node_event):
    keeps_legacy_counting = old_node_event == 'line_count'
    effective_event = old_node_event if keeps_legacy_counting else algorithm_event
    tracker_roi = {
        'name': 'Tracker ROI', 'mode': 'post_filter',
        'polygon': [{'x': 0.2, 'y': 0.2}, {'x': 0.8, 'y': 0.2}, {'x': 0.5, 'y': 0.8}],
    }
    upstream_roi = {**tracker_roi, 'name': 'Upstream ROI'}
    database = SqliteDatabase(':memory:')
    with database.bind_ctx([Algorithm, User]), database.connection_context():
        database.create_tables([Algorithm, User])
        tracker = Algorithm.create(
            name='Tracker', script_path='templates/object_tracker.py',
            script_config=json.dumps({
                'event': algorithm_event, 'cross_mode': 'enter', 'line_buffer_px': 12,
                'counting_gates': [{**GATE, 'gate_id': 'shared'}],
            }),
        )
        counter_input = {'from': 'detect', 'to': 'counter'}
        graph = {
            'nodes': [
                {'id': 'roi', 'type': 'roi_draw', 'data': {'roiRegions': [upstream_roi]}},
                {'id': 'detect', 'type': 'algorithm'},
                {'id': 'counter', 'type': 'algorithm', 'dataId': tracker.id, 'config': {
                    'event': old_node_event, 'cross_mode': 'exit', 'line_buffer_px': 5, 'counting_gates': [GATE],
                    'counting_alert_directions': ['out'],
                    'region_cross_rois': [tracker_roi],
                }},
            ],
            'connections': [{'from': 'roi', 'to': 'detect'}, counter_input],
        }
        assert validate_workflow_tracker_geometry(graph) == (True, None)
        counter_input['condition'] = 'detected'
        assert validate_workflow_tracker_geometry(graph)[0] is (effective_event != 'line_count')
        counter_input.pop('condition')

        executor = count_executor()
        executor.workflow = SimpleNamespace(name='People counting')
        executor.workflow_data = graph
        executor.nodes = {node['id']: create_node_data(node) for node in graph['nodes']}
        executor.connections = graph['connections']
        del executor._find_upstream_roi
        executor.algorithms = {}
        executor.algorithm_roi_configs = {}
        executor.algorithm_datamap = {}
        executor.algorithm_configs = {}
        executor.counting_inputs = {}
        script_factory = Mock()
        monkeypatch.setattr(workflow_executor, 'ScriptAlgorithm', script_factory)

        executor._load_algorithms()

        effective = script_factory.call_args.args[0]
        assert effective['event'] == effective_event
        assert effective['cross_mode'] == ('exit' if keeps_legacy_counting else 'enter')
        assert effective['line_buffer_px'] == (5 if keeps_legacy_counting else 12)
        assert effective['counting_gates'] == [GATE]
        assert executor.counting_inputs == ({'counter': 'detect'} if effective_event == 'line_count' else {})
        if effective_event == 'line_count':
            assert executor.algorithm_configs['counter']['counting_alert_directions'] == {'out'}
        assert executor._find_execution_roi('detect') == [upstream_roi]
        active_roi = tracker_roi if effective_event == 'region_cross' else upstream_roi
        assert executor._find_execution_roi('counter') == [active_roi]

        tracker_node_config = graph['nodes'][-1]['config']
        if keeps_legacy_counting:
            tracker_node_config.pop('event')
            executor.counting_inputs.clear()
            executor._load_algorithms()
            adopted = script_factory.call_args.args[0]
            assert adopted['event'] == algorithm_event
            assert adopted['line_buffer_px'] == 12
            assert adopted['counting_gates'] == [GATE]
            assert not executor.counting_inputs

        tracker_node_config['region_cross_rois'] = [{**tracker_roi, 'polygon': []}]
        assert not validate_workflow_tracker_geometry(graph)[0]

        if effective_event == 'region_cross':
            executor._process_algorithm = Mock(return_value=None)
            frame = np.zeros((100, 100, 3), dtype=np.uint8)
            executor._handle_algorithm_node('counter', {'frame_nv12': frame, 'frame_timestamp': 1})
            assert executor._process_algorithm.call_args.args[3] == [tracker_roi]
            tracker_node_config['region_cross_rois'] = []
            executor._load_algorithms()
            assert executor._find_execution_roi('counter') == []
            tracker_node_config.pop('region_cross_rois')
            executor._load_algorithms()
            assert executor._find_execution_roi('counter') == [upstream_roi]


def test_counting_waits_for_lines_after_algorithm_mode_is_enabled():
    config = {'event': 'line_count', 'disappear_seconds': None}
    result = object_tracker.process(
        np.zeros((100, 100, 3), dtype=np.uint8), config,
        state=object_tracker.init(config), frame_timestamp=1,
        upstream_results={'detect': {'detections': [detection(50, 60)]}},
    )
    assert result['detections'] == []
    assert result['metadata']['reason_code'] == 'counting_gates_missing'


def count_executor():
    executor = WorkflowExecutor.__new__(WorkflowExecutor)
    executor._state_lock = Lock()
    executor.workflow_id = 1
    executor.video_source = SimpleNamespace(id=2)
    executor.counting_inputs = {'counter': 'detect'}
    executor.counting_skipped_samples = defaultdict(int)
    executor._crossing_writer = None
    executor.executed_nodes = ['detect']
    executor.node_results_cache = {}
    executor.algorithm_configs = {}
    executor._latest_algorithm_results = {}
    executor.test_mode = False
    executor._find_upstream_roi = Mock(return_value=None)
    executor._append_detection_result_jsonl = Mock()
    return executor


@pytest.mark.parametrize('metadata', [
    {'sample_status': 'failed'}, {'sample_status': 'skipped'},
    {'execution_state': 'skipped'}, {'error': 'runtime_unavailable'},
])
def test_count_sampling_ignores_unsuccessful_results(metadata):
    executor = count_executor()
    executor.node_results_cache['detect'] = {
        '_sample_frame_timestamp': 1, 'result': {'detections': [], 'metadata': metadata},
    }
    assert executor._counting_upstream('detect', 1) is None


def test_count_sampling_distinguishes_stale_and_empty():
    executor = count_executor()
    executor.node_results_cache['detect'] = {'_sample_frame_timestamp': 1, 'result': {'detections': []}}
    assert executor._counting_upstream('detect', 2) is None
    assert executor._counting_upstream('detect', 1) == {'detect': {'detections': []}}
    executor.executed_nodes.clear()
    assert executor._counting_upstream('detect', 1) is None


def test_counting_replay_schedules_by_media_time():
    executor = count_executor()
    executor.node_last_exec_time = {}
    executor._get_node_interval = Mock(return_value=0.5)
    assert executor._should_execute_node('detect', 0)
    assert not executor._should_execute_node('detect', 0.25)
    assert executor._should_execute_node('detect', 0.5)
    assert executor._should_execute_node('counter', 0.5)


def event(event_id, time=1.0, direction='in', name='入口'):
    return {
        'event_id': event_id, 'occurred_at': time, 'direction': direction,
        'tracking_session_id': 'session', 'track_id': 1, 'gate_id': 'main', 'gate_name': name,
    }


def test_async_commit_retries_in_background_without_blocking_tracker(monkeypatch):
    executor = count_executor()
    first_crossing = event('1', time=1.0)
    second_crossing = event('2', time=2.0)
    first_result = {
        'has_detection': True,
        'result': {
            'detections': [{'attributes': {'event_id': '1'}}],
            'metadata': {'event': 'line_count', 'crossing_events': [first_crossing]},
        },
    }
    second_result = {
        'has_detection': True,
        'result': {
            'detections': [{'attributes': {'event_id': '2'}}],
            'metadata': {'event': 'line_count', 'crossing_events': [second_crossing]},
        },
    }
    executor._process_algorithm = Mock(side_effect=[first_result, second_result])
    persisted_batches = []
    attempts = {'count': 0}

    def flaky_persist(workflow_id, source_id, node_id, events):
        attempts['count'] += 1
        if attempts['count'] == 1:
            raise RuntimeError('database offline')
        persisted_batches.append((workflow_id, source_id, node_id, list(events)))
        return len(events)

    monkeypatch.setattr(workflow_executor, 'persist_crossings', flaky_persist)
    executor._crossing_writer = PeopleCrossingWriter(
        executor.workflow_id,
        executor.video_source.id,
        flush_interval=0.01,
        backoff_seconds=(0.01, 0.02),
        writer_fn=lambda wf, src, nid, evs: workflow_executor.persist_crossings(wf, src, nid, evs),
    )
    try:
        executor.node_results_cache['detect'] = {'_sample_frame_timestamp': 1, 'result': {'detections': []}}
        out1 = executor._handle_algorithm_node('counter', {'frame_nv12': object(), 'frame_timestamp': 1, 'frame_monotonic': 10.0})
        assert out1 is not None
        assert 'counter' in executor.node_results_cache
        # Tracker continues advancing on frame 2 even while DB retry is in progress.
        executor.node_results_cache['detect']['_sample_frame_timestamp'] = 2
        out2 = executor._handle_algorithm_node('counter', {'frame_nv12': object(), 'frame_timestamp': 2, 'frame_monotonic': 11.0})
        assert out2 is not None
        assert executor._process_algorithm.call_count == 2
        assert executor._crossing_writer.flush(timeout=2.0) is True
        stats = executor._crossing_writer.stats()
        assert stats['failed_batches'] >= 1
        assert stats['persisted_events'] == 2
        persisted_ids = {ev['event_id'] for _, _, _, batch in persisted_batches for ev in batch}
        assert persisted_ids == {'1', '2'}

        before_calls = attempts['count']
        executor.test_mode = True
        executor._commit_counting_result('counter', first_result)
        assert attempts['count'] == before_calls
    finally:
        assert executor._crossing_writer.stop(timeout=2.0) is True


def test_persistent_rollup_reopens_and_enforces_workflow_access(tmp_path):
    path = tmp_path / 'counts.db'
    models = [User, VideoSource, Workflow, Algorithm, PeopleCrossingEvent]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        visitor = User.create(username='visitor', role='user', password_hash='unused', created_at=now)
        source = VideoSource.create(id=7, name='Entrance', source_code='entrance', source_url='file:///unused.mp4')
        tracker = Algorithm.create(name='Tracker', script_path='templates/object_tracker.py', script_config='{"event":"none"}')
        workflow = Workflow.create(
            name='counting', video_source=source, created_by=owner.username, created_at=now, updated_at=now,
            workflow_data=json.dumps({'nodes': [{
                'id': 'counter', 'type': 'algorithm', 'dataId': tracker.id,
                'config': {**CONFIG, 'counting_gates': [GATE, {**GATE, 'gate_id': 'rear', 'name': '后门'}]},
            }]}),
        )
        persist_crossings(workflow.id, 7, 'counter', [event('a'), event('b', 2, 'out', '前门')])
        persist_crossings(workflow.id, 7, 'counter', [event('a'), event('c', 3)])
        persist_crossings(workflow.id, 8, 'counter', [event('d', 2)])
    reopened = SqliteDatabase(path)
    with reopened.bind_ctx(models), reopened.connection_context():
        app = Flask(__name__)
        register_workflows_api(app)
        client = app.test_client()
        path = f'/api/workflows/{workflow.id}/people-counts'
        owner_headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        visitor_headers = {'Authorization': f'Bearer {generate_token(visitor.id, visitor.username, visitor.role)}'}
        params = {'start': 1, 'end': 3, 'node_id': 'counter', 'source_id': 7}
        assert client.get(path, query_string=params).status_code == 401
        assert client.get(path, query_string=params, headers=visitor_headers).status_code == 403
        response = client.get(path, query_string=params, headers=owner_headers)
        assert response.status_code == 200
        assert response.json['gates'] == [{
            'source_id': 7, 'gate_id': 'main', 'gate_name': '前门', 'in_count': 1, 'out_count': 1,
        }, {
            'source_id': 7, 'gate_id': 'rear', 'gate_name': '后门', 'in_count': 0, 'out_count': 0,
        }]
        assert client.get(path, query_string={**params, 'end': 'NaN'}, headers=owner_headers).status_code == 400


@pytest.mark.parametrize('with_rollups', [True, False])
def test_people_flow_combines_selected_workflows_and_compares_matching_hours(monkeypatch, with_rollups):
    models = [User, VideoSource, Workflow, Algorithm, PeopleCrossingEvent]
    if with_rollups:
        models.append(PeopleCrossingHourly)
    database = SqliteDatabase(':memory:')
    report_day = datetime(2026, 11, 20, tzinfo=people_flow.REPORT_TIMEZONE)
    report_now = report_day + timedelta(hours=10, minutes=30)
    timestamp = int(report_day.timestamp())
    week_start = timestamp - 7 * 86400

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return report_now.astimezone(tz)

    monkeypatch.setattr(people_flow, 'datetime', FixedDatetime)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=report_day)
        source = VideoSource.create(name='入口相机', source_code='entry', source_url='file:///unused.mp4', created_by=owner.username)
        common = {'created_at': report_day, 'updated_at': report_day, 'created_by': owner.username, 'video_source': source}
        north = Workflow.create(name='北门', **common)
        south = Workflow.create(name='南门', **common)
        tracker = Algorithm.create(name='Tracker', script_path='templates/object_tracker.py', script_config='{"event":"line_count"}')
        configured = Workflow.create(name='已配置', **common, workflow_data=json.dumps({'nodes': [{
            'id': 'counter', 'type': 'algorithm', 'dataId': tracker.id, 'config': {'counting_gates': [GATE]},
        }]}))
        ignored = Workflow.create(name='其他', **common)
        hidden = Workflow.create(name='无权访问', **{**common, 'created_by': 'another'})
        persist_crossings(north.id, source.id, 'counter', [
            event('north-1', timestamp + 9 * 3600, name='旧名称'),
            event('north-2', timestamp + 10 * 3600 + 60, name='北门入口'),
            event('north-future', timestamp + 10 * 3600 + 1860),
            event('prior-1', timestamp - 86400 + 10 * 3600 + 600, 'out'),
            event('prior-late', timestamp - 86400 + 10 * 3600 + 1860),
            event('week-full', week_start + 9 * 3600),
            event('week-partial-in', week_start + 10 * 3600 + 600),
            event('week-partial-out', week_start + 10 * 3600 + 1200, 'out'),
            event('week-at-end', week_start + 10 * 3600 + 1800, 'out'),
            event('week-evening', week_start + 22 * 3600),
        ])
        persist_crossings(south.id, source.id, 'counter', [event('south-1', timestamp + 9 * 3600, 'out', '南门入口')])
        persist_crossings(hidden.id, source.id, 'counter', [
            event('hidden-1', timestamp + 9 * 3600),
            event('hidden-week', week_start + 9 * 3600),
        ])
        if with_rollups:
            PeopleCrossingEvent.delete().where(PeopleCrossingEvent.event_id.in_(['north-1', 'week-full'])).execute()

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        visible = client.get('/api/people-flow/workflows', headers=headers).json['workflows']
        assert {workflow['id'] for workflow in visible} == {north.id, south.id, configured.id}
        assert ignored.id not in {workflow['id'] for workflow in visible}
        assert all(workflow['source'] == {'id': source.id, 'name': source.name, 'source_code': source.source_code} for workflow in visible)

        path = '/api/people-flow/summary'
        params = {'date': report_day.date().isoformat(), 'workflow_id': [north.id, south.id, north.id]}
        assert client.get(path, query_string=params).status_code == 401
        assert client.get(path, query_string={**params, 'workflow_id': [north.id, hidden.id]}, headers=headers).status_code == 403
        assert client.get(path, query_string={**params, 'date': 'invalid'}, headers=headers).status_code == 400
        response = client.get(path, query_string=params, headers=headers)
        assert response.status_code == 200
        assert response.json['day_start'] == timestamp
        assert response.json['previous'] == {'in_count': 0, 'out_count': 1}
        assert response.json['previous_week'] == {'in_count': 2, 'out_count': 1}
        assert response.json['hours'] == [
            {'start': timestamp - 86400 + 10 * 3600, 'in_count': 1, 'out_count': 1},
            {'start': timestamp + 9 * 3600, 'in_count': 1, 'out_count': 1},
            {'start': timestamp + 10 * 3600, 'in_count': 1, 'out_count': 0},
        ]
        assert [(gate['workflow_id'], gate['gate_name'], gate['in_count'], gate['out_count']) for gate in response.json['gates']] == [
            (north.id, '北门入口', 2, 0), (south.id, '南门入口', 0, 1),
        ]
        if with_rollups:
            PeopleCrossingEvent.delete().where(PeopleCrossingEvent.event_id == 'week-partial-in').execute()
            assert client.get(path, query_string=params, headers=headers).json['previous_week'] is None

        report_now += timedelta(days=1)
        historical = client.get(path, query_string=params, headers=headers)
        assert historical.json['previous_week'] == {'in_count': 3, 'out_count': 2}


@pytest.mark.parametrize('with_rollups', [True, False])
def test_people_flow_peak_preserves_earlier_within_hour_high(monkeypatch, with_rollups):
    models = [User, SystemSetting, VideoSource, Workflow, PeopleCrossingEvent]
    if with_rollups:
        models.append(PeopleCrossingHourly)
    database = SqliteDatabase(':memory:')
    report_day = datetime(2026, 11, 20, tzinfo=people_flow.REPORT_TIMEZONE)
    report_now = report_day + timedelta(hours=9, minutes=12)
    nine = int(report_day.timestamp()) + 9 * 3600
    ten = nine + 3600

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return report_now.astimezone(tz)

    monkeypatch.setattr(people_flow, 'datetime', FixedDatetime)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=report_day)
        common = {'created_at': report_day, 'updated_at': report_day, 'created_by': owner.username}
        north = Workflow.create(name='北门', **common)
        south = Workflow.create(name='南门', **common)
        persist_crossings(north.id, 1, 'counter', [
            event('north-before', nine - 600),
            event('north-in', nine + 300),
            event('north-simultaneous-in', nine + 600),
            event('north-out', nine + 1200, 'out'),
            event('north-at-cutoff', ten + 1800),
        ])
        persist_crossings(south.id, 2, 'counter', [
            event('south-in', nine + 300),
            event('south-simultaneous-out', nine + 600, 'out'),
            event('south-out', nine + 1200, 'out'),
            event('south-later-in', ten + 180),
            event('south-at-cutoff', ten + 1800),
        ])

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        params = {'date': report_day.date().isoformat(), 'workflow_id': [north.id, south.id]}

        peak = {'count': 3, 'hour_start': nine, 'details_incomplete': False}
        early = client.get('/api/people-flow/summary', query_string=params, headers=headers).json
        assert early['peak_occupancy'] == peak
        report_now = report_day + timedelta(hours=10, minutes=30)
        later = client.get('/api/people-flow/summary', query_string=params, headers=headers).json
        assert later['peak_occupancy'] == peak
        assert sum(hour['in_count'] - hour['out_count'] for hour in later['hours']) == 2

        if with_rollups:
            PeopleCrossingEvent.delete().where(PeopleCrossingEvent.event_id == 'north-in').execute()
            with_missing_details = client.get('/api/people-flow/summary', query_string=params, headers=headers).json
            assert with_missing_details['peak_occupancy'] == {
                'count': 2, 'hour_start': ten, 'details_incomplete': True,
            }


@pytest.mark.parametrize('with_rollups', [True, False])
def test_people_flow_trend_uses_calendar_intervals_and_live_cutoff(monkeypatch, with_rollups):
    models = [User, VideoSource, Workflow, PeopleCrossingEvent, PeopleFlowVisitorWorkflowDaily]
    if with_rollups:
        models.append(PeopleCrossingHourly)
    database = SqliteDatabase(':memory:')
    timezone = people_flow.REPORT_TIMEZONE

    def timestamp(month, day, hour=0, minute=0):
        return datetime(2028, month, day, hour, minute, tzinfo=timezone).timestamp()

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2028, 2, 29, 10, 30, tzinfo=timezone).astimezone(tz)

    monkeypatch.setattr(people_flow, 'datetime', FixedDatetime)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        now = FixedDatetime.now(timezone)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        source = VideoSource.create(name='入口相机', source_code='entry', source_url='file:///unused.mp4')
        workflow_fields = {'video_source': source, 'created_at': now, 'updated_at': now}
        north = Workflow.create(name='北门', created_by=owner.username, **workflow_fields)
        south = Workflow.create(name='南门', created_by=owner.username, **workflow_fields)
        hidden = Workflow.create(name='其他编排', created_by='another', **workflow_fields)
        persist_crossings(north.id, source.id, 'counter', [
            {**event('jan-entry', timestamp(1, 15, 9)), 'visitor_id': 'jan-visitor'},
            event('sunday-exit', timestamp(2, 27, 17), 'out'),
            {**event('monday-north', timestamp(2, 28, 9)), 'visitor_id': 'entry-visitor'},
            event('monday-exit', timestamp(2, 28, 12), 'out'),
            {**event('today-first', timestamp(2, 29, 9)), 'visitor_id': 'entry-visitor'},
            {**event('today-partial', timestamp(2, 29, 10, 15)), 'visitor_id': 'entry-visitor'},
            event('today-cutoff', timestamp(2, 29, 10, 30), 'out'),
        ])
        persist_crossings(south.id, source.id, 'counter', [
            {**event('monday-south', timestamp(2, 28, 10)), 'visitor_id': 'entry-visitor'},
        ])
        persist_crossings(hidden.id, source.id, 'counter', [event('hidden-today', timestamp(2, 29, 10))])
        if with_rollups:
            PeopleCrossingEvent.delete().where(PeopleCrossingEvent.event_id == 'jan-entry').execute()
        PeopleFlowVisitorWorkflowDaily.create(
            day_start=timestamp(1, 15), workflow=north.id, visitor_id='jan-visitor',
            first_in_at=timestamp(1, 15, 9), in_count=1,
        )
        PeopleFlowVisitorWorkflowDaily.create(
            day_start=timestamp(2, 28), workflow=south.id, visitor_id='entry-visitor',
            first_in_at=timestamp(2, 28, 10), in_count=1,
        )

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        path = '/api/people-flow/trend'
        params = {'date': '2028-02-29', 'workflow_id': [north.id, south.id], 'include_unique': 'true'}
        assert client.get(path, query_string={**params, 'period': 'week'}).status_code == 401
        assert client.get(path, query_string={**params, 'period': 'week', 'workflow_id': [hidden.id]}, headers=headers).status_code == 403
        assert client.get(path, query_string={**params, 'period': 'invalid'}, headers=headers).status_code == 400

        week = client.get(path, query_string={**params, 'period': 'week'}, headers=headers).json
        assert week['live'] is True
        assert len(week['buckets']) == 7
        assert week['buckets'][0]['start'] == timestamp(2, 28)
        assert week['buckets'][0]['values'] == {'in_count': 2, 'out_count': 1, 'occupancy': 2, 'new_visitors': 1}
        assert week['buckets'][1]['values'] == {'in_count': 2, 'out_count': 0, 'occupancy': 2, 'new_visitors': 1}
        assert all(bucket['values'] is None for bucket in week['buckets'][2:])

        month = client.get(path, query_string={**params, 'period': 'month'}, headers=headers).json
        assert len(month['buckets']) == 29
        assert month['buckets'][0]['start'] == timestamp(2, 1)
        assert month['buckets'][-1]['end'] == timestamp(3, 1)
        assert month['buckets'][-1]['values'] == week['buckets'][1]['values']

        year = client.get(path, query_string={**params, 'period': 'year'}, headers=headers).json
        assert len(year['buckets']) == 12
        assert year['buckets'][0]['values'] == {'in_count': 1, 'out_count': 0, 'occupancy': 1, 'new_visitors': 1}
        assert year['buckets'][1]['values'] == {'in_count': 4, 'out_count': 2, 'occupancy': 2, 'new_visitors': 2}
        assert all(bucket['values'] is None for bucket in year['buckets'][2:])

        january = client.get(path, query_string={**params, 'period': 'month', 'date': '2028-01-15'}, headers=headers).json
        assert january['live'] is False
        assert len(january['buckets']) == 31
        assert all(bucket['values'] is not None for bucket in january['buckets'])


def test_custom_counting_labels_and_center_anchor():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    config = {
        **CONFIG,
        'counting_labels': ['head'],
        'anchor': 'center',
        'line_buffer_px': 5,
    }
    state = object_tracker.init(config)
    # Box bottom y2 stays below y=50 (at 60 and 80), while center y moves 40 -> 60 across y=50.
    first = object_tracker.process(
        frame, config, state=state, frame_timestamp=1.0, frame_monotonic=1.0,
        upstream_results={'detector': {'detections': [
            {'box': [40, 20, 60, 60], 'label': 'head', 'confidence': 0.9},
            {'box': [40, 20, 60, 60], 'label': 'person', 'confidence': 0.9},
        ]}},
    )
    assert not first['detections']
    second = object_tracker.process(
        frame, config, state=state, frame_timestamp=2.0, frame_monotonic=2.0,
        upstream_results={'detector': {'detections': [
            {'box': [40, 40, 60, 80], 'label': 'head', 'confidence': 0.9},
            {'box': [40, 40, 60, 80], 'label': 'person', 'confidence': 0.9},
        ]}},
    )
    events = second['metadata']['crossing_events']
    assert len(events) == 1
    assert events[0]['direction'] == 'in'
    assert events[0]['_frame_overlay'] == {
        'gate': ((0.2, 0.5), (0.8, 0.5)),
        'trajectory': [(0.5, 0.4), (0.5, 0.6)],
    }


def test_min_hits_replays_initial_history_so_early_crossing_is_not_missed():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    config = {**CONFIG, 'min_hits': 3, 'line_buffer_px': 5}
    state = object_tracker.init(config)
    # Crossing happens between frame 1 (y=35) and frame 2 (y=58), confirmed on frame 3 (y=68).
    emitted = []
    for ts, y in [(1.0, 35), (2.0, 58), (3.0, 68)]:
        res = object_tracker.process(
            frame, config, state=state, frame_timestamp=ts, frame_monotonic=ts,
            upstream_results={'detector': {'detections': [
                {'box': [42, y - 24, 58, y], 'label': 'person', 'confidence': 0.9},
            ]}},
        )
        emitted.extend(res['metadata']['crossing_events'])
    assert [ev['direction'] for ev in emitted] == ['in']
    assert emitted[0]['occurred_at'] == 3.0


def test_adaptive_buffer_step_jump_guard_and_reentry_cooldown():
    # Height-ratio buffer: box height=20, ratio=0.5 => buffer=10px (line at y=50, need y>=60 to confirm).
    cfg_buf = {**CONFIG, 'line_buffer_mode': 'height_ratio', 'line_buffer_ratio': 0.5}
    state = {'tracks': {}}
    settings = line_settings(cfg_buf)
    assert not apply_line_count([detection(50, 35)], state=state, settings=settings, timestamp=0, width=100, height=100)
    assert not apply_line_count([detection(50, 56)], state=state, settings=settings, timestamp=1, width=100, height=100)
    out = apply_line_count([detection(50, 62)], state=state, settings=settings, timestamp=2, width=100, height=100)
    assert [d['attributes']['direction'] for d in out] == ['in']

    # Step-jump guard: box height=20, max_step_height_ratio=2.0 => max step 40px; jump of 60px must not count.
    cfg_jump = {**CONFIG, 'max_step_height_ratio': 2.0}
    state_jump = {'tracks': {}}
    settings_jump = line_settings(cfg_jump)
    assert not apply_line_count([detection(50, 20)], state=state_jump, settings=settings_jump, timestamp=0, width=100, height=100)
    assert not apply_line_count([detection(50, 80)], state=state_jump, settings=settings_jump, timestamp=1, width=100, height=100)
    after_jump = apply_line_count([detection(50, 45)], state=state_jump, settings=settings_jump, timestamp=2, width=100, height=100)
    assert after_jump[0]['_frame_overlay']['trajectory'] == [(0.5, 0.8), (0.5, 0.45)]

    # Cooldown: reentry within 5s is ignored; after 5s counts again.
    cfg_cool = {**CONFIG, 'reentry_cooldown_seconds': 5.0}
    state_cool = {'tracks': {}}
    settings_cool = line_settings(cfg_cool)
    emitted = []
    for ts, y in [(0, 35), (1, 65), (2, 35), (4, 65), (6.5, 35)]:
        emitted.extend(apply_line_count(
            [detection(50, y)], state=state_cool, settings=settings_cool, timestamp=ts, width=100, height=100,
        ))
    assert [d['attributes']['direction'] for d in emitted] == ['in', 'out']


def test_monotonic_clock_prevents_ntp_wall_clock_rollback_reset():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    state = object_tracker.init(CONFIG)
    # Wall clock jumps backwards from 1700000100.0 to 1700000095.0, while monotonic advances 10.0 -> 10.5.
    res1 = object_tracker.process(
        frame, CONFIG, state=state, frame_timestamp=1700000100.0, frame_monotonic=10.0,
        upstream_results={'detector': {'detections': [detection(50, 35)]}},
    )
    assert not res1['detections']
    res2 = object_tracker.process(
        frame, CONFIG, state=state, frame_timestamp=1700000095.0, frame_monotonic=10.5,
        upstream_results={'detector': {'detections': [detection(50, 65)]}},
    )
    events = res2['metadata']['crossing_events']
    assert len(events) == 1
    assert events[0]['direction'] == 'in'
    assert events[0]['occurred_at'] == 1700000095.0


def test_hourly_rollup_idempotency_hybrid_summary_and_detail_retention(tmp_path):
    path = tmp_path / 'hourly.db'
    models = [User, VideoSource, Workflow, PeopleCrossingEvent, PeopleCrossingHourly]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        workflow = Workflow.create(name='counting', created_by=owner.username, created_at=now, updated_at=now)

        # Partial start hour [3500, 3600), full hour [3600, 7200), partial end hour [7200, 7300)
        batch1 = [
            event('e1', 3550.0, 'in', '旧门'),
            event('e2', 4000.0, 'in', '主门'),
            event('e3', 5000.0, 'out', '主门'),
        ]
        batch2 = [
            event('e2', 4000.0, 'in', '主门'),  # duplicate must NOT double-count hourly rollup
            event('e4', 7250.0, 'in', '新门'),
        ]
        assert persist_crossings(workflow.id, 7, 'counter', batch1) == 3
        assert persist_crossings(workflow.id, 7, 'counter', batch2) == 1

        # Hybrid summary over [3500, 7300): 3 in, 1 out, latest name '新门'
        summary = summarize_crossings(workflow.id, 'counter', 3500.0, 7300.0, source_id=7)
        assert summary == [{
            'source_id': 7, 'gate_id': 'main', 'gate_name': '新门', 'in_count': 3, 'out_count': 1,
        }]

        # Purge raw details older than 1 day relative to now=100000 -> removes e1..e4 details, keeps hourly buckets
        removed = cleanup_expired_crossings(retention_days=1, now=100000.0, batch_size=2)
        assert removed == 4
        assert PeopleCrossingEvent.select().count() == 0
        # Whole-hour query [3600, 7200) is still served accurately from PeopleCrossingHourly!
        hourly_only = summarize_crossings(workflow.id, 'counter', 3600.0, 7200.0, source_id=7)
        assert hourly_only == [{
            'source_id': 7, 'gate_id': 'main', 'gate_name': '主门', 'in_count': 1, 'out_count': 1,
        }]


def test_backfill_hourly_crossings_populates_from_existing_details(tmp_path):
    path = tmp_path / 'backfill.db'
    models = [User, VideoSource, Workflow, PeopleCrossingEvent, PeopleCrossingHourly]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables([User, VideoSource, Workflow, PeopleCrossingEvent])
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        workflow = Workflow.create(name='counting', created_by=owner.username, created_at=now, updated_at=now)
        persist_crossings(workflow.id, 3, 'counter', [
            event('b1', 3610.0, 'in', 'A'),
            event('b2', 3620.0, 'out', 'B'),
        ])
        database.create_tables([PeopleCrossingHourly])
        assert backfill_hourly_crossings() == 2
        summary = summarize_crossings(workflow.id, 'counter', 3600.0, 7200.0, source_id=3)
        assert summary == [{
            'source_id': 3, 'gate_id': 'main', 'gate_name': 'B', 'in_count': 1, 'out_count': 1,
        }]


def test_people_flow_settings_title_permissions_and_persistence(tmp_path):
    path = tmp_path / 'settings.db'
    models = [User, SystemSetting]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        admin = User.create(username='admin', role='admin', password_hash='unused', created_at=now)
        member = User.create(username='member', role='user', password_hash='unused', created_at=now)
        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        admin_headers = {'Authorization': f'Bearer {generate_token(admin.id, admin.username, admin.role)}'}
        member_headers = {'Authorization': f'Bearer {generate_token(member.id, member.username, member.role)}'}

        assert client.get('/api/people-flow/settings').status_code == 401
        res = client.get('/api/people-flow/settings', headers=member_headers)
        assert res.status_code == 200
        assert res.json['title'] == ''
        assert res.json['can_edit'] is False
        assert res.json['dedup']['enabled'] is False
        assert 'dedup_runtime' in res.json

        assert client.put('/api/people-flow/settings', json={'title': 'A'}, headers=member_headers).status_code == 403
        assert client.put('/api/people-flow/settings', json={'title': 'x' * 61}, headers=admin_headers).status_code == 400
        assert client.put('/api/people-flow/settings', json={'title': 123}, headers=admin_headers).status_code == 400

        updated = client.put(
            '/api/people-flow/settings',
            json={'title': '  一号航站楼   出入口监测  '},
            headers=admin_headers,
        )
        assert updated.status_code == 200
        assert updated.json['title'] == '一号航站楼 出入口监测'
        assert updated.json['can_edit'] is True
        member_after = client.get('/api/people-flow/settings', headers=member_headers).json
        assert member_after['title'] == '一号航站楼 出入口监测'
        assert member_after['can_edit'] is False

        cleared = client.put('/api/people-flow/settings', json={'title': '   '}, headers=admin_headers)
        assert cleared.status_code == 200
        assert cleared.json['title'] == ''
        assert cleared.json['can_edit'] is True


def test_people_flow_regions_persist_and_respect_workflow_scope(tmp_path):
    models = [User, VideoSource, Workflow, Algorithm, SystemSetting]
    database = SqliteDatabase(tmp_path / 'regions.db')
    now = datetime.now()
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        admin = User.create(username='admin', role='admin', password_hash='unused', created_at=now)
        member = User.create(username='member', role='user', password_hash='unused', created_at=now)
        workflow_data = json.dumps({'nodes': [{'id': 'counter', 'type': 'algorithm', 'config': CONFIG}]})
        common = {'created_at': now, 'updated_at': now}
        north = Workflow.create(name='北门', workflow_data=workflow_data, created_by=member.username, **common)
        ignored = Workflow.create(name='无客流计数', **common)
        south = Workflow.create(name='南门', workflow_data=workflow_data, created_by=admin.username, **common)

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        admin_headers = {'Authorization': f'Bearer {generate_token(admin.id, admin.username, admin.role)}'}
        member_headers = {'Authorization': f'Bearer {generate_token(member.id, member.username, member.role)}'}
        path = '/api/people-flow/regions'

        assert client.get(path).status_code == 401
        initial = client.get(path, headers=admin_headers).json
        assert initial['regions'] == [] and initial['configured'] is False
        payload = {'version': initial['version'], 'regions': [
            {'name': '  区域一 ', 'workflow_ids': [north.id, north.id, south.id]},
            {'name': '区域二', 'workflow_ids': [south.id]},
        ]}
        assert client.put(path, headers=member_headers, json=payload).status_code == 403
        invalid = {**payload, 'regions': [{'name': '无效关联', 'workflow_ids': [ignored.id]}]}
        assert client.put(path, headers=admin_headers, json=invalid).status_code == 400

        saved = client.put(path, headers=admin_headers, json=payload)
        assert saved.status_code == 200
        first, second = saved.json['regions']
        assert first == {'id': first['id'], 'name': '区域一', 'workflow_ids': [north.id, south.id]}
        assert client.get(path, headers=admin_headers).json == saved.json
        assert client.put(path, headers=admin_headers, json=payload).status_code == 409
        scoped = client.get(path, headers=member_headers).json
        assert scoped['configured'] is True and scoped['can_edit'] is False
        assert scoped['regions'] == [{**first, 'workflow_ids': [north.id]}]

        south.delete_instance()
        replacement = Workflow.create(name='西门', workflow_data=workflow_data, **common)
        assert replacement.id == south.id
        updated = client.get(path, headers=admin_headers).json
        assert updated['regions'] == [{**first, 'workflow_ids': [north.id]}, {**second, 'workflow_ids': []}]

        renamed = {**updated['regions'][0], 'name': '大厅'}
        edited = client.put(path, headers=admin_headers, json={'version': updated['version'], 'regions': [renamed]})
        assert edited.status_code == 200
        assert edited.json['regions'] == [renamed]
        cleared = client.put(path, headers=admin_headers, json={'version': edited.json['version'], 'regions': []})
        assert cleared.status_code == 200 and cleared.json['configured'] is False


def test_crossing_crop_capture_events_api_and_cleanup(tmp_path, monkeypatch):
    crop_dir = tmp_path / 'crops'
    monkeypatch.setattr('app.config.PEOPLE_CROSSING_CROP_PATH', str(crop_dir))

    path = tmp_path / 'events.db'
    models = [User, VideoSource, Workflow, PeopleCrossingEvent, PeopleCrossingHourly]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        other = User.create(username='other', role='user', password_hash='unused', created_at=now)
        source = VideoSource.create(name='Cam', source_code='cam-1', source_url='file:///unused.mp4')
        wf = Workflow.create(name='大厅客流', video_source=source, created_by=owner.username, created_at=now, updated_at=now)
        hidden = Workflow.create(name='隐藏编排', video_source=source, created_by=other.username, created_at=now, updated_at=now)

        report_day = datetime.now(people_flow.REPORT_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
        ts_base = int(report_day.timestamp())

        # Capture two simultaneous crossings in one frame via WorkflowExecutor._commit_counting_result + PeopleCrossingWriter
        frame_bgr = np.full((240, 320, 3), 120, dtype=np.uint8)
        frame_bgr[40:180, 100:180] = (30, 180, 220)
        frame_bgr[30:170, 200:280] = (200, 90, 40)
        executor = WorkflowExecutor.__new__(WorkflowExecutor)
        executor.workflow_id = wf.id
        executor.video_source = SimpleNamespace(id=source.id)
        executor.test_mode = False
        executor._crossing_writer = PeopleCrossingWriter(
            wf.id, source.id, flush_interval=0.01, backoff_seconds=(0.01,),
        )
        overlay = {'gate': [[0.2, 0.5], [0.8, 0.5]], 'trajectory': [[0.4375, 0.4], [0.4375, 0.75]]}
        second_overlay = {**overlay, 'trajectory': [[0.75, 0.4], [0.75, 0.70833]]}
        try:
            counting_result = {
                'result': {
                    'detections': [
                        {
                            'box': [100, 40, 180, 180],
                            'track_id': 7,
                            'attributes': {'event_id': 'crop-in-1'},
                        },
                        {
                            'box': [200, 30, 280, 170],
                            'track_id': 8,
                            'attributes': {'event_id': 'crop-in-2'},
                        },
                    ],
                    'metadata': {
                        'event': 'line_count',
                        'crossing_events': [
                            {**event('crop-in-1', ts_base + 60.0, 'in', '北门'), '_frame_overlay': overlay},
                            {**event('crop-in-2', ts_base + 60.0, 'in', '北门'), '_frame_overlay': second_overlay},
                        ],
                    },
                },
            }
            executor._commit_counting_result('counter', counting_result, context={'frame_bgr': frame_bgr})
            # Metadata must stay JSON-serializable without numpy arrays
            json.dumps(counting_result['result']['metadata'])
            assert '_frame_overlay' not in counting_result['result']['metadata']['crossing_events'][0]
            assert executor._crossing_writer.flush(timeout=2.0) is True
        finally:
            assert executor._crossing_writer.stop(timeout=2.0) is True

        # Add a legacy crop-only event, an exit event without image, and a hidden workflow event
        legacy_crop = save_crossing_crop(extract_crossing_crop(frame_bgr, [100, 40, 180, 180]), 'legacy-crop-1', ts_base + 80.0)
        hidden_crop = save_crossing_crop(extract_crossing_crop(frame_bgr, [100, 40, 180, 180]), 'hidden-crop', ts_base + 70.0)
        persist_crossings(wf.id, source.id, 'counter', [
            {**event('legacy-crop-1', ts_base + 80.0, 'in', '西门'), 'crop_path': legacy_crop},
            event('nocrop-out-1', ts_base + 120.0, 'out', '南门'),
        ])
        persist_crossings(hidden.id, source.id, 'counter', [{**event('hidden-crop', ts_base + 70.0, 'in', '私密门'), 'crop_path': hidden_crop}])

        row1 = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == 'crop-in-1')
        row2 = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == 'crop-in-2')
        assert row1.crop_path is None
        assert row1.frame_path is not None
        assert row2.frame_path == row1.frame_path  # Same-frame events share one archived full-frame JPEG
        assert row1.crop_bbox is not None and row2.crop_bbox is not None
        assert row1.crop_bbox != row2.crop_bbox
        frame_file = crop_dir / row1.frame_path
        legacy_crop_file = crop_dir / legacy_crop
        assert frame_file.is_file()
        assert legacy_crop_file.is_file()

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        owner_headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}

        params = {'date': report_day.date().isoformat(), 'workflow_id': [wf.id]}
        assert client.get('/api/people-flow/events', query_string=params).status_code == 401
        assert client.get('/api/people-flow/events', query_string={**params, 'workflow_id': [hidden.id]}, headers=owner_headers).status_code == 403
        assert client.get('/api/people-flow/events', query_string={**params, 'direction': 'sideways'}, headers=owner_headers).status_code == 400

        res = client.get('/api/people-flow/events', query_string=params, headers=owner_headers)
        assert res.status_code == 200
        assert res.json['total'] == 4
        assert [(item['event_id'], item['direction'], item['has_crop'], item['has_frame']) for item in res.json['events']] == [
            ('nocrop-out-1', 'out', False, False),
            ('legacy-crop-1', 'in', True, False),
            ('crop-in-2', 'in', True, True),
            ('crop-in-1', 'in', True, True),
        ]
        ev1 = next(item for item in res.json['events'] if item['event_id'] == 'crop-in-1')
        assert ev1['bbox'] == [0.3125, 0.16667, 0.5625, 0.75]

        res_in = client.get('/api/people-flow/events', query_string={**params, 'direction': 'in', 'limit': 10}, headers=owner_headers)
        assert res_in.status_code == 200
        assert [item['event_id'] for item in res_in.json['events']] == ['legacy-crop-1', 'crop-in-2', 'crop-in-1']

        first_page = client.get('/api/people-flow/events', query_string={**params, 'limit': 3}, headers=owner_headers)
        boundary = first_page.json['events'][-1]
        assert boundary['event_id'] == 'crop-in-2'
        with database.atomic() as transaction:
            persist_crossings(wf.id, source.id, 'counter', [event('new-in', ts_base + 100.0)])
            next_page = client.get(
                '/api/people-flow/events',
                query_string={**params, 'limit': 3, 'before_at': boundary['occurred_at'], 'before_id': boundary['event_id']},
                headers=owner_headers,
            )
            assert next_page.status_code == 200
            assert next_page.json['total'] == 5
            assert [item['event_id'] for item in next_page.json['events']] == ['crop-in-1']
            transaction.rollback()

        assert client.get(
            '/api/people-flow/events', query_string={**params, 'before_at': 'nan', 'before_id': 'crop-in-2'},
            headers=owner_headers,
        ).status_code == 400

        # Dynamic crop slicing from full frame + full-frame serving + ownership isolation
        assert client.get('/api/people-flow/events/crop-in-1/crop').status_code == 401
        assert client.get('/api/people-flow/events/crop-in-1/frame').status_code == 401

        import cv2
        crop_resp = client.get('/api/people-flow/events/crop-in-1/crop', headers=owner_headers)
        assert crop_resp.status_code == 200
        assert crop_resp.mimetype == 'image/jpeg'
        assert crop_resp.data[:2] == b'\xff\xd8'
        decoded_crop = cv2.imdecode(np.frombuffer(crop_resp.data, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded_crop is not None
        assert decoded_crop.shape[1] < 320 and decoded_crop.shape[0] < 240

        frame_resp = client.get('/api/people-flow/events/crop-in-1/frame', headers=owner_headers)
        assert frame_resp.status_code == 200
        assert frame_resp.mimetype == 'image/jpeg'
        assert json.loads(frame_resp.headers['X-People-Flow-Overlay']) == overlay
        assert frame_resp.headers['Access-Control-Expose-Headers'] == 'X-People-Flow-Overlay'
        decoded_frame = cv2.imdecode(np.frombuffer(frame_resp.data, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded_frame is not None
        assert decoded_frame.shape[:2] == (240, 320)
        second_frame_resp = client.get('/api/people-flow/events/crop-in-2/frame', headers=owner_headers)
        assert second_frame_resp.data == frame_resp.data
        assert json.loads(second_frame_resp.headers['X-People-Flow-Overlay']) == second_overlay

        # Full-frame records saved before overlay capture can still be opened.
        row2.frame_overlay = None
        row2.save(only=[PeopleCrossingEvent.frame_overlay])
        legacy_frame_resp = client.get('/api/people-flow/events/crop-in-2/frame', headers=owner_headers)
        assert legacy_frame_resp.data == frame_resp.data
        assert 'X-People-Flow-Overlay' not in legacy_frame_resp.headers

        # Legacy crop-only record still serves /crop and returns 404 for /frame
        assert client.get('/api/people-flow/events/legacy-crop-1/crop', headers=owner_headers).status_code == 200
        assert client.get('/api/people-flow/events/legacy-crop-1/frame', headers=owner_headers).status_code == 404

        assert client.get('/api/people-flow/events/nocrop-out-1/crop', headers=owner_headers).status_code == 404
        assert client.get('/api/people-flow/events/nocrop-out-1/frame', headers=owner_headers).status_code == 404
        assert client.get('/api/people-flow/events/hidden-crop/crop', headers=owner_headers).status_code == 404
        assert client.get('/api/people-flow/events/hidden-crop/frame', headers=owner_headers).status_code == 404

        # Retention cleanup removes expired DB rows and both full-frame & legacy crop files
        removed = cleanup_expired_crossings(retention_days=1, now=ts_base + 3 * 86400.0, crop_base_dir=str(crop_dir))
        assert removed == 5
        assert not frame_file.exists()
        assert not legacy_crop_file.exists()


def test_shared_frame_preserved_until_last_referencing_event_expires(tmp_path, monkeypatch):
    from app.core.people_counting import save_crossing_frame

    crop_dir = tmp_path / 'crops'
    monkeypatch.setattr('app.config.PEOPLE_CROSSING_CROP_PATH', str(crop_dir))

    path = tmp_path / 'shared_frame.db'
    models = [User, VideoSource, Workflow, PeopleCrossingEvent, PeopleCrossingHourly]
    now = datetime.now()
    database = SqliteDatabase(path)
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        owner = User.create(username='owner', role='user', password_hash='unused', created_at=now)
        source = VideoSource.create(name='Cam', source_code='cam-1', source_url='file:///unused.mp4')
        wf = Workflow.create(name='共享大图', video_source=source, created_by=owner.username, created_at=now, updated_at=now)

        frame_bgr = np.full((120, 160, 3), 90, dtype=np.uint8)
        shared_path = save_crossing_frame(frame_bgr, 'shared-1', 10000.0, base_dir=str(crop_dir))
        assert shared_path is not None
        shared_file = crop_dir / shared_path
        assert shared_file.is_file()

        persist_crossings(wf.id, source.id, 'counter', [
            {**event('old-ev', 10000.0, 'in', 'A'), 'frame_path': shared_path, 'crop_bbox': [0.1, 0.1, 0.5, 0.8]},
            {**event('new-ev', 200000.0, 'in', 'A'), 'frame_path': shared_path, 'crop_bbox': [0.5, 0.1, 0.9, 0.8]},
        ])

        # Only old-ev expires; shared_file must remain because new-ev still references it
        removed = cleanup_expired_crossings(retention_days=1, now=150000.0, crop_base_dir=str(crop_dir))
        assert removed == 1
        assert shared_file.is_file()

        # Once new-ev also expires, shared_file is removed
        removed_final = cleanup_expired_crossings(retention_days=1, now=350000.0, crop_base_dir=str(crop_dir))
        assert removed_final == 1
        assert not shared_file.exists()


