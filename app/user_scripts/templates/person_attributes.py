"""Enrich current pedestrian tracks with the bundled PP-Human classifier."""

from collections import Counter, deque
from math import isfinite
import time

from app.core.frame_utils import frame_to_rgb
from app.core.person_attribute_inference import (
    FIELDS,
    MAX_CROPS,
    STARTUP_RETRY_SECONDS,
    bundled_model_spec,
    crop_box,
    create_attribute_backend,
)
from app.user_scripts.common.counting_gates import matches_counting_label
from app.user_scripts.common.result import build_result


SCRIPT_METADATA = {
    'name': '行人属性',
    'version': '1.0',
    'description': '通过内置 PP-Human RKNN 模型为行人轨迹估计年龄段、性别外观、提袋和背包。',
    'author': 'system',
    'category': 'tracking',
    'requires_fresh_upstream_detections': True,
    'config_schema': {
        'person_labels': {
            'type': 'string',
            'label': '行人类别',
            'default': 'person',
            'description': '与上游行人类别对应，多个类别用逗号分隔。',
        },
    },
}

_SAMPLE_INTERVAL = 1.0
_BAG_MAX_AGE = 3.0
_TRACK_MAX_AGE = 30.0


def init(config):
    return {'tracks': {}, 'last_frame': None, 'backend': None, 'model': None, 'retry_at': 0.0, 'error': None}


def _new_track(now, reentry_count):
    return {
        'seen_at': now,
        'reentry_count': reentry_count,
        'sampled_at': -float('inf'),
        'observations': {field: deque(maxlen=3) for field in FIELDS},
    }


def _consensus(track, now):
    attributes = {}
    for field, samples in track['observations'].items():
        if field in ('has_handbag', 'has_backpack'):
            while samples and now - samples[0][0] >= _BAG_MAX_AGE:
                samples.popleft()
        agreeing = Counter(value for _, value in samples).most_common(1)
        attributes[field] = agreeing[0][0] if agreeing and agreeing[0][1] >= 2 else None
    return attributes


def _tracked_detections(upstream_results, tracks, now, labels):
    for upstream_id, result in upstream_results.items():
        session = (result.get('metadata') or {}).get('tracking_session_id')
        for detection in result.get('detections') or []:
            attributes = detection.get('attributes') or {}
            track_id = detection.get('track_id')
            track = None
            if session and track_id is not None and matches_counting_label(detection, labels):
                key = (upstream_id, session, track_id)
                track = tracks.get(key)
                reentry_count = attributes.get('reentry_count')
                if (
                    track is None
                    or (reentry_count is not None and reentry_count != track['reentry_count'])
                    or (reentry_count is None and attributes.get('reidentified') and track['seen_at'] < now)
                ):
                    track = tracks[key] = _new_track(now, reentry_count)
                track['seen_at'] = now
            yield detection, track


def _infer(frame, pixel_format, shared_frame_view, candidates, state, now):
    if time.monotonic() < state['retry_at']:
        return {}
    try:
        rgb = (
            shared_frame_view.get_rgb()
            if shared_frame_view is not None
            else frame_to_rgb(frame, pixel_format=pixel_format)
        )
        # Reject unusable crops before spending the per-frame budget.
        crops = {}
        for detection, track in candidates:
            box = crop_box(rgb, detection.get('box') or detection.get('bbox'))
            if box is not None:
                crops.setdefault(id(track), (box, track))
                if len(crops) == MAX_CROPS:
                    break
        if not crops:
            return {}
        if state['backend'] is None:
            state['model'] = bundled_model_spec()
            state['backend'] = create_attribute_backend(state['model'])
        boxes, tracks = zip(*crops.values())
        for track in tracks:
            track['sampled_at'] = now
        response = state['backend'].infer(rgb, {'person_boxes': list(boxes)})
        for item in response.get('details') or []:
            track = tracks[item['index']]
            for field, value in item['attributes'].items():
                if value is not None:
                    track['observations'][field].append((now, value))
        state['error'] = None
        return response.get('metadata') or {}
    except Exception as exc:
        from app.core.shared_inference import SharedInferenceOverloaded

        state['error'] = str(exc)
        if not isinstance(exc, SharedInferenceOverloaded):
            state['retry_at'] = time.monotonic() + STARTUP_RETRY_SECONDS
        return {}


def process(
    frame, config, state=None, upstream_results=None, pixel_format='nv12',
    frame_timestamp=None, frame_monotonic=None, shared_frame_view=None,
):
    if state is None:
        state = init(config)
    now = next(
        (value for value in (frame_monotonic, frame_timestamp)
         if isinstance(value, (float, int)) and isfinite(value)),
        time.monotonic(),
    )
    tracks = state['tracks']
    if state['last_frame'] is not None and now < state['last_frame']:
        tracks.clear()
    state['last_frame'] = now
    for key, track in list(tracks.items()):
        if now - track['seen_at'] >= _TRACK_MAX_AGE:
            del tracks[key]

    labels = tuple(label.strip() for label in (config.get('person_labels') or 'person').split(',') if label.strip())
    rows = list(_tracked_detections(upstream_results or {}, tracks, now, labels or ('person',)))
    candidates = [
        (detection, track) for detection, track in rows
        if track is not None and now - track['sampled_at'] >= _SAMPLE_INTERVAL
    ]
    candidates.sort(key=lambda row: row[1]['sampled_at'])
    metrics = _infer(frame, pixel_format, shared_frame_view, candidates, state, now) if candidates else {}

    detections = []
    for detection, track in rows:
        if track is not None:
            attributes = dict(detection.get('attributes') or {})
            attributes['person'] = _consensus(track, now) if state['error'] is None else dict.fromkeys(FIELDS)
            detection = {**detection, 'attributes': attributes}
        detections.append(detection)
    return build_result(detections, metadata={
        'person_attributes': {
            **metrics,
            'status': 'degraded' if state['error'] else ('ready' if state['model'] else 'waiting'),
            'precision': (state['model'] or {}).get('precision'),
            'reason': state['error'],
        },
    })


def cleanup(state):
    backend = state.pop('backend', None)
    if backend is not None:
        backend.close()
