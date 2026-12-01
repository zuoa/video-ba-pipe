"""
工作流测试 API - 将编排测试提交给推理 Worker
用于在 Web UI 中测试工作流配置，并保存测试结果（独立于 Alert）
"""
import base64
import json
import os
import shutil
import traceback
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List, Optional

from flask import jsonify, request

from app import logger
from app.config import VIDEO_SAVE_PATH
from app.core.database_models import Workflow, VideoSource, WorkflowTestResult
from app.core.algorithm_test_service import submit_algorithm_test
from app.core.workflow_test_execution import _extract_best_result_image, _extract_detection_count
from app.core.license_service import LicenseError, ensure_workflow_entitled
from app.core.public_media_config import (
    add_public_media_urls_to_detection_images,
    build_public_media_url,
    get_public_media_config,
)
from app.web.api.auth import require_auth, require_resource_owner, apply_owner_scope, is_admin_user


def _safe_fromisoformat(value: str) -> Optional[datetime]:
    """兼容 ISO 时间字符串解析（含 Z 后缀）"""
    if not value:
        return None
    try:
        normalized = value.replace('Z', '+00:00')
        dt = datetime.fromisoformat(normalized)
        # 数据库存储为本地时区的 naive datetime，查询条件也统一转换为本地 naive。
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _build_video_relative_path(workflow_id: int, ext: str = '.mp4') -> str:
    now = datetime.now()
    date_dir = now.strftime('%Y%m%d')
    ts = now.strftime('%H%M%S_%f')
    rel_dir = os.path.join('workflow_test', f'workflow_{workflow_id}', date_dir)
    os.makedirs(os.path.join(VIDEO_SAVE_PATH, rel_dir), exist_ok=True)
    clean_ext = ext if ext.startswith('.') else f'.{ext}'
    return os.path.join(rel_dir, f'test_{ts}{clean_ext.lower()}')


def _submit_image_test(workflow_id, image_stream):
    directory = Path(VIDEO_SAVE_PATH, 'workflow_test', f'workflow_{workflow_id}')
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory, prefix='.image_') as temp_dir:
        staged = Path(temp_dir, 'input')
        with staged.open('wb') as image_file:
            shutil.copyfileobj(image_stream, image_file)
        return submit_algorithm_test({
            'kind': 'workflow',
            'workflow_id': workflow_id,
            'media_type': 'image',
            'media_path': os.path.relpath(staged, VIDEO_SAVE_PATH),
        })


def _extract_source_from_workflow(workflow: Workflow) -> Optional[VideoSource]:
    """从工作流 source 节点中提取视频源（测试记录可为空）"""
    try:
        workflow_data = workflow.data_dict or {}
        for node in workflow_data.get('nodes', []):
            node_type = (node.get('type') or node.get('data', {}).get('type') or '').lower()
            if node_type not in ('source', 'videosource', 'video_source'):
                continue

            source_id = (
                node.get('dataId')
                or node.get('data_id')
                or node.get('videoSourceId')
                or node.get('data', {}).get('videoSourceId')
                or node.get('data', {}).get('dataId')
                or node.get('data', {}).get('data_id')
            )
            if not source_id:
                continue

            try:
                return VideoSource.get_by_id(int(source_id))
            except Exception:
                logger.warning(f"[WorkflowTest] 工作流 {workflow.id} source_id={source_id} 无效")
                return None
    except Exception as e:
        logger.warning(f"[WorkflowTest] 解析工作流 source 节点失败: {e}")

    return None


def _build_result_message(result: Dict[str, Any], media_type: str) -> str:
    if not result.get('success', False):
        return result.get('error') or '测试失败'

    if media_type == 'video':
        summary = result.get('video_summary') or {}
        sampled = summary.get('sampled_frames', 0)
        detected_frames = summary.get('detected_frames', 0)
        total_detections = summary.get('total_detections', 0)
        return f"视频测试完成：抽样 {sampled} 帧，命中 {detected_frames} 帧，总检测 {total_detections}"

    detection_count = _extract_detection_count(result)
    return f"图片测试完成：检测数量 {detection_count}"


def _persist_test_record(
    workflow: Workflow,
    media_type: str,
    result_payload: Dict[str, Any],
    execution_time_ms: int,
    image_path: Optional[str] = None,
    image_ori_path: Optional[str] = None,
    video_path: Optional[str] = None,
    detection_images: Optional[List[Dict[str, Any]]] = None,
    window_stats: Optional[Dict[str, Any]] = None,
) -> WorkflowTestResult:
    """保存测试记录，不写入 Alert 表"""
    source = _extract_source_from_workflow(workflow)

    success = bool(result_payload.get('success', False))
    detection_count = _extract_detection_count(result_payload)

    if media_type == 'video':
        summary = result_payload.get('video_summary') or {}
        detection_count = max(
            detection_count,
            int(summary.get('detected_frames', 0) or 0),
            int(summary.get('total_detections', 0) or 0),
        )

    alert_level = 'info' if success else 'error'
    alert_type = 'workflow_test_video' if media_type == 'video' else 'workflow_test_image'
    alert_message = _build_result_message(result_payload, media_type)

    return WorkflowTestResult.create(
        workflow=workflow,
        video_source=source,
        test_time=datetime.now(),
        media_type=media_type,
        success=success,
        execution_time_ms=execution_time_ms,
        alert_type=alert_type,
        alert_level=alert_level,
        alert_message=alert_message,
        alert_image=image_path,
        alert_image_ori=image_ori_path,
        alert_video=video_path,
        detection_count=detection_count,
        window_stats=json.dumps(window_stats, ensure_ascii=False) if window_stats else None,
        detection_images=json.dumps(detection_images, ensure_ascii=False) if detection_images else None,
        result_json=json.dumps(result_payload, ensure_ascii=False, default=str),
        created_by=getattr(workflow, 'created_by', getattr(source, 'created_by', 'admin')),
    )


def register_workflow_test_api(app):
    """注册工作流测试 API 路由"""

    @app.route('/api/workflows/<int:workflow_id>/test', methods=['POST'])
    @require_auth
    def test_workflow(workflow_id):
        """
        测试工作流执行（支持图片与视频）

        支持两种请求方式：
        1) JSON（兼容旧版）
           { "image": "base64..." }
        2) multipart/form-data
           - media: 上传文件（image/* 或 video/*）
        """
        try:
            try:
                workflow = Workflow.get_by_id(workflow_id)
            except Workflow.DoesNotExist:
                return jsonify({'error': f'工作流 {workflow_id} 不存在'}), 404

            owner_response = require_resource_owner(workflow)
            if owner_response:
                return owner_response

            try:
                ensure_workflow_entitled(workflow)
            except LicenseError as exc:
                return jsonify({'success': False, **exc.to_dict()}), 403

            source = _extract_source_from_workflow(workflow)
            if source is not None:
                source_owner_response = require_resource_owner(source)
                if source_owner_response:
                    return source_owner_response

            media_type = 'image'
            video_path = None
            window_stats = None
            if 'media' in request.files:
                media_file = request.files['media']
                if not media_file or not media_file.filename:
                    return jsonify({'error': '缺少上传文件'}), 400
                if not media_file.stream.read(1):
                    return jsonify({'error': '上传文件为空'}), 400
                media_file.stream.seek(0)

                suffix = Path(media_file.filename).suffix.lower()
                content_type = (media_file.content_type or '').lower()
                is_video = content_type.startswith('video/') or suffix in {
                    '.mp4', '.avi', '.mov', '.mkv', '.webm', '.flv', '.wmv', '.m4v'
                }
                is_image = content_type.startswith('image/') or suffix in {
                    '.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tiff', '.gif'
                }

                if is_video:
                    media_type = 'video'
                    video_path = _build_video_relative_path(workflow_id, ext=suffix or '.mp4')
                    media_file.save(os.path.join(VIDEO_SAVE_PATH, video_path))
                    body, status = submit_algorithm_test({
                        'kind': 'workflow',
                        'workflow_id': workflow_id,
                        'media_type': 'video',
                        'media_path': video_path,
                    })
                elif is_image:
                    body, status = _submit_image_test(workflow_id, media_file.stream)
                else:
                    return jsonify({'error': f'不支持的文件类型: {content_type or suffix or "unknown"}'}), 400
            else:
                data = request.get_json(silent=True)
                image_base64 = data.get('image') if isinstance(data, dict) else None
                if not isinstance(image_base64, str) or not image_base64:
                    return jsonify({'error': '缺少图片数据'}), 400
                if image_base64.startswith('data:image'):
                    image_base64 = image_base64.partition(',')[2]
                try:
                    image_bytes = base64.b64decode(image_base64)
                except ValueError:
                    return jsonify({'error': '图片数据格式不正确'}), 400
                if not image_bytes:
                    return jsonify({'error': '缺少图片数据'}), 400
                body, status = _submit_image_test(workflow_id, BytesIO(image_bytes))

            if status != 200:
                return jsonify(body), status

            result_payload = body['result']
            detection_images = body['detection_images']
            image_path = _extract_best_result_image(result_payload)
            image_ori_path = None
            if detection_images:
                first_image = detection_images[0]
                image_path = image_path or first_image.get('image_path')
                image_ori_path = first_image.get('image_ori_path') or first_image.get('image_path')
            elif image_path:
                image_ori_path = image_path

            if media_type == 'video':
                summary = result_payload.get('video_summary') or {}
                window_stats = {
                    'sampled_frames': summary.get('sampled_frames', 0),
                    'detected_frames': summary.get('detected_frames', 0),
                    'total_detections': summary.get('total_detections', 0),
                }
                if summary.get('tracking_summary'):
                    window_stats['tracking_summary'] = summary['tracking_summary']

            # ========== 落库（独立测试表） ==========
            execution_time_ms = int(result_payload.get('execution_time') or 0)
            test_record = _persist_test_record(
                workflow=workflow,
                media_type=media_type,
                result_payload=result_payload,
                execution_time_ms=execution_time_ms,
                image_path=image_path,
                image_ori_path=image_ori_path,
                video_path=video_path,
                detection_images=detection_images,
                window_stats=window_stats,
            )

            result_payload['test_record_id'] = test_record.id
            result_payload['media_type'] = media_type
            result_payload['alert_image'] = image_path
            result_payload['alert_image_ori'] = image_ori_path
            result_payload['alert_video'] = video_path
            result_payload['detection_images'] = detection_images

            return jsonify(result_payload)

        except Exception as e:
            logger.error(f"工作流测试失败: {e}")
            logger.error(traceback.format_exc())
            return jsonify({
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc()
            }), 500

    @app.route('/api/workflow-test-results', methods=['GET'])
    @require_auth
    def get_workflow_test_results():
        """获取工作流测试结果列表（类似 Alert 中心，但独立数据源）"""
        try:
            page = max(int(request.args.get('page', 1)), 1)
            per_page = max(min(int(request.args.get('per_page', 20)), 100), 1)
            workflow_id = request.args.get('workflow_id')
            media_type = request.args.get('media_type')
            start_time = request.args.get('start_time')
            end_time = request.args.get('end_time')

            query = WorkflowTestResult.select()
            if not is_admin_user():
                query = apply_owner_scope(query, WorkflowTestResult)

            if workflow_id:
                query = query.where(WorkflowTestResult.workflow == int(workflow_id))
            if media_type:
                query = query.where(WorkflowTestResult.media_type == media_type)

            start_dt = _safe_fromisoformat(start_time) if start_time else None
            end_dt = _safe_fromisoformat(end_time) if end_time else None

            if start_dt:
                query = query.where(WorkflowTestResult.test_time >= start_dt)
            if end_dt:
                query = query.where(WorkflowTestResult.test_time <= end_dt)

            total = query.count()
            total_pages = (total + per_page - 1) // per_page if total > 0 else 1
            offset = (page - 1) * per_page

            records = query.order_by(WorkflowTestResult.test_time.desc()).limit(per_page).offset(offset)

            data = []
            media_config = get_public_media_config()
            for r in records:
                workflow = r.workflow
                source = r.video_source
                data.append({
                    'id': r.id,
                    'task_id': source.id if source else 0,
                    'source_id': source.id if source else None,
                    'source_name': source.name if source else None,
                    'workflow_id': workflow.id if workflow else None,
                    'workflow_name': workflow.name if workflow else None,
                    'alert_time': r.test_time.isoformat() if r.test_time else None,
                    'alert_type': r.alert_type,
                    'alert_level': r.alert_level,
                    'alert_message': r.alert_message,
                    'alert_image': r.alert_image,
                    'alert_image_url': build_public_media_url('image', r.alert_image, config=media_config),
                    'alert_image_ori': r.alert_image_ori,
                    'alert_image_ori_url': build_public_media_url('image', r.alert_image_ori, config=media_config),
                    'alert_video': r.alert_video,
                    'alert_video_url': build_public_media_url('video', r.alert_video, config=media_config),
                    'detection_count': r.detection_count,
                    'detection_images': add_public_media_urls_to_detection_images(
                        r.detection_images,
                        config=media_config,
                    ),
                    'window_stats': r.window_stats,
                    'media_type': r.media_type,
                    'success': r.success,
                    'execution_time_ms': r.execution_time_ms,
                    'result_json': r.result_json,
                })

            return jsonify({
                'data': data,
                'pagination': {
                    'page': page,
                    'per_page': per_page,
                    'total': total,
                    'total_pages': total_pages,
                }
            })

        except Exception as e:
            logger.error(f"获取工作流测试结果失败: {e}")
            logger.error(traceback.format_exc())
            return jsonify({'error': str(e)}), 500
