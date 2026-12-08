"""Execute workflow tests with the inference runtimes installed in the worker."""

import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from app.config import ANALYSIS_TARGET_FPS, FRAME_SAVE_PATH, VIDEO_SAVE_PATH
from app.core.video_decode_config import get_video_decode_config
from app.core.algorithm_test_execution import AlgorithmTestInputError, _json_safe
from app.core.database_models import Workflow


def _build_frame_relative_path(workflow_id: int, prefix: str = 'test') -> str:
    now = datetime.now()
    date_dir = now.strftime('%Y%m%d')
    ts = now.strftime('%H%M%S_%f')
    rel_dir = os.path.join('workflow_test', f'workflow_{workflow_id}', date_dir)
    os.makedirs(os.path.join(FRAME_SAVE_PATH, rel_dir), exist_ok=True)
    return os.path.join(rel_dir, f'{prefix}_{ts}.jpg')


def _save_bgr_image(workflow_id: int, image_bgr: np.ndarray, prefix: str = 'test') -> str:
    rel_path = _build_frame_relative_path(workflow_id, prefix=prefix)
    abs_path = os.path.join(FRAME_SAVE_PATH, rel_path)
    if not cv2.imwrite(abs_path, image_bgr):
        raise RuntimeError('保存测试图片失败')
    return rel_path


def _extract_detection_count(result: Dict[str, Any]) -> int:
    """从测试结果中提取检测数量（取最大值）"""
    max_count = 0
    for node in result.get('nodes', []) or []:
        data = node.get('data') or {}
        cnt = data.get('detection_count')
        if isinstance(cnt, int):
            max_count = max(max_count, cnt)
    return max_count


def _extract_alert_triggered(result: Dict[str, Any]) -> bool:
    for node in result.get('nodes', []) or []:
        node_type = (node.get('node_type') or '').lower()
        if node_type not in ('alert', 'output'):
            continue
        data = node.get('data') or {}
        debug_info = data.get('debug_info') or {}
        if bool(data.get('alert_triggered')) or bool(debug_info.get('alert_triggered')):
            return True
    return False


def _normalize_frame_rel_path(image_path: Optional[str]) -> Optional[str]:
    """将 /api/image/frames/xxx 归一化为相对路径 xxx，便于数据库存储"""
    if not image_path:
        return None
    marker = '/api/image/frames/'
    idx = image_path.find(marker)
    if idx >= 0:
        relative = image_path[idx + len(marker):]
        return relative.split('?', 1)[0]
    return image_path.lstrip('/')


def _extract_best_result_image(result: Dict[str, Any]) -> Optional[str]:
    """
    从测试结果中提取最合适的可视化图片（优先 alert/output 节点）
    返回相对路径（用于数据库字段）
    """
    nodes = result.get('nodes', []) or []

    for node in nodes:
        node_type = (node.get('node_type') or '').lower()
        if node_type not in ('alert', 'output'):
            continue
        data = node.get('data') or {}
        rel_path = _normalize_frame_rel_path(data.get('result_image'))
        if rel_path:
            return rel_path

    for node in nodes:
        data = node.get('data') or {}
        rel_path = _normalize_frame_rel_path(data.get('result_image'))
        if rel_path:
            return rel_path

    return None


def _run_image_test(workflow: Workflow, image_path: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    image_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image_bgr is None:
        raise AlgorithmTestInputError('图片解码失败')
    image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    input_image_path = _save_bgr_image(workflow.id, image_bgr, prefix='input_image')
    detection_images = [{
        'image_path': input_image_path,
        'image_ori_path': input_image_path,
        'detection_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'timestamp': time.time(),
    }]

    from app.core.workflow_executor import WorkflowExecutor

    executor = WorkflowExecutor(workflow.id, test_mode=True)
    try:
        start_time = time.time()
        result = executor.test_execute(image_rgb, image_bgr)
        result['execution_time'] = int((time.time() - start_time) * 1000)
        result['workflow_id'] = workflow.id
        result['workflow_name'] = workflow.name
    finally:
        executor.cleanup()

    best_result_image = _extract_best_result_image(result)
    if best_result_image:
        detection_images[0]['image_path'] = best_result_image
    return result, detection_images


def _sample_video_frames(video_path: str, max_samples: int = 12) -> List[Tuple[int, float, np.ndarray]]:
    """从视频中抽样帧，返回 [(frame_index, second, bgr_frame), ...]"""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError('无法打开视频文件')

    fps = cap.get(cv2.CAP_PROP_FPS)
    if not fps or fps <= 0:
        fps = 1.0

    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frames: List[Tuple[int, float, np.ndarray]] = []

    try:
        if frame_count > 0:
            sample_count = min(max_samples, frame_count)
            indices = np.linspace(0, frame_count - 1, num=sample_count, dtype=int).tolist()
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                frames.append((idx, float(idx / fps), frame))
        else:
            # 回退策略：顺序读取，每秒取1帧，最多 max_samples
            sample_interval = max(int(round(fps)), 1)
            idx = 0
            while len(frames) < max_samples:
                ret, frame = cap.read()
                if not ret or frame is None:
                    break
                if idx % sample_interval == 0:
                    frames.append((idx, float(idx / fps), frame))
                idx += 1
    finally:
        cap.release()

    if not frames:
        raise ValueError('视频中未读取到有效帧')

    return frames


def _iter_counting_frames(video_path: str, sample_fps: float, max_frames: Optional[int] = None):
    cap = cv2.VideoCapture(video_path)
    try:
        if not cap.isOpened():
            raise ValueError('无法打开视频文件')
        fps = cap.get(cv2.CAP_PROP_FPS)
        fps = fps if math.isfinite(fps) and fps > 0 else 1.0
        stride = max(1, math.ceil(fps / sample_fps))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        estimated = (total_frames // stride) if total_frames > 0 else 0
        if max_frames is not None and estimated > max_frames:
            estimated = max_frames
        preview_stride = max(1, math.ceil(estimated / 12)) if estimated > 0 else 1
        frame_idx = 0
        yielded = 0
        while True:
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            if frame_idx % stride == 0:
                if max_frames is not None and yielded >= max_frames:
                    break
                preview = (yielded % preview_stride == 0 if estimated > 0 else yielded < 12)
                yield frame_idx, frame_idx / fps, frame, preview
                yielded += 1
            frame_idx += 1
        if not frame_idx:
            raise ValueError('视频中未读取到有效帧')
    finally:
        cap.release()


def _tracker_node_ids(executor) -> List[str]:
    ids: List[str] = []
    for node_id, algo in (getattr(executor, 'algorithms', None) or {}).items():
        script_path = str(getattr(algo, 'script_path', '') or '')
        if 'object_tracker.py' in script_path or 'loiter_analyzer.py' in script_path:
            ids.append(node_id)
    return ids


def _new_tracking_accumulator(node_id: str, node_name: str, backend: str) -> Dict[str, Any]:
    return {
        'node_id': node_id,
        'node_name': node_name,
        'backend': backend,
        'model_contract': None,
        'total_frames': 0,
        'unique_track_ids': set(),
        'max_active_tracks': 0,
        'appearance_matches': 0,
        'motion_matches': 0,
        'low_score_matches': 0,
        'occlusion_recoveries': 0,
        'reactivations': 0,
        'rejected_overlaps': 0,
        'crop_rejected_total': 0,
        'crop_rejected_reasons': {},
        'degraded_frames': 0,
        'degraded_reasons': {},
        'scene_cuts': 0,
        'gap_resets': 0,
        'inference_ms_samples': [],
    }


def _update_tracking_accumulator(acc: Dict[str, Any], cached: Dict[str, Any]) -> None:
    result_obj = (cached or {}).get('result') or {}
    metadata = result_obj.get('metadata') or {}
    if not isinstance(metadata, dict):
        return
    if metadata.get('execution_state') == 'skipped':
        return
    acc['total_frames'] += 1
    if metadata.get('backend'):
        acc['backend'] = metadata['backend']
    if metadata.get('reid_model_contract'):
        acc['model_contract'] = metadata['reid_model_contract']
    for det in result_obj.get('detections') or []:
        if isinstance(det, dict) and det.get('track_id') is not None:
            acc['unique_track_ids'].add(int(det['track_id']))
    track_count = int(metadata.get('track_count') or 0)
    if track_count > acc['max_active_tracks']:
        acc['max_active_tracks'] = track_count
    if metadata.get('scene_cut'):
        acc['scene_cuts'] += 1
    if metadata.get('gap_resets') is not None:
        acc['gap_resets'] = max(acc['gap_resets'], int(metadata.get('gap_resets') or 0))
    degraded_reason = metadata.get('reid_degraded_reason')
    if degraded_reason:
        acc['degraded_frames'] += 1
        key = str(degraded_reason)
        acc['degraded_reasons'][key] = acc['degraded_reasons'].get(key, 0) + 1
    telemetry = metadata.get('reid_telemetry')
    if isinstance(telemetry, dict):
        acc['appearance_matches'] += int(telemetry.get('appearance_matches') or 0)
        acc['motion_matches'] += int(telemetry.get('motion_matches') or 0)
        acc['low_score_matches'] += int(telemetry.get('low_score_matches') or 0)
        acc['occlusion_recoveries'] += int(telemetry.get('occlusion_recoveries') or 0)
        acc['reactivations'] += int(telemetry.get('reactivations') or 0)
        acc['rejected_overlaps'] += int(telemetry.get('rejected_overlaps') or 0)
        acc['crop_rejected_total'] += int(telemetry.get('reid_crop_rejected') or 0)
        for reason, count in (telemetry.get('reid_crop_rejected_reasons') or {}).items():
            acc['crop_rejected_reasons'][str(reason)] = (
                acc['crop_rejected_reasons'].get(str(reason), 0) + int(count or 0)
            )
        inf_ms = telemetry.get('reid_inference_ms')
        if isinstance(inf_ms, (int, float)) and math.isfinite(inf_ms):
            acc['inference_ms_samples'].append(float(inf_ms))
        if telemetry.get('session_unique_tracks'):
            acc['session_unique_tracks'] = max(
                int(acc.get('session_unique_tracks') or 0),
                int(telemetry['session_unique_tracks']),
            )


def _finalize_tracking_summary(accumulators: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    summaries: List[Dict[str, Any]] = []
    for acc in accumulators.values():
        total = acc['total_frames']
        samples = sorted(acc['inference_ms_samples'])
        avg_ms = round(sum(samples) / len(samples), 2) if samples else None
        p95_ms = round(samples[min(len(samples) - 1, int(0.95 * len(samples)))], 2) if samples else None
        unique_tracks = max(len(acc['unique_track_ids']), int(acc.get('session_unique_tracks') or 0))
        summaries.append({
            'node_id': acc['node_id'],
            'node_name': acc['node_name'],
            'backend': acc['backend'],
            'model_contract': acc['model_contract'],
            'total_frames': total,
            'unique_track_ids': unique_tracks,
            'max_active_tracks': acc['max_active_tracks'],
            'appearance_matches': acc['appearance_matches'],
            'motion_matches': acc['motion_matches'],
            'low_score_matches': acc['low_score_matches'],
            'occlusion_recoveries': acc['occlusion_recoveries'],
            'reactivations': acc['reactivations'],
            'rejected_overlaps': acc['rejected_overlaps'],
            'crop_rejected_total': acc['crop_rejected_total'],
            'crop_rejected_reasons': acc['crop_rejected_reasons'],
            'degraded_frames': acc['degraded_frames'],
            'degraded_ratio': round(acc['degraded_frames'] / total, 4) if total > 0 else 0.0,
            'degraded_reasons': acc['degraded_reasons'],
            'scene_cuts': acc['scene_cuts'],
            'gap_resets': acc['gap_resets'],
            'avg_reid_inference_ms': avg_ms,
            'p95_reid_inference_ms': p95_ms,
        })
    return summaries


def _run_video_test(workflow: Workflow, video_rel_path: str, video_abs_path: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    from app.core.workflow_executor import WorkflowExecutor

    executor = WorkflowExecutor(workflow.id, test_mode=True)
    try:
        return _collect_video_test(workflow, executor, video_rel_path, video_abs_path)
    finally:
        executor.cleanup()


def _collect_video_test(workflow, executor, video_rel_path, video_abs_path):
    counting = bool(executor.counting_inputs)
    tracker_nodes = _tracker_node_ids(executor)
    continuous_tracking = counting or bool(tracker_nodes)
    if continuous_tracking:
        source_fps = getattr(workflow.video_source, 'source_fps', ANALYSIS_TARGET_FPS)
        sampled_frames = _iter_counting_frames(
            video_abs_path,
            get_video_decode_config().analysis_fps_for_source(source_fps),
            max_frames=None if counting else 180,
        )
    else:
        sampled_frames = ((*sample, True) for sample in _sample_video_frames(video_abs_path, max_samples=12))

    frame_results: List[Dict[str, Any]] = []
    detection_images: List[Dict[str, Any]] = []
    crossings = []
    gate_counts = {}
    if counting:
        for node_id in executor.counting_inputs:
            for gate in executor.algorithms[node_id].config.get('counting_gates', []):
                gate_counts[node_id, gate['gate_id']] = {
                    'node_id': node_id, 'gate_id': gate['gate_id'], 'gate_name': gate['name'],
                    'in_count': 0, 'out_count': 0,
                }
    tracking_accumulators = {
        node_id: _new_tracking_accumulator(
            node_id,
            str((executor.algorithm_datamap.get(node_id) or {}).get('name') or node_id),
            str(executor.algorithms[node_id].config.get('backend') or 'iou'),
        )
        for node_id in tracker_nodes
    }
    processed_frames = detected_frames = total_detections = 0

    best_result: Optional[Dict[str, Any]] = None
    best_score = -1

    total_start = time.time()

    for index, (frame_idx, second, frame_bgr, preview) in enumerate(sampled_frames, start=1):
        frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        if continuous_tracking:
            frame_result = executor.test_execute(frame_rgb, frame_bgr, replay_timestamp=second, capture_image=preview)
            if counting:
                for node_id in executor.counting_inputs:
                    cached = executor.node_results_cache.get(node_id) or {}
                    metadata = (cached.get('result') or {}).get('metadata') or {}
                    for event in metadata.get('crossing_events', []):
                        key = node_id, event['gate_id']
                        counts = gate_counts[key]
                        counts[f"{event['direction']}_count"] += 1
                        crossings.append({'node_id': node_id, **event})
            for node_id, acc in tracking_accumulators.items():
                _update_tracking_accumulator(acc, executor.node_results_cache.get(node_id) or {})
        else:
            frame_result = executor.test_execute(frame_rgb, frame_bgr)

        det_count = _extract_detection_count(frame_result)
        triggered = _extract_alert_triggered(frame_result)
        processed_frames += 1
        detected_frames += int(det_count > 0)
        total_detections += det_count
        if not preview:
            continue

        # 优先使用测试执行生成的带框图，若没有则回退到原始抽样帧
        frame_rel_path = _extract_best_result_image(frame_result)
        if not frame_rel_path:
            frame_rel_path = _save_bgr_image(workflow.id, frame_bgr, prefix=f'video_frame_{index:02d}')
        detection_images.append({
            'image_path': frame_rel_path,
            'timestamp': second,
            'detection_time': datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S'),
            'frame_index': frame_idx,
            'detection_count': det_count,
            'alert_triggered': triggered,
        })

        frame_results.append({
            'frame_index': frame_idx,
            'second': round(second, 3),
            'success': bool(frame_result.get('success', False)),
            'detection_count': det_count,
            'alert_triggered': triggered,
            'image_path': frame_rel_path,
        })

        score = det_count * 2 + (1 if triggered else 0)
        if score > best_score:
            best_score = score
            best_result = frame_result

    execution_time = int((time.time() - total_start) * 1000)

    if best_result is None:
        best_result = {
            'success': False,
            'nodes': [],
            'logs': [],
            'error': '视频抽样帧执行失败'
        }

    response = {
        'success': bool(best_result.get('success', False)),
        'media_type': 'video',
        'workflow_id': workflow.id,
        'workflow_name': workflow.name,
        'execution_time': execution_time,
        'nodes': best_result.get('nodes', []),
        'logs': best_result.get('logs', []),
        'video_summary': {
            'video_path': video_rel_path,
            'sampled_frames': processed_frames,
            'detected_frames': detected_frames,
            'total_detections': total_detections,
            'frames': frame_results,
        },
        'message': f"视频测试完成：抽样 {processed_frames} 帧，命中 {detected_frames} 帧",
    }
    if best_result.get('error'):
        response['error'] = best_result['error']
    if counting:
        response['video_summary']['people_counts'] = list(gate_counts.values())
        response['video_summary']['crossing_events'] = crossings
    if tracking_accumulators:
        response['video_summary']['tracking_summary'] = _finalize_tracking_summary(tracking_accumulators)

    return response, detection_images


def execute_workflow_test(workflow_id, media_type, media_path):
    try:
        workflow_id = int(workflow_id)
    except (TypeError, ValueError) as exc:
        raise AlgorithmTestInputError('无效的工作流 ID') from exc
    try:
        workflow = Workflow.get_by_id(workflow_id)
    except Workflow.DoesNotExist as exc:
        raise AlgorithmTestInputError('工作流不存在', status_code=404) from exc

    if media_type not in ('image', 'video'):
        raise AlgorithmTestInputError('不支持的测试文件类型')
    if not isinstance(media_path, str):
        raise AlgorithmTestInputError('无效的测试文件路径')
    expected_dir = Path('workflow_test', f'workflow_{workflow_id}')
    root = Path(VIDEO_SAVE_PATH).resolve()
    relative = Path(media_path)
    absolute = (root / relative).resolve()
    if (
        not relative.is_relative_to(expected_dir)
        or not absolute.is_relative_to(root / expected_dir)
        or not absolute.is_file()
    ):
        raise AlgorithmTestInputError('无效的测试文件路径')

    if media_type == 'image':
        result, detection_images = _run_image_test(workflow, absolute)
    else:
        result, detection_images = _run_video_test(workflow, media_path, str(absolute))

    return {'result': _json_safe(result), 'detection_images': detection_images}
