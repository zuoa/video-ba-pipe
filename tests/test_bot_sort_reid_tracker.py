import numpy as np

from app.user_scripts.common.bot_sort_reid_tracker import BoTSortReIdTracker
from app.user_scripts.common.tracker import create_tracker


def _det(box, feature=None, score=0.9, label='person', track_id=None):
    value = {'box': box, 'confidence': score, 'label': label}
    if feature is not None:
        value['_reid_embedding'] = np.asarray(feature, dtype=np.float32).tolist()
    if track_id is not None:
        value['track_id'] = track_id
    return value


def test_factory_creates_explicit_reid_backend():
    tracker = create_tracker('botsort_reid', min_hits=1)
    assert tracker.backend == 'botsort_reid'
    assert tracker.label_filter == ['person']


def test_reactivates_same_identity_after_track_becomes_lost():
    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=1, reid_memory_seconds=30,
        appearance_threshold=0.8,
    )
    first = tracker.update([_det([0, 0, 20, 80], [1, 0, 0])], timestamp=1)[0]
    tracker.update([], timestamp=2)
    assert first.track_id in tracker.lost

    result = tracker.update(
        [_det([100, 0, 120, 80], [0.99, 0.01, 0])], timestamp=10
    )
    assert result[0].track_id == first.track_id
    attributes = result[0].to_detection(tracker.backend)['attributes']
    assert attributes['reid_status'] == 'reactivated'
    assert attributes['association_method'] == 'appearance_reactivation'
    assert attributes['lost_seconds'] == 8


def test_different_appearance_gets_new_id():
    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=1, reid_memory_seconds=30,
        appearance_threshold=0.8,
    )
    first_id = tracker.update([_det([0, 0, 20, 80], [1, 0])], timestamp=1)[0].track_id
    tracker.update([], timestamp=2)
    second = tracker.update([_det([100, 0, 120, 80], [0, 1])], timestamp=3)[0]
    assert second.track_id != first_id


def test_expired_identity_is_not_reactivated():
    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=1, reid_memory_seconds=5,
        appearance_threshold=0.8,
    )
    first_id = tracker.update([_det([0, 0, 20, 80], [1, 0])], timestamp=1)[0].track_id
    tracker.update([], timestamp=2)
    second = tracker.update([_det([100, 0, 120, 80], [1, 0])], timestamp=8)[0]
    assert second.track_id != first_id


def test_upstream_track_id_does_not_own_reid_identity_domain():
    tracker = BoTSortReIdTracker(min_hits=1)
    result = tracker.update([
        _det([0, 0, 20, 80], [1, 0], track_id=99),
        _det([100, 0, 120, 80], [0, 1], track_id=99),
    ], timestamp=1)
    assert {item.track_id for item in result} == {1, 2}


def test_degraded_mode_keeps_motion_tracking_and_marks_output():
    tracker = BoTSortReIdTracker(min_hits=1, max_misses=3)
    first = tracker.update(
        [_det([0, 0, 20, 80])], timestamp=1,
        degraded_reason='queue_overloaded',
    )[0]
    second = tracker.update(
        [_det([1, 0, 21, 80])], timestamp=2,
        degraded_reason='queue_overloaded',
    )[0]
    assert second.track_id == first.track_id
    attributes = second.to_detection(tracker.backend)['attributes']
    assert attributes['reid_status'] == 'degraded'
    assert attributes['degradation_reason'] == 'queue_overloaded'


def test_non_person_detections_are_excluded_by_default():
    tracker = BoTSortReIdTracker(min_hits=1)
    assert tracker.update([_det([0, 0, 20, 80], [1, 0], label='car')], timestamp=1) == []


def test_camera_translation_compensates_active_motion_gate():
    tracker = BoTSortReIdTracker(min_hits=1, proximity_threshold=0.2)
    first = tracker.update([_det([0, 0, 20, 80], [1, 0])], timestamp=1)[0]
    second = tracker.update(
        [_det([50, 0, 70, 80], [1, 0])], timestamp=2,
        camera_motion=(50, 0),
    )[0]
    assert second.track_id == first.track_id


def test_scene_cut_preserves_identity_in_lost_gallery():
    tracker = BoTSortReIdTracker(min_hits=1, reid_memory_seconds=30)
    first = tracker.update([_det([0, 0, 20, 80], [1, 0])], timestamp=1)[0]
    tracker.handle_scene_cut(2)
    assert tracker.tracks == []
    assert first.track_id in tracker.lost


def test_rejected_crop_is_marked_without_leaking_internal_field():
    tracker = BoTSortReIdTracker(min_hits=1)
    detection = _det([0, 0, 20, 40])
    detection['_reid_rejected_reason'] = 'person_too_small'
    track = tracker.update([detection], timestamp=1)[0]
    output = track.to_detection(tracker.backend)
    assert output['attributes']['reid_status'] == 'not_eligible'
    assert output['attributes']['reid_ineligible_reason'] == 'person_too_small'
    assert '_reid_rejected_reason' not in output


def test_botsort_low_fps_distance_fallback_respects_appearance():
    tracker = BoTSortReIdTracker(min_hits=1, max_center_dist_ratio=1.5, appearance_threshold=0.75)
    first = tracker.update([_det([0, 0, 20, 60], [1, 0])], timestamp=1.0)[0]
    # Zero IoU step (norm_dist = 35/60 < 1.5) with matching appearance keeps track ID.
    second = tracker.update([_det([35, 0, 55, 60], [0.95, 0.31])], timestamp=2.0)[0]
    assert second.track_id == first.track_id

    # Orthogonal appearance at zero IoU should NOT hijack the active track.
    tracker2 = BoTSortReIdTracker(min_hits=1, max_center_dist_ratio=1.5, appearance_threshold=0.75)
    t1 = tracker2.update([_det([0, 0, 20, 60], [1, 0])], timestamp=1.0)[0]
    t2 = tracker2.update([_det([35, 0, 55, 60], [0, 1])], timestamp=2.0)[0]
    assert t2.track_id != t1.track_id


def test_appearance_alone_does_not_move_an_active_track_across_the_frame():
    tracker = BoTSortReIdTracker(min_hits=1, appearance_threshold=0.75)
    first = tracker.update([_det([158, 212, 194, 263], [1, 0])], timestamp=1.0)[0]
    fresh = tracker.update([_det([327, 232, 357, 288], [1, 0])], timestamp=2.0)[0]

    assert fresh.track_id != first.track_id
    assert len(fresh.history) == 1
    assert fresh.to_detection(tracker.backend)['attributes']['association_method'] == 'new'


def test_nearby_occlusion_recovery_keeps_the_continuous_history():
    tracker = BoTSortReIdTracker(min_hits=1)
    first = tracker.update([_det([0, 0, 20, 80], [1, 0])], timestamp=1.0)[0]
    tracker.update([], timestamp=2.0)
    recovered = tracker.update([_det([26, 0, 46, 80], [1, 0])], timestamp=3.0)[0]

    assert recovered.track_id == first.track_id
    assert len(recovered.history) == 2
    attrs = recovered.to_detection(tracker.backend)['attributes']
    assert attrs['reid_status'] == 'recovered'
    assert 'trajectory_discontinuity' not in attrs


def test_recovers_mid_occlusion_track_before_max_misses():
    """Fixes the 3-29 frame occlusion blind spot where KF drifts to IoU=0 before lost promotion."""
    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=30, appearance_threshold=0.75,
    )
    first = tracker.update([_det([10, 10, 40, 90], [1, 0, 0])], timestamp=1.0)[0]
    for frame_idx in range(2, 12):
        assert tracker.update([], timestamp=float(frame_idx)) == []
    # Still in active occluded list, not yet promoted to lost.
    assert first.track_id not in tracker.lost
    assert any(t.track_id == first.track_id and t.misses == 10 for t in tracker.tracks)

    # Reappears far from drifted KF box (IoU=0) with matching appearance.
    recovered = tracker.update([_det([260, 10, 290, 90], [0.98, 0.1, 0])], timestamp=12.0)
    assert len(recovered) == 1
    assert recovered[0].track_id == first.track_id
    attrs = recovered[0].to_detection(tracker.backend)['attributes']
    assert attrs['reid_status'] == 'recovered'
    assert attrs['association_method'] == 'appearance_occlusion_recovery'
    assert attrs['occluded_misses'] == 10
    assert attrs['trajectory_discontinuity'] is True
    assert attrs['continuous_dwell_seconds'] == 0.0
    assert len(recovered[0].history) == len(recovered[0].box_history) == 1
    metrics = tracker.last_frame_metrics()
    assert metrics['occlusion_recoveries'] == 1
    assert metrics['session_occlusion_recoveries'] == 1


def test_appearance_rejection_gate_prevents_crossing_id_swap():
    """Two pedestrians overlapping with high IoU but orthogonal appearance must NOT swap IDs."""
    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=10, appearance_threshold=0.75,
        appearance_reject_threshold=0.55,
    )
    initial = tracker.update([
        _det([0, 0, 40, 100], [1, 0, 0]),
        _det([100, 0, 140, 100], [0, 1, 0]),
    ], timestamp=1.0)
    id_a = next(t.track_id for t in initial if t.box[0] < 50)
    id_b = next(t.track_id for t in initial if t.box[0] >= 50)

    # Swap spatial overlap suddenly (person B appears right on person A's box, person A on B's box).
    swapped = tracker.update([
        _det([2, 0, 42, 100], [0, 1, 0]),
        _det([98, 0, 138, 100], [1, 0, 0]),
    ], timestamp=2.0)
    by_x = sorted(swapped, key=lambda t: t.box[0])
    assert by_x[0].track_id == id_b
    assert by_x[1].track_id == id_a
    metrics = tracker.last_frame_metrics()
    assert metrics['rejected_overlaps'] >= 2


def test_occlusion_peer_overlap_does_not_corrupt_feature_prototype():
    """Overlapping peer detections must not pollute a clean track's EMA/gallery."""
    tracker = BoTSortReIdTracker(
        min_hits=1, occlusion_iou_thresh=0.35, feature_ema_alpha=0.5,
    )
    t1 = tracker.update([_det([0, 0, 40, 100], [1, 0, 0])], timestamp=1.0)[0]
    # Second frame has heavy overlap (IoU > 0.5) with another person; even if appearance slightly drifts,
    # clean prototype must remain untouched.
    tracker.update([
        _det([2, 0, 42, 100], [0.85, 0.52, 0]),
        _det([8, 0, 48, 100], [0, 0, 1]),
    ], timestamp=2.0)
    assert float(np.dot(tracker.features[t1.track_id], np.array([1, 0, 0], dtype=np.float32))) > 0.999


def test_unconfirmed_track_cannot_steal_confirmed_track_detection():
    tracker = BoTSortReIdTracker(min_hits=2, max_misses=10)
    # Build confirmed track A (2 hits).
    tracker.update([_det([0, 0, 40, 100], [1, 0])], timestamp=1.0)
    confirmed = tracker.update([_det([2, 0, 42, 100], [1, 0])], timestamp=2.0)
    assert len(confirmed) == 1
    confirmed_id = confirmed[0].track_id

    # Spawn tentative unconfirmed track B nearby (1 hit).
    tracker.update([
        _det([2, 0, 42, 100], [1, 0]),
        _det([12, 0, 52, 100], [0, 1]),
    ], timestamp=3.0)
    # Single detection overlapping both boxes with A's appearance must go to confirmed track A.
    frame4 = tracker.update([_det([6, 0, 46, 100], [1, 0])], timestamp=4.0)
    assert [t.track_id for t in frame4] == [confirmed_id]


def test_multi_frame_camera_motion_accumulates_across_missed_frames():
    tracker = BoTSortReIdTracker(min_hits=1, max_misses=10, proximity_threshold=0.2)
    first = tracker.update([_det([0, 0, 30, 90], [1, 0])], timestamp=1.0)[0]
    # 3 missed frames with steady camera pan (+25, 0) per frame -> +75 total shift.
    for ts in (2.0, 3.0, 4.0):
        tracker.update([], timestamp=ts, camera_motion=(25.0, 0.0))
    # Frame 5 has another (+25, 0) shift (+100 total) and degraded (no embedding) detection at x=100..130.
    result = tracker.update(
        [_det([100, 0, 130, 90])], timestamp=5.0,
        camera_motion=(25.0, 0.0), degraded_reason='queue_overloaded',
    )
    assert len(result) == 1
    assert result[0].track_id == first.track_id


def test_reactivation_resets_segment_and_avoids_phantom_line_crossing():
    from app.user_scripts.common.counting_gates import apply_line_count, line_settings
    from app.user_scripts.common.track_events import apply_event, init_event_state

    tracker = BoTSortReIdTracker(
        min_hits=1, max_misses=1, reid_memory_seconds=60, appearance_threshold=0.8,
    )
    gate_cfg = {
        'counting_gates': [{
            'gate_id': 'g1', 'name': 'Gate 1',
            'start': [0.5, 0.0], 'end': [0.5, 1.0],
        }],
        'disappear_seconds': 30,
        'line_buffer_px': 4,
    }
    settings = line_settings(gate_cfg)
    count_state = {'tracks': {}, 'gap_resets': 0}
    loiter_state = init_event_state({'event': 'loiter', 'min_dwell_seconds': 5, 'disappear_seconds': 5})

    # Frame 1: person on left side of line (x=20..40, width=200 -> line at x=100).
    t1 = tracker.update([_det([20, 40, 40, 120], [1, 0, 0])], timestamp=1.0)
    d1 = [t.to_detection(tracker.backend) for t in t1]
    assert apply_line_count(d1, state=count_state, settings=settings, timestamp=1.0, width=200, height=200) == []
    apply_event(d1, config={'event': 'loiter', 'min_dwell_seconds': 5, 'disappear_seconds': 5}, state=loiter_state, timestamp=1.0)

    # Frame 2: person leaves (promoted to lost).
    tracker.update([], timestamp=2.0)
    assert t1[0].track_id in tracker.lost

    # Frame 3: 10s later person re-enters on right side of line (x=150..170).
    t3 = tracker.update([_det([150, 40, 170, 120], [0.99, 0.01, 0])], timestamp=12.0)
    assert len(t3) == 1
    assert t3[0].track_id == t1[0].track_id
    assert t3[0].reentry_count == 1
    assert t3[0].continuous_dwell_seconds() == 0.0
    assert len(t3[0].box_history) == 1

    d3 = [t.to_detection(tracker.backend) for t in t3]
    # Must NOT emit a phantom crossing from x=30 to x=160!
    assert apply_line_count(d3, state=count_state, settings=settings, timestamp=12.0, width=200, height=200) == []
    # Loiter dwell must NOT count the 10s absence!
    loiter_emitted, _ = apply_event(
        d3, config={'event': 'loiter', 'min_dwell_seconds': 5, 'disappear_seconds': 5},
        state=loiter_state, timestamp=12.0,
    )
    assert loiter_emitted == []


def test_distant_occlusion_recovery_does_not_carry_loiter_time_or_count_a_crossing():
    from app.user_scripts.common.counting_gates import apply_line_count, line_settings
    from app.user_scripts.common.track_events import apply_event, init_event_state

    tracker = BoTSortReIdTracker(min_hits=1, max_misses=30)
    loiter_config = {'event': 'loiter', 'min_dwell_seconds': 8, 'disappear_seconds': 3}
    loiter_state = init_event_state(loiter_config)
    count_state = {'tracks': {}, 'gap_resets': 0}
    count_settings = line_settings({
        'counting_gates': [{'gate_id': 'g1', 'name': 'Gate 1', 'start': [0.4, 0.0], 'end': [0.4, 1.0]}],
    })

    def events(tracks, timestamp):
        detections = [item.to_detection(tracker.backend) for item in tracks]
        loiter, _ = apply_event(detections, config=loiter_config, state=loiter_state, timestamp=timestamp)
        count = apply_line_count(
            detections, state=count_state, settings=count_settings, timestamp=timestamp, width=640, height=360,
            track_box_histories={t.track_id: list(t.box_history) for t in tracks},
        )
        return loiter, count

    left = _det([158, 212, 194, 263], [1, 0])
    started = tracker.update([left], timestamp=1.0)
    track_id = started[0].track_id
    assert events(started, 1.0) == ([], [])
    for timestamp in range(2, 10):
        loiter, count = events(tracker.update([left], timestamp=float(timestamp)), float(timestamp))
    assert loiter[0]['attributes']['dwell_seconds'] == 8
    assert count == []
    assert events(tracker.update([], timestamp=9.5), 9.5) == ([], [])

    right = _det([327, 232, 357, 288], [1, 0])
    recovered = tracker.update([right], timestamp=10.0)
    assert [t.track_id for t in recovered] == [track_id]
    assert events(recovered, 10.0) == ([], [])
    assert loiter_state['tracks'][track_id]['first_seen_ts'] == 10.0
    assert events(tracker.update([right], timestamp=11.0), 11.0) == ([], [])
