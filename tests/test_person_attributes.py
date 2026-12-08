from pathlib import Path

import numpy as np
import pytest

from app.core.person_attribute_inference import bundled_model_spec, classify, sha256
from app.core.shared_inference import SharedInferenceOverloaded, _client_request_config, _is_rknn_spec
from app.user_scripts.templates import person_attributes as script
from scripts import build_pphuman_rknn
from scripts.build_pphuman_rknn import verify_age_mapping


def test_bundled_model_matches_qualified_contract():
    spec = bundled_model_spec()
    assert spec['age_indices'] == (21, 20, 19)
    assert sha256(Path(spec['model_path'])) == spec['artifact_sha256']


def test_pphuman_decodes_independent_bags_and_age():
    scores = np.zeros(26, dtype=np.float32)
    scores[[15, 17, 19, 22]] = 0.9
    assert classify(scores, (21, 20, 19)) == {
        'age_group': '>60', 'gender': 'female', 'has_handbag': True, 'has_backpack': True,
    }
    scores[[15, 17, 20, 22]] = [0.16, 0.50, 0.8, 0.5]
    assert classify(scores, (21, 20, 19)) == {
        'age_group': None, 'gender': None, 'has_handbag': False, 'has_backpack': None,
    }


def test_age_indices_require_evidence_for_both_outer_bins():
    scores = np.zeros((3, 26), dtype=np.float32)
    labels = [('<18', 0), ('18–60', 1), ('>60', 2)]
    scores[0, 21] = scores[1, 20] = scores[2, 19] = 0.9
    assert verify_age_mapping(scores, labels) == (21, 20, 19)
    scores[2, 21] = 0.95
    with pytest.raises(ValueError, match='do not confirm'):
        verify_age_mapping(scores, labels)


@pytest.mark.parametrize(
    ('chip', 'runtime', 'accepted'),
    [
        (b'rockchip,rk3588', '2.3.2', True),
        (b'rockchip,rk3588s', '2.3.2', True),
        (b'rockchip,rk3588s', '2.3.1', False),
        (b'rockchip,rk3588x', '2.3.2', False),
    ],
)
def test_qualification_checks_board_and_runtime(tmp_path, monkeypatch, chip, runtime, accepted):
    compatible = tmp_path / 'compatible'
    compatible.write_bytes(b'vendor,board\0' + chip + b'\0')
    monkeypatch.setattr(build_pphuman_rknn, 'Path', lambda _path: compatible)
    monkeypatch.setattr(build_pphuman_rknn, 'version', lambda _package: runtime)
    if accepted:
        build_pphuman_rknn._check_board_runtime()
    else:
        with pytest.raises(ValueError, match='RK3588 or RK3588S'):
            build_pphuman_rknn._check_board_runtime()


def test_apply_attributes_by_session_with_sampling_and_bag_expiry(monkeypatch):
    class Backend:
        calls = []

        def infer(self, _frame, config):
            boxes = config['person_boxes']
            self.calls.append(boxes)
            return {'details': [
                {'index': index, 'attributes': {
                    'age_group': '<18' if box[0] else '18–60',
                    'has_backpack': None if len(self.calls) > 2 else bool(box[0]),
                }}
                for index, box in reversed(list(enumerate(boxes)))
            ]}

    backend = Backend()
    monkeypatch.setattr(script, 'bundled_model_spec', lambda: {'precision': 'int8'})
    monkeypatch.setattr(script, 'create_attribute_backend', lambda _spec: backend)
    state = script.init({})
    frame = np.zeros((96, 96, 3), np.uint8)
    detections = [
        {'box': [0, 0, 30, 90], 'label': 'person', 'track_id': 7, 'attributes': {'other': True}},
        {'box': [40, 0, 80, 90], 'label': 'person', 'track_id': 8},
        {'box': [0, 0, 10, 10], 'label': 'car', 'track_id': 10},
    ]

    def sample(now, session='one'):
        return script.process(frame, {}, state, {
            'tracking': {'metadata': {'tracking_session_id': session}, 'detections': detections},
        }, pixel_format='rgb24', frame_monotonic=now)

    assert sample(10)['detections'][0]['attributes']['person']['age_group'] is None
    sample(10.5)
    result = sample(11)
    first, second, car = result['detections']
    assert first['attributes']['person']['has_backpack'] is False
    assert first['attributes']['other'] is True
    assert second['attributes']['person']['has_backpack'] is True
    assert second['attributes']['person']['age_group'] == '<18'
    assert 'attributes' not in car
    assert len(backend.calls) == 2
    assert result['metadata']['person_attributes']['precision'] == 'int8'
    assert 'person' not in detections[0]['attributes']
    assert sample(14)['detections'][1]['attributes']['person']['has_backpack'] is None
    assert sample(15, 'two')['detections'][1]['attributes']['person']['age_group'] is None


def test_shared_attribute_overload_keeps_detection(monkeypatch):
    class Backend:
        def infer(self, _frame, _config):
            raise SharedInferenceOverloaded('queue_full', rknn_scheduled=True)

    spec = {'backend': 'person_attributes', 'precision': 'int8'}
    boxes = [[1, 2, 30, 88]]
    assert _is_rknn_spec(spec)
    assert _client_request_config(spec, {'person_boxes': boxes, 'confidence': 0.2}) == {'person_boxes': boxes}
    monkeypatch.setattr(script, 'bundled_model_spec', lambda: spec)
    monkeypatch.setattr(script, 'create_attribute_backend', lambda _spec: Backend())
    detection = {'label': 'person', 'track_id': 1, 'box': boxes[0]}
    result = script.process(np.zeros((96, 96, 3), np.uint8), {}, upstream_results={
        'track': {'metadata': {'tracking_session_id': 'session'}, 'detections': [detection]},
    }, pixel_format='rgb24')
    assert result['detections'][0]['track_id'] == 1
    assert set(result['detections'][0]['attributes']['person'].values()) == {None}
    assert result['metadata']['person_attributes']['status'] == 'degraded'


def test_reentry_count_resets_observations_even_after_reactivation_frame(monkeypatch):
    class Backend:
        def infer(self, _frame, config):
            gender = 'female' if config['person_boxes'][0][0] else 'male'
            return {'details': [{'index': 0, 'attributes': {'gender': gender}}]}

    monkeypatch.setattr(script, 'create_attribute_backend', lambda _spec: Backend())
    state = script.init({})
    frame = np.zeros((96, 96, 3), np.uint8)

    def sample(now, reentry_count):
        detection = {
            'box': [reentry_count * 10, 0, 40, 90], 'label': 'person', 'track_id': 7,
            'attributes': {'reentry_count': reentry_count, 'reidentified': False},
        }
        result = script.process(frame, {}, state, {
            'tracking': {'metadata': {'tracking_session_id': 'session'}, 'detections': [detection]},
        }, pixel_format='rgb24', frame_monotonic=now)
        return result['detections'][0]['attributes']['person']['gender']

    assert sample(10, 0) is None
    assert sample(11, 0) == 'male'
    assert sample(15, 1) is None
    assert sample(16, 1) == 'female'


def test_small_clipped_boxes_do_not_use_crop_budget(monkeypatch):
    requests = []

    class Backend:
        def infer(self, _frame, config):
            requests.append(config['person_boxes'])
            return {'details': [{'index': 0, 'attributes': {'has_backpack': True}}]}

    monkeypatch.setattr(script, 'create_attribute_backend', lambda _spec: Backend())
    state = script.init({})
    frame = np.zeros((96, 96, 3), np.uint8)
    detections = [
        {'box': [0, -100, 30, 40], 'label': 'person', 'track_id': index}
        for index in range(script.MAX_CROPS)
    ]
    detections.append({'box': [35, 0, 65, 100], 'label': 'person', 'track_id': script.MAX_CROPS})
    upstream = {'tracking': {'metadata': {'tracking_session_id': 'session'}, 'detections': detections}}

    script.process(frame, {}, state, upstream, pixel_format='rgb24', frame_monotonic=10)
    result = script.process(frame, {}, state, upstream, pixel_format='rgb24', frame_monotonic=11)

    assert requests == [[(35, 0, 65, 96)]] * 2
    assert result['detections'][0]['attributes']['person']['has_backpack'] is None
    assert result['detections'][-1]['attributes']['person']['has_backpack'] is True
