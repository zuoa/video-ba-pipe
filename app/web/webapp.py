import os
import base64
import re
from datetime import datetime
from pathlib import Path
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from werkzeug.utils import secure_filename
import subprocess
import json
import threading
import time

from flask import Flask, jsonify, request, render_template, redirect, send_file, abort, Response
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from app.core.alert_query import apply_alert_filters, parse_alert_filters
from app.core.alert_stats import (
    build_alert_trend,
    get_alert_period_spec,
    query_alert_channel_stats,
    query_alert_daily_trend,
    query_alert_trend,
)
from app.core.database_models import Algorithm, VideoSource, Alert, AlertReview, MLModel, SourceHealthLog, Workflow
from app.core.database_models import db
from app.config import (
    ANALYSIS_TARGET_FPS,
    ALGORITHM_TEST_MAX_IMAGE_BYTES,
    FRAME_SAVE_PATH,
    SNAPSHOT_SAVE_PATH,
    DETECTION_SNAPSHOT_SAVE_PATH,
    DEFAULT_DECODE_HEIGHT,
    DEFAULT_DECODE_WIDTH,
    VIDEO_SAVE_PATH,
    MODEL_SAVE_PATH,
    VIDEO_SOURCE_PATH,
    DEVICE_MODEL_CODE,
    SOURCE_ROTATION_DRAIN_GRACE_SECONDS,
    SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS,
)
from app.core.message_queue_publisher import (
    reload_message_queue_publishers,
)
from app.core.alert_delivery import (
    enqueue_alert_delivery,
    get_delivery_stats,
    retry_failed_deliveries,
)
from app.core.object_storage import test_minio_storage, test_object_storage
from app.core.message_queue_config import (
    get_message_queue_config,
    normalize_message_queue_config,
    save_message_queue_config,
)
from app.core.message_queue_admin import save_legacy_rabbitmq_config
from app.core.mqtt_config import (
    get_mqtt_config,
    normalize_mqtt_config,
    save_mqtt_config,
    test_mqtt_connection,
)
from app.core.http_delivery_config import (
    get_http_delivery_config,
    normalize_http_delivery_config,
    save_http_delivery_config,
    validate_http_delivery_config,
)
from app.core.http_delivery_publisher import test_http_delivery_connection
from app.core.rabbitmq_config import (
    get_rabbitmq_config,
    normalize_rabbitmq_config,
    save_rabbitmq_config,
    test_rabbitmq_connection,
)
from app.core.vl_validator import get_vl_service_config, save_vl_service_config
from app.core.source_rotation import (
    estimate_rotation_revisit_seconds,
    get_source_rotation_config,
    save_source_rotation_config,
)
from app.core.source_start_request import queue_source_start
from app.core.source_stream_switch import (
    clear_deferred_stream_switch,
    defer_stream_switch,
)
from app.core.alert_media_cleaner import directory_usage_bytes
from app.core.recording_storage_config import (
    get_recording_storage_config,
    save_recording_storage_config,
)
from app.core.video_decode_config import (
    load_video_decode_config,
    save_video_decode_config,
)
from app.core.face_settings import (
    available_face_inference_backends,
    load_face_recognition_config,
    save_face_recognition_config,
)
from app.core.storage_pressure import measure_storage_pressure
from app.core.ops_notification_config import (
    get_ops_notification_config,
    normalize_ops_notification_config,
    save_ops_notification_config,
)
from app.core.public_media_config import (
    add_public_media_urls_to_detection_images,
    build_public_media_url,
    get_public_media_config,
    normalize_public_media_config,
    save_public_media_config,
    verify_public_media_signature,
)
from app.core.node_identity import get_node_identity
from app.core.license_service import (
    LicenseError,
    ensure_resource_entitled,
    quota_capacity,
    runtime_entitlements,
)
from app.core.inference_resource_config import (
    detect_inference_capabilities,
    effective_inference_resource_config,
    get_inference_resource_status,
    load_inference_resource_config,
    save_inference_resource_config,
)
from app.core.dingtalk_notifier import (
    send_dingtalk_text,
    validate_dingtalk_webhook_url,
)
from app.core.vl_algorithm_config import normalize_vl_algorithm_config
from app.core.ocr_algorithm_config import (
    is_ocr_algorithm_runtime_available,
    normalize_ocr_algorithm_config,
    ocr_models_backend_family,
)
from app.core.cascade_algorithm_config import (
    cascade_model_ids,
    normalize_cascade_algorithm_config,
)
from app.core.ocr_runtime import (
    get_ocr_runtime_status,
    is_ocr_runtime_available,
    ocr_runtime_payload,
)
from app.core.workflow_runtime import (
    extract_source_id_from_workflow_data,
    workflow_references_algorithm,
)
from app.core.algorithm_test_service import (
    fetch_accelerator_metrics,
    fetch_face_runtime_capabilities,
    fetch_local_video_devices,
    fetch_source_health,
    fetch_worker_health,
    probe_local_video_device,
    submit_algorithm_test,
)
from app.core.window_detector import get_window_detector
from app.core.video_probe import normalize_video_codec
from app.core.video_source_types import (
    canonicalize_v4l2_device_path,
    get_effective_source_type,
    infer_video_source_type,
    is_v4l2_source,
    normalize_source_config,
    serialize_source_config,
    supports_webrtc_preview,
    validate_v4l2_device_path,
)
from app.core.system_metrics import collect_system_metrics
from app.setup_database import verify_database_schema
from app.version import get_app_version
from app.branding import get_company_name

app = Flask(__name__, template_folder='templates', static_folder='static')
CORS(
    app,
    resources={
        r"/api/*": {"origins": "*"},
        r"/media/*": {"origins": "*"},
        r"/openapi/*": {"origins": "*"},
    },
)
app.config['JSON_AS_ASCII'] = False
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024 * 1024  # 1GB for large model files


@app.before_request
def open_db_connection():
    if db.is_closed():
        db.connect(reuse_if_open=True)


@app.teardown_appcontext
def close_db_connection(_exception):
    if not db.is_closed():
        db.close()


@app.after_request
def audit_system_setting_updates(response):
    if (
        request.method == 'PUT'
        and request.path.startswith('/api/system/')
        and request.path.endswith('-config')
        and getattr(request, 'user', None)
    ):
        from app.core.audit_log import record_audit_log

        setting_name = request.path.rsplit('/', 1)[-1]
        record_audit_log(
            'system_setting.update',
            status='success' if response.status_code < 400 else 'failure',
            target_type='system_setting',
            target_name=setting_name,
            details={'path': request.path, 'http_status': response.status_code},
        )
    return response

# 数据库迁移由独立 db-init 阶段执行；Web 进程只校验，不在多 worker 中修改 schema。
try:
    verify_database_schema()
    app.logger.info("数据库结构校验完成")
except Exception as e:
    # 数据库结构不完整时继续提供 HTTP 服务会把启动故障扩散为随机 500，
    # 并可能让后台任务写入半迁移状态。让进程失败，由编排器按策略重启。
    app.logger.exception("数据库初始化失败，拒绝启动: %s", e)
    raise


@app.route('/api/health/ready', methods=['GET'])
def readiness_probe():
    """Report readiness only while the API can execute a database query."""
    try:
        cursor = db.execute_sql('SELECT 1')
        try:
            cursor.fetchone()
        finally:
            cursor.close()
    except Exception:
        app.logger.warning('Readiness probe failed: database is unavailable', exc_info=True)
        return jsonify({'status': 'unavailable'}), 503
    return jsonify({'status': 'ready'})

# ========== 注册认证API ==========
from app.web.api.auth import (
    auth_bp,
    require_auth,
    require_admin,
    apply_owner_scope,
    require_resource_owner,
    current_username,
    is_admin_user,
)
app.register_blueprint(auth_bp)

from app.web.api.faces import faces_bp
app.register_blueprint(faces_bp)
from app.web.api.reid import reid_bp
app.register_blueprint(reid_bp)
from app.web.api.audit_logs import audit_logs_bp
app.register_blueprint(audit_logs_bp)


def serialize_algorithm(algorithm, runtime_allowed=None):
    ext_config = dict(algorithm.ext_config if hasattr(algorithm, 'ext_config') else {})
    algorithm_type = ext_config.get('algorithm_type') or 'script'
    if algorithm_type == 'vl':
        vl_config = dict(ext_config.get('vl_config') or {})
        api_key = vl_config.pop('api_key', '')
        vl_config['api_key_configured'] = bool(api_key)
        ext_config['vl_config'] = vl_config
    payload = {
        'id': algorithm.id,
        'name': algorithm.name,
        'description': algorithm.description,
        'script_path': algorithm.script_path,
        'script_config': algorithm.script_config,
        'enabled_hooks': algorithm.enabled_hooks,
        'created_at': algorithm.created_at.isoformat() if algorithm.created_at else None,
        'updated_at': algorithm.updated_at.isoformat() if algorithm.updated_at else None,
        'created_by': getattr(algorithm, 'created_by', 'admin'),
        'algorithm_type': algorithm_type,
        'runtime_available': is_ocr_algorithm_runtime_available(ext_config),
        **ext_config,
    }
    if runtime_allowed is not None:
        payload['license_runtime_allowed'] = bool(runtime_allowed)
    return payload


def _forward_algorithm_test(image_file, job):
    image_bytes = image_file.read(ALGORITHM_TEST_MAX_IMAGE_BYTES + 1)
    if not image_bytes:
        return {'success': False, 'error': '没有上传图片'}, 400
    if len(image_bytes) > ALGORITHM_TEST_MAX_IMAGE_BYTES:
        return {'success': False, 'error': '测试图片过大'}, 413
    job['image_base64'] = base64.b64encode(image_bytes).decode('ascii')
    return submit_algorithm_test(job)


def _bump_active_workflows_for_algorithm(algorithm_id):
    """让 orchestrator 发现算法依赖变化并重启对应的活动 source host。"""
    affected_ids = []
    now = datetime.now()
    query = Workflow.select().where(
        (Workflow.is_active == True) & (Workflow.is_template == False)
    )
    for workflow in query:
        if not workflow_references_algorithm(workflow.data_dict, algorithm_id):
            continue
        workflow.config_version = int(workflow.config_version or 0) + 1
        workflow.updated_at = now
        workflow.save(only=[Workflow.config_version, Workflow.updated_at])
        affected_ids.append(workflow.id)
    return affected_ids


def serialize_video_source(source, runtime_allowed=None):
    source_type = get_effective_source_type(source)
    source_config = (
        normalize_source_config(
            source_type,
            getattr(source, 'source_config_json', None),
        )
        if source_type == 'v4l2'
        else {}
    )
    payload = {
        'id': source.id,
        'name': source.name,
        'enabled': source.enabled,
        'source_code': source.source_code,
        'source_type': source_type,
        'source_url': source.source_url,
        'source_config': source_config,
        'source_decode_width': source.source_decode_width,
        'source_decode_height': source.source_decode_height,
        'source_fps': source.source_fps,
        'source_codec': getattr(source, 'source_codec', 'unknown'),
        'decode_keyframes_only': getattr(source, 'decode_keyframes_only', None),
        'webrtc_preview_supported': supports_webrtc_preview(source),
        'buffer_name': source.buffer_name,
        'status': source.status,
        'decoder_pid': source.decoder_pid,
        'created_by': getattr(source, 'created_by', 'admin'),
    }
    if runtime_allowed is not None:
        payload['license_runtime_allowed'] = bool(runtime_allowed)
    return payload


def _find_conflicting_v4l2_source(device_path: str, exclude_source_id=None):
    target_real = canonicalize_v4l2_device_path(device_path)
    if not target_real:
        return None
    for existing in VideoSource.select().where(VideoSource.enabled == True):
        if exclude_source_id is not None and existing.id == exclude_source_id:
            continue
        if not is_v4l2_source(existing):
            continue
        if canonicalize_v4l2_device_path(existing.source_url) == target_real:
            return existing
    return None

# ========== API 端点 ==========

# Plugin API
@app.route('/api/plugins/modules', methods=['GET'])
@require_auth
def list_plugin_modules():
    """
    返回可用的插件模块列表
    返回当前内置算法插件。
    """
    ocr_capability = ocr_runtime_payload()
    modules = ['script_algorithm', 'vl_algorithm']
    if ocr_capability['available']:
        modules.append('ocr_algorithm')
    return jsonify({
        'modules': modules,
        'capabilities': {
            'ocr': ocr_capability,
        },
    })


@app.route('/api/system/info', methods=['GET'])
@require_auth
def get_system_info():
    node_identity = get_node_identity()
    capabilities = detect_inference_capabilities()
    api_version = get_app_version()
    worker_payload, worker_status = fetch_worker_health()
    worker_version = (
        worker_payload.get('app_version')
        if worker_status == 200 and worker_payload.get('success')
        else None
    )
    if worker_version:
        worker_version_status = 'ready'
    elif worker_status == 200 and worker_payload.get('success'):
        # Supports rolling upgrades from workers whose health response did not
        # expose a version yet.
        worker_version_status = 'unknown'
    else:
        worker_version_status = 'unavailable'
    return jsonify({
        'success': True,
        # Keep the legacy field for older frontends.
        'version': api_version,
        'service_versions': {
            'api': {
                'version': api_version,
                'status': 'ready',
            },
            'worker': {
                'version': worker_version,
                'status': worker_version_status,
            },
        },
        'company_name': get_company_name(),
        'node_id': node_identity['node_id'],
        'node_id_source': node_identity['source'],
        'hostname': node_identity['hostname'],
        'device_model_code': DEVICE_MODEL_CODE,
        'platform': capabilities.get('platform'),
        'machine': capabilities.get('machine'),
        'device_model': capabilities.get('device_model'),
    })


@app.route('/api/system/metrics', methods=['GET'])
@require_auth
def get_system_metrics():
    try:
        metrics = collect_system_metrics()
        worker_payload, worker_status = fetch_accelerator_metrics()
        worker_metrics = worker_payload.get('data')
        if worker_status == 200 and isinstance(worker_metrics, dict):
            metrics['gpus'] = list(worker_metrics.get('gpus') or [])
            metrics['npus'] = list(worker_metrics.get('npus') or [])
            metrics['accelerator_metrics_source'] = 'worker'
            metrics['accelerator_metrics_error'] = None
        else:
            metrics['accelerator_metrics_source'] = 'local_fallback'
            metrics['accelerator_metrics_error'] = worker_payload.get('error')
        return jsonify({
            'success': True,
            'data': metrics,
        })
    except Exception as e:
        app.logger.error(f"采集系统状态失败: {e}")
        return jsonify({
            'success': False,
            'error': '无法读取当前机器的系统状态',
        }), 500


@app.route('/api/system/vl-config', methods=['GET'])
@require_auth
@require_admin
def get_system_vl_config():
    return jsonify({
        'success': True,
        'config': get_vl_service_config(),
    })


@app.route('/api/system/vl-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_vl_config():
    data = request.json or {}
    try:
        config = save_vl_service_config(data, updated_by=current_username('admin'))
        return jsonify({
            'success': True,
            'config': config,
            'message': 'VL 配置已更新',
        })
    except Exception as e:
        app.logger.error(f"更新 VL 配置失败: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/system/source-rotation-config', methods=['GET'])
@require_auth
@require_admin
def get_system_source_rotation_config():
    config = get_source_rotation_config()
    active_source_ids = {
        extract_source_id_from_workflow_data(workflow.data_dict)
        for workflow in Workflow.select().where(
            (Workflow.is_active == True) & (Workflow.is_template == False)
        )
    }
    active_source_ids.discard(None)
    configured_candidate_ids = {
        source.id
        for source in VideoSource.select().where(
            (VideoSource.enabled == True)
            & (VideoSource.id.in_(active_source_ids))
        )
    } if active_source_ids else set()
    licensed_source_ids = runtime_entitlements().get('source_ids')
    licensed_candidate_ids = (
        configured_candidate_ids
        if licensed_source_ids is None
        else configured_candidate_ids & set(licensed_source_ids)
    )
    eligible_source_count = len(licensed_candidate_ids)
    worker_status = get_inference_resource_status()
    runtime_status = worker_status.get('source_rotation') or {}
    runtime_current = bool(worker_status.get('worker_online'))
    effective_concurrency = max(
        1,
        int(
            runtime_status.get('effective_concurrency')
            if runtime_current and runtime_status.get('enabled')
            else min(config['batch_size'], eligible_source_count or 1)
        ),
    )
    startup_p95 = float(runtime_status.get('startup_p95_seconds') or 0.0)
    drain_p95 = float(runtime_status.get('drain_p95_seconds') or 0.0)
    recording_config = get_recording_storage_config()
    revisit_estimate = estimate_rotation_revisit_seconds(
        candidate_count=eligible_source_count,
        effective_concurrency=effective_concurrency,
        dwell_seconds=config['dwell_seconds'],
        startup_p95_seconds=startup_p95,
        drain_p95_seconds=drain_p95,
        startup_timeout_seconds=SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS,
        drain_timeout_seconds=(
            recording_config.post_alert_seconds
            + SOURCE_ROTATION_DRAIN_GRACE_SECONDS
        ),
    )
    return jsonify({
        'success': True,
        'config': config,
        'configured_candidate_count': len(configured_candidate_ids),
        'eligible_source_count': eligible_source_count,
        'estimated_cycle_seconds': revisit_estimate['p95'],
        'estimated_revisit_seconds': {
            key: revisit_estimate[key]
            for key in ('best', 'p95', 'worst')
        },
        'runtime_status': runtime_status if runtime_current else {
            'enabled': config['enabled'],
            'worker_online': False,
            'effective_concurrency': effective_concurrency,
        },
    })


@app.route('/api/system/source-rotation-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_source_rotation_config():
    data = request.json or {}
    try:
        config = save_source_rotation_config(
            data,
            updated_by=current_username('admin'),
        )
        return jsonify({
            'success': True,
            'config': config,
            'message': '视频轮转配置已更新',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新视频轮转配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/video-decode-config', methods=['GET'])
@require_auth
@require_admin
def get_system_video_decode_config():
    config, source, _database_available = load_video_decode_config()
    return jsonify({
        'success': True,
        'config': config.to_dict(),
        'config_source': source,
        'default_analysis_target_fps': max(1, ANALYSIS_TARGET_FPS),
        'apply_mode': 'worker_auto_restart',
    })


@app.route('/api/system/video-decode-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_video_decode_config():
    try:
        config = save_video_decode_config(
            request.json or {},
            updated_by=current_username('admin'),
        )
        return jsonify({
            'success': True,
            'config': config.to_dict(),
            'config_source': 'database',
            'default_analysis_target_fps': max(1, ANALYSIS_TARGET_FPS),
            'apply_mode': 'worker_auto_restart',
            'message': '视频解码配置已保存，受影响的视频源将自动应用',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新视频解码配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


def _worker_face_inference_backends():
    payload, status = fetch_face_runtime_capabilities()
    capabilities = payload.get('capabilities')
    if status == 200 and isinstance(capabilities, dict):
        return available_face_inference_backends(capabilities)
    return available_face_inference_backends()


@app.route('/api/system/face-recognition-config', methods=['GET'])
@require_auth
@require_admin
def get_system_face_recognition_config():
    config, source, _database_available = load_face_recognition_config()
    available_backends = _worker_face_inference_backends()
    return jsonify({
        'success': True,
        'config': config.to_dict(),
        'config_source': source,
        'available_backends': available_backends,
        'apply_mode': 'dynamic_on_next_face_runtime',
    })


@app.route('/api/system/face-recognition-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_face_recognition_config():
    try:
        available_backends = _worker_face_inference_backends()
        config = save_face_recognition_config(
            request.json or {},
            updated_by=current_username('admin'),
            available_backends=available_backends,
        )
        return jsonify({
            'success': True,
            'config': config.to_dict(),
            'config_source': 'database',
            'available_backends': available_backends,
            'apply_mode': 'dynamic_on_next_face_runtime',
            'message': '人脸识别配置已保存，新事件和新加载的人脸实例将自动使用',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新人脸识别配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


def _inference_resource_response(config, source, status):
    capabilities = (
        status.get('capabilities')
        if status.get('worker_online') and isinstance(status.get('capabilities'), dict)
        else detect_inference_capabilities()
    )
    effective = effective_inference_resource_config(config, capabilities)
    config_pending = (
        status.get('applied_config_revision') != config.revision
    )
    restart_required = bool(
        not status.get('worker_online') or status.get('reconcile_error')
    )
    return {
        'success': True,
        'config': config.to_dict(),
        'configured_revision': config.revision,
        'config_source': source,
        'effective_config': effective.to_dict(),
        'capabilities': capabilities,
        'status': status,
        'config_pending': config_pending,
        'restart_required': restart_required,
        'apply_mode': 'worker_auto_reconcile',
    }


@app.route('/api/system/inference-resource-config', methods=['GET'])
@require_auth
@require_admin
def get_system_inference_resource_config():
    config, source, _database_available = load_inference_resource_config(
        initialize=False
    )
    return jsonify(_inference_resource_response(
        config,
        source,
        get_inference_resource_status(),
    ))


@app.route('/api/system/inference-resource-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_inference_resource_config():
    try:
        config = save_inference_resource_config(
            request.json or {},
            updated_by=current_username('admin'),
        )
        response = _inference_resource_response(
            config,
            'database',
            get_inference_resource_status(),
        )
        response['message'] = (
            '推理资源配置已保存，worker 将在 5 秒内自动应用；'
            '共享服务参数变化会短暂重建 source host'
        )
        return jsonify(response)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新推理资源配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/recording-storage-config', methods=['GET'])
@require_auth
@require_admin
def get_system_recording_storage_config():
    config = get_recording_storage_config()
    pressure = measure_storage_pressure(config)
    return jsonify({
        'success': True,
        'config': config.to_dict(),
        'usage': {
            'video_bytes': directory_usage_bytes(VIDEO_SAVE_PATH),
            'image_bytes': directory_usage_bytes(FRAME_SAVE_PATH),
            'disk_total_bytes': pressure.total_bytes,
            'disk_used_bytes': pressure.used_bytes,
            'disk_free_bytes': pressure.free_bytes,
            'disk_used_percent': pressure.used_percent,
            'pressure_level': pressure.level.value,
        },
    })


@app.route('/api/system/recording-storage-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_recording_storage_config():
    try:
        config = save_recording_storage_config(
            request.json or {},
            updated_by=current_username('admin'),
        )
        return jsonify({
            'success': True,
            'config': config.to_dict(),
            'message': '录像与存储配置已更新；录像配置将在 5 秒内热生效，保留天数从下一轮媒体清理生效',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新录像与存储配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/ops-notification-config', methods=['GET'])
@require_auth
@require_admin
def get_system_ops_notification_config():
    config = get_ops_notification_config()
    return jsonify({
        'success': True,
        'config': config.to_dict(include_secret=False),
    })


@app.route('/api/system/ops-notification-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_ops_notification_config():
    try:
        config = save_ops_notification_config(
            request.json or {},
            updated_by=current_username('admin'),
        )
        return jsonify({
            'success': True,
            'config': config.to_dict(include_secret=False),
            'message': '钉钉运维通知配置已更新',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新运维通知配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/ops-notification-config/test', methods=['POST'])
@require_auth
@require_admin
def test_system_ops_notification_config():
    try:
        existing = get_ops_notification_config()
        config = normalize_ops_notification_config(
            request.json or {},
            existing_secret=existing.secret,
        )
        validate_dingtalk_webhook_url(config.webhook_url)
        send_dingtalk_text(
            config,
            '[VideoBA运维] 测试通知\n如果你收到这条消息，说明钉钉 Webhook 配置有效。',
        )
        return jsonify({'success': True, 'message': '测试通知已发送'})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"发送钉钉测试通知失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 502


@app.route('/api/system/public-media-config', methods=['GET'])
@require_auth
@require_admin
def get_system_public_media_config():
    config = get_public_media_config()
    return jsonify({
        'success': True,
        'config': config.to_dict(include_secret=False),
        'delivery_stats': get_delivery_stats(),
    })


@app.route('/api/system/public-media-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_public_media_config():
    try:
        config = save_public_media_config(
            request.json or {},
            updated_by=current_username('admin'),
        )
        return jsonify({
            'success': True,
            'config': config.to_dict(include_secret=False),
            'message': '公共媒体访问配置已更新',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新公共媒体访问配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/public-media-config/test-object-storage', methods=['POST'])
@require_auth
@require_admin
def test_system_object_storage_config():
    try:
        existing = get_public_media_config()
        payload = dict(request.json or {})
        payload['delivery_mode'] = 'object_storage'
        config = normalize_public_media_config(
            payload,
            existing_secret=existing.object_storage_secret_access_key,
            existing_minio_secret=existing.minio_secret_access_key,
        )
        test_object_storage(config)
        return jsonify({'success': True, 'message': '对象存储上传、读取与删除测试成功'})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"对象存储连接测试失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 502


@app.route('/api/system/public-media-config/test-minio', methods=['POST'])
@require_auth
@require_admin
def test_system_minio_config():
    try:
        existing = get_public_media_config()
        payload = dict(request.json or {})
        payload['delivery_mode'] = 'minio'
        config = normalize_public_media_config(
            payload,
            existing_secret=existing.object_storage_secret_access_key,
            existing_minio_secret=existing.minio_secret_access_key,
        )
        result = test_minio_storage(config)
        return jsonify({
            'success': True,
            'message': result.get('message') or 'MinIO 写入测试成功',
            'result': result,
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"MinIO 连接测试失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 502


@app.route('/api/system/alert-deliveries/retry-failed', methods=['POST'])
@require_auth
@require_admin
def retry_failed_alert_deliveries():
    try:
        count = retry_failed_deliveries()
        return jsonify({
            'success': True,
            'retried': count,
            'delivery_stats': get_delivery_stats(),
            'message': f'已重新排队 {count} 条失败任务',
        })
    except Exception as exc:
        app.logger.error(f"重新排队失败投递任务失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/rabbitmq-config', methods=['GET'])
@require_auth
@require_admin
def get_system_rabbitmq_config():
    config = get_rabbitmq_config()
    return jsonify({'success': True, 'config': config.to_dict(include_password=False)})


@app.route('/api/system/rabbitmq-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_rabbitmq_config():
    try:
        updated_by = current_username('admin')
        with db.atomic():
            config = save_legacy_rabbitmq_config(
                request.json or {},
                updated_by=updated_by,
            )
        # 断开旧连接，使下次发布按新配置重建链路
        reload_message_queue_publishers()
        return jsonify({
            'success': True,
            'config': config.to_dict(include_password=False),
            'message': 'RabbitMQ 配置已更新，下次发布告警时按新配置连接',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新 RabbitMQ 配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/rabbitmq-config/test', methods=['POST'])
@require_auth
@require_admin
def test_system_rabbitmq_config():
    try:
        existing = get_rabbitmq_config()
        # 表单中密码为空时复用已保存的密码，便于只改 host 时也能测试
        config = normalize_rabbitmq_config(
            request.json or {},
            existing_password=existing.password,
        )
        ok, detail = test_rabbitmq_connection(config)
        if ok:
            return jsonify({'success': True, 'message': detail})
        return jsonify({'success': False, 'error': detail}), 502
    except Exception as exc:
        app.logger.error(f"测试 RabbitMQ 连接失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 502


@app.route('/api/system/message-queue-config', methods=['GET'])
@require_auth
@require_admin
def get_system_message_queue_config():
    selector = get_message_queue_config()
    mqtt_config = get_mqtt_config()
    rabbitmq_config = get_rabbitmq_config()
    http_config = get_http_delivery_config()
    return jsonify({
        'success': True,
        'config': {
            **selector.to_dict(),
            'mqtt': mqtt_config.to_dict(include_password=False),
            'rabbitmq': rabbitmq_config.to_dict(include_password=False),
            'http': http_config.to_dict(include_secrets=False),
        },
    })


@app.route('/api/system/message-queue-config', methods=['PUT'])
@require_auth
@require_admin
def update_system_message_queue_config():
    try:
        payload = request.json or {}
        selector = normalize_message_queue_config(payload)
        mqtt_payload = payload.get('mqtt') or get_mqtt_config().to_dict()
        rabbitmq_payload = payload.get('rabbitmq') or get_rabbitmq_config().to_dict()
        http_payload = payload.get('http') or get_http_delivery_config().to_dict()
        rabbitmq_payload = {
            **rabbitmq_payload,
            'enabled': selector.enabled and selector.provider == 'rabbitmq',
        }
        updated_by = current_username('admin')
        with db.atomic():
            mqtt_config = save_mqtt_config(mqtt_payload, updated_by=updated_by)
            rabbitmq_config = save_rabbitmq_config(rabbitmq_payload, updated_by=updated_by)
            http_config = save_http_delivery_config(
                http_payload,
                updated_by=updated_by,
                require_ready=selector.enabled and selector.provider == 'http',
            )
            selector = save_message_queue_config(payload, updated_by=updated_by)
        reload_message_queue_publishers()
        return jsonify({
            'success': True,
            'config': {
                **selector.to_dict(),
                'mqtt': mqtt_config.to_dict(include_password=False),
                'rabbitmq': rabbitmq_config.to_dict(include_password=False),
                'http': http_config.to_dict(include_secrets=False),
            },
            'message': '消息投递配置已更新，下次发布时按新配置连接',
        })
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"更新消息投递配置失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 500


@app.route('/api/system/message-queue-config/test', methods=['POST'])
@require_auth
@require_admin
def test_system_message_queue_config():
    try:
        payload = request.json or {}
        selector = normalize_message_queue_config(payload)
        if selector.provider == 'mqtt':
            existing = get_mqtt_config()
            config = normalize_mqtt_config(
                payload.get('mqtt') or {},
                existing_password=existing.password,
            )
            ok, detail = test_mqtt_connection(config)
        elif selector.provider == 'rabbitmq':
            existing = get_rabbitmq_config()
            config = normalize_rabbitmq_config(
                payload.get('rabbitmq') or {},
                existing_password=existing.password,
            )
            ok, detail = test_rabbitmq_connection(config)
        else:
            existing = get_http_delivery_config()
            config = normalize_http_delivery_config(
                payload.get('http') or {},
                existing=existing,
            )
            validate_http_delivery_config(config)
            ok, detail = test_http_delivery_connection(config)
        if ok:
            return jsonify({'success': True, 'message': detail})
        return jsonify({'success': False, 'error': detail}), 502
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception as exc:
        app.logger.error(f"测试消息投递连接失败: {exc}")
        return jsonify({'success': False, 'error': str(exc)}), 502


# Algorithm API
@app.route('/api/algorithms', methods=['GET'])
@require_auth
def get_algorithms():
    entitlements = runtime_entitlements()
    allowed_ids = entitlements['algorithm_ids']
    algorithms = apply_owner_scope(
        Algorithm.select().order_by(Algorithm.created_at.desc()),
        Algorithm,
    )
    return jsonify([
        serialize_algorithm(a, allowed_ids is None or a.id in allowed_ids)
        for a in algorithms
    ])

@app.route('/api/algorithms/<int:id>', methods=['GET'])
@require_auth
def get_algorithm(id):
    try:
        algorithm = Algorithm.get_by_id(id)
        owner_response = require_resource_owner(algorithm)
        if owner_response:
            return owner_response
        return jsonify(serialize_algorithm(algorithm))
    except Algorithm.DoesNotExist:
        return jsonify({'error': 'Algorithm not found'}), 404

@app.route('/api/algorithms', methods=['POST'])
@require_auth
def create_algorithm():
    data = request.json or {}
    try:
        from datetime import datetime

        # 验证必填字段
        if not data.get('name'):
            return jsonify({'error': '缺少必填字段: name'}), 400
        algorithm_type = str(data.get('algorithm_type') or 'script').strip().lower()
        if algorithm_type not in ('script', 'vl', 'ocr', 'cascade'):
            return jsonify({'error': 'algorithm_type 仅支持 script、vl、ocr 或 cascade'}), 400
        if algorithm_type == 'ocr' and not is_ocr_runtime_available():
            _, runtime_error = get_ocr_runtime_status()
            return jsonify({'error': runtime_error or '当前环境不支持 OCR'}), 503
        if algorithm_type == 'script' and not data.get('script_path'):
            return jsonify({'error': '缺少必填字段: script_path'}), 400

        # 构建扩展配置（执行配置）
        ext_config = {}
        exec_config_fields = [
            'label_name', 'label_color',
            'interval_seconds', 'runtime_timeout', 'memory_limit_mb',
            'enable_window_check', 'window_size', 'window_mode', 'window_threshold',
            'plugin_module', 'script_type', 'entry_function', 'script_version',
            'model_json', 'model_ids'
        ]
        for field in exec_config_fields:
            if field in data:
                ext_config[field] = data[field]
        ext_config['algorithm_type'] = algorithm_type
        if algorithm_type == 'vl':
            ext_config['plugin_module'] = 'vl_algorithm'
            ext_config['vl_config'] = normalize_vl_algorithm_config(data.get('vl_config'))
            ext_config.setdefault('runtime_timeout', ext_config['vl_config']['timeout_seconds'])
        elif algorithm_type == 'ocr':
            ext_config['plugin_module'] = 'ocr_algorithm'
            ext_config['ocr_config'] = normalize_ocr_algorithm_config(data.get('ocr_config'))
            family = ocr_models_backend_family(ext_config['ocr_config'])
            available, runtime_error = get_ocr_runtime_status(required_backend=family)
            if not available:
                return jsonify({'error': runtime_error or '当前环境不支持 OCR'}), 503
        elif algorithm_type == 'cascade':
            ext_config['plugin_module'] = 'cascade_algorithm'
            ext_config['cascade_config'] = normalize_cascade_algorithm_config(
                data.get('cascade_config')
            )
            ext_config['model_ids'] = list(cascade_model_ids(ext_config['cascade_config']))

        # 配额检查与创建在同一事务/锁中，避免多 worker 并发超额。
        with quota_capacity('algorithms'):
            algorithm = Algorithm.create(
                name=data['name'],
                description=data.get('description'),
                script_path=data.get('script_path') or '',
                script_config=data.get('script_config', '{}'),
                ext_config_json=json.dumps(ext_config),
                enabled_hooks=data.get('enabled_hooks'),
                created_at=datetime.now(),
                updated_at=datetime.now(),
                created_by=current_username('admin'),
            )

        return jsonify({'id': algorithm.id, 'message': 'Algorithm created'}), 201
    except LicenseError as e:
        return jsonify(e.to_dict()), 403
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/algorithms/<int:id>', methods=['PUT'])
@require_auth
def update_algorithm(id):
    try:
        from datetime import datetime

        algorithm = Algorithm.get_by_id(id)
        owner_response = require_resource_owner(algorithm)
        if owner_response:
            return owner_response
        data = request.json or {}

        try:
            ext_config = json.loads(algorithm.ext_config_json) if algorithm.ext_config_json else {}
        except Exception:
            ext_config = {}
        current_type = ext_config.get('algorithm_type') or 'script'
        algorithm_type = str(data.get('algorithm_type') or current_type).strip().lower()
        if algorithm_type not in ('script', 'vl', 'ocr', 'cascade'):
            return jsonify({'error': 'algorithm_type 仅支持 script、vl、ocr 或 cascade'}), 400
        if algorithm_type == 'ocr' and not is_ocr_runtime_available():
            _, runtime_error = get_ocr_runtime_status()
            return jsonify({'error': runtime_error or '当前环境不支持 OCR'}), 503

        # 更新基本字段
        if 'name' in data:
            algorithm.name = data['name']
        if 'description' in data:
            algorithm.description = data['description']
        if 'script_path' in data:
            algorithm.script_path = data['script_path']
        if 'script_config' in data:
            algorithm.script_config = data['script_config']
        if 'enabled_hooks' in data:
            algorithm.enabled_hooks = data['enabled_hooks']

        # 更新扩展配置（执行配置）
        exec_config_fields = [
            'label_name', 'label_color',
            'interval_seconds', 'runtime_timeout', 'memory_limit_mb',
            'enable_window_check', 'window_size', 'window_mode', 'window_threshold',
            'plugin_module', 'script_type', 'entry_function', 'script_version',
            'model_json', 'model_ids'
        ]

        # 更新执行配置字段
        for field in exec_config_fields:
            if field in data:
                ext_config[field] = data[field]

        ext_config['algorithm_type'] = algorithm_type
        if algorithm_type == 'script':
            if not str(algorithm.script_path or '').strip():
                return jsonify({'error': '脚本算法缺少必填字段: script_path'}), 400
            ext_config['plugin_module'] = data.get('plugin_module') or 'script_algorithm'
            ext_config.pop('vl_config', None)
            ext_config.pop('ocr_config', None)
            ext_config.pop('cascade_config', None)
            if current_type == 'cascade' and 'model_ids' not in data:
                ext_config.pop('model_ids', None)
        elif algorithm_type == 'vl':
            current_vl_config = ext_config.get('vl_config') if current_type == 'vl' else None
            ext_config['plugin_module'] = 'vl_algorithm'
            ext_config['vl_config'] = normalize_vl_algorithm_config(
                data.get('vl_config'),
                current=current_vl_config,
            )
            algorithm.script_path = ''
            ext_config.pop('ocr_config', None)
            ext_config.pop('cascade_config', None)
            ext_config.pop('model_ids', None)
        elif algorithm_type == 'ocr':
            current_ocr_config = ext_config.get('ocr_config') if current_type == 'ocr' else None
            ext_config['plugin_module'] = 'ocr_algorithm'
            ext_config['ocr_config'] = normalize_ocr_algorithm_config(
                data.get('ocr_config'),
                current=current_ocr_config,
            )
            family = ocr_models_backend_family(ext_config['ocr_config'])
            available, runtime_error = get_ocr_runtime_status(required_backend=family)
            if not available:
                return jsonify({'error': runtime_error or '当前环境不支持 OCR'}), 503
            ext_config.pop('vl_config', None)
            ext_config.pop('cascade_config', None)
            ext_config.pop('model_ids', None)
        else:
            current_cascade_config = ext_config.get('cascade_config') if current_type == 'cascade' else None
            ext_config['plugin_module'] = 'cascade_algorithm'
            ext_config['cascade_config'] = normalize_cascade_algorithm_config(
                data.get('cascade_config'),
                current=current_cascade_config,
            )
            ext_config['model_ids'] = list(cascade_model_ids(ext_config['cascade_config']))
            algorithm.script_path = ''
            algorithm.script_config = '{}'
            ext_config.pop('vl_config', None)
            ext_config.pop('ocr_config', None)

        algorithm.ext_config_json = json.dumps(ext_config)
        algorithm.updated_at = datetime.now()
        with db.atomic():
            algorithm.save()
            reloaded_workflow_ids = _bump_active_workflows_for_algorithm(algorithm.id)

        return jsonify({
            'message': 'Algorithm updated',
            'reloaded_workflow_ids': reloaded_workflow_ids,
        })
    except Algorithm.DoesNotExist:
        return jsonify({'error': 'Algorithm not found'}), 404
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        app.logger.error(f"更新算法失败 (ID={id}): {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/algorithms/<int:id>', methods=['DELETE'])
@require_auth
def delete_algorithm(id):
    try:
        algorithm = Algorithm.get_by_id(id)
        owner_response = require_resource_owner(algorithm)
        if owner_response:
            return owner_response
        algorithm.delete_instance(recursive=True)
        return jsonify({'message': 'Algorithm deleted'})
    except Algorithm.DoesNotExist:
        return jsonify({'error': 'Algorithm not found'}), 404

@app.route('/api/algorithms/test', methods=['POST'])
@require_auth
def test_algorithm():
    """Validate and forward a saved-algorithm test to the worker."""
    if 'image' not in request.files:
        return jsonify({'success': False, 'error': '没有上传图片'}), 400
    uploaded = request.files['image']
    if not uploaded.filename:
        return jsonify({'success': False, 'error': '没有选择文件'}), 400
    if not str(uploaded.content_type or '').startswith('image/'):
        return jsonify({'success': False, 'error': '只支持图片文件'}), 400

    raw_algorithm_id = request.form.get('algorithm_id')
    if not raw_algorithm_id:
        return jsonify({'success': False, 'error': '缺少算法ID'}), 400
    try:
        algorithm_id = int(raw_algorithm_id)
    except ValueError:
        return jsonify({'success': False, 'error': '无效的算法ID'}), 400
    try:
        algorithm = Algorithm.get_by_id(algorithm_id)
    except Algorithm.DoesNotExist:
        return jsonify({'success': False, 'error': '算法不存在'}), 404
    owner_response = require_resource_owner(algorithm)
    if owner_response:
        return owner_response

    try:
        ensure_resource_entitled('algorithms', algorithm.id)
    except LicenseError as exc:
        return jsonify({'success': False, **exc.to_dict()}), 403

    body, status = _forward_algorithm_test(
        uploaded,
        {
            'kind': 'saved_algorithm',
            'algorithm_id': algorithm_id,
            'execution_owner': current_username(),
            'execution_role': request.user.get('role', 'user'),
        },
    )
    return jsonify(body), status


@app.route('/api/algorithms/cascade/preview', methods=['POST'])
@require_auth
def preview_cascade_algorithm():
    """Validate and forward an unsaved cascade preview to the worker."""
    if 'image' not in request.files:
        return jsonify({'success': False, 'error': '没有上传图片'}), 400
    uploaded = request.files['image']
    if not uploaded.filename or not str(uploaded.content_type or '').startswith('image/'):
        return jsonify({'success': False, 'error': '请选择有效图片文件'}), 400
    try:
        raw_config = json.loads(request.form.get('cascade_config') or '{}')
        cascade_config = normalize_cascade_algorithm_config(raw_config)
    except (json.JSONDecodeError, ValueError) as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    body, status = _forward_algorithm_test(
        uploaded,
        {'kind': 'cascade_preview', 'cascade_config': cascade_config},
    )
    return jsonify(body), status

# VideoSource API
@app.route('/api/video-sources', methods=['GET'])
@require_auth
def get_video_sources():
    entitlements = runtime_entitlements()
    # The list badge describes license allocation, not current scheduling.
    # Sources without an active workflow are still within the configured quota.
    allowed_ids = entitlements['configured_source_ids']
    sources = apply_owner_scope(
        VideoSource.select().order_by(VideoSource.id.desc()),
        VideoSource,
    )
    return jsonify([
        serialize_video_source(s, allowed_ids is None or s.id in allowed_ids)
        for s in sources
    ])

@app.route('/api/video-sources/<int:id>', methods=['GET'])
@require_auth
def get_video_source(id):
    try:
        source = VideoSource.get_by_id(id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        return jsonify(serialize_video_source(source))
    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404


@app.route('/api/video-sources/<int:id>/start', methods=['POST'])
@require_auth
def start_video_source_now(id):
    """Queue a durable, high-priority decoder start request for one source."""
    try:
        source = VideoSource.get_by_id(id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        if not source.enabled:
            return jsonify({'error': '视频源未启用，无法启动'}), 409
        if source.status in {'STARTING', 'RUNNING'}:
            return jsonify({
                'success': True,
                'status': source.status,
                'message': '视频源已经在启动或运行中',
            })

        has_active_workflow = any(
            (
                workflow.video_source_id
                or extract_source_id_from_workflow_data(workflow.data_dict)
            ) == source.id
            for workflow in Workflow.select().where(
                Workflow.is_active & ~Workflow.is_template
            )
        )
        if not has_active_workflow:
            return jsonify({'error': '视频源没有绑定已激活的普通工作流'}), 409

        allowed_ids = runtime_entitlements().get('source_ids')
        if allowed_ids is not None and source.id not in allowed_ids:
            return jsonify({'error': '视频源不在当前授权运行范围'}), 403

        start_request = queue_source_start(
            source.id,
            requested_by=current_username('admin'),
        )
        worker_online = bool(
            get_inference_resource_status().get('worker_online')
        )
        return jsonify({
            'success': True,
            'status': 'pending',
            'request_id': start_request['request_id'],
            'worker_online': worker_online,
            'message': (
                '已加入优先启动队列'
                if worker_online
                else '启动请求已保存，等待 worker 恢复后执行'
            ),
        }), 202
    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404

@app.route('/api/video-sources/local-devices', methods=['GET'])
@require_auth
def list_local_video_devices():
    """扫描宿主机/Worker 容器内可用的本地 V4L2 采集节点（HDMI-IN / MIPI / USB）。"""
    payload, status_code = fetch_local_video_devices()
    if status_code != 200 or not payload.get('success'):
        return jsonify({
            'success': False,
            'devices': [],
            'error': payload.get('error') or '扫描本地视频采集设备失败',
        }), status_code

    in_use_map = {}
    for source in VideoSource.select().where(VideoSource.enabled == True):
        if not is_v4l2_source(source):
            continue
        real_path = canonicalize_v4l2_device_path(source.source_url)
        if real_path:
            in_use_map[real_path] = {
                'id': source.id,
                'name': source.name,
                'source_code': source.source_code,
            }

    devices = []
    for item in payload.get('devices') or []:
        device = dict(item)
        real_path = device.get('real_path') or canonicalize_v4l2_device_path(device.get('path'))
        if real_path in in_use_map:
            device['in_use_by'] = in_use_map[real_path]
        devices.append(device)

    return jsonify({
        'success': True,
        'devices': devices,
    })


@app.route('/api/video-sources', methods=['POST'])
@require_auth
def create_video_source():
    data = request.json or {}
    try:
        decode_keyframes_only = data.get('decode_keyframes_only')
        if decode_keyframes_only is not None and not isinstance(decode_keyframes_only, bool):
            return jsonify({'error': 'decode_keyframes_only 必须是布尔值或 null'}), 400
        source_url = str(data.get('source_url') or '').strip()
        if not source_url:
            return jsonify({'error': '视频源地址不能为空'}), 400
        source_type = infer_video_source_type(source_url, data.get('source_type'))
        if source_type == 'v4l2':
            source_url = validate_v4l2_device_path(source_url)
            decode_keyframes_only = None
        source_config_json = serialize_source_config(
            source_type,
            data.get('source_config'),
        )
        enabled = bool(data.get('enabled', True))
        if enabled and source_type == 'v4l2':
            conflict = _find_conflicting_v4l2_source(source_url)
            if conflict is not None:
                return jsonify({
                    'error': (
                        f"本地视频节点 {source_url} 已被已启用的视频源 "
                        f"「{conflict.name}」({conflict.source_code}) 占用，请先停用冲突源或更换节点"
                    )
                }), 409
        with quota_capacity('video_sources'):
            source = VideoSource.create(
                name=data['name'],
                enabled=enabled,
                source_code=data['source_code'],
                source_type=source_type,
                source_url=source_url,
                source_config_json=source_config_json,
                source_decode_width=data.get('source_decode_width', DEFAULT_DECODE_WIDTH),
                source_decode_height=data.get('source_decode_height', DEFAULT_DECODE_HEIGHT),
                source_fps=data.get('source_fps', 5),
                source_codec=(
                    'unknown'
                    if source_type == 'v4l2'
                    else normalize_video_codec(
                        data.get('source_codec'),
                        allow_unknown=True,
                    )
                ),
                decode_keyframes_only=decode_keyframes_only,
                status='STOPPED',
                decoder_pid=None,
                created_by=current_username('admin'),
            )
        return jsonify({'id': source.id, 'message': '视频源创建成功'}), 201
    except LicenseError as e:
        return jsonify(e.to_dict()), 403
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/video-sources/<int:id>', methods=['PUT'])
@require_auth
def update_video_source(id):
    try:
        source = VideoSource.get_by_id(id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'error': '请求体必须是 JSON 对象'}), 400
        switch_immediately = data.get('switch_stream_immediately', False)
        if not isinstance(switch_immediately, bool):
            return jsonify({
                'error': 'switch_stream_immediately 必须是布尔值',
            }), 400
        previous_source_url = source.source_url
        previous_source_codec = getattr(source, 'source_codec', 'unknown')
        source_url = str(data.get('source_url', source.source_url) or '').strip()
        if not source_url:
            return jsonify({'error': '视频源地址不能为空'}), 400
        explicit_type = (
            data.get('source_type')
            if 'source_type' in data
            else (None if source_url != previous_source_url else get_effective_source_type(source))
        )
        try:
            source_type = infer_video_source_type(source_url, explicit_type)
            if source_type == 'v4l2':
                source_url = validate_v4l2_device_path(source_url)
            raw_source_config = (
                data.get('source_config')
                if 'source_config' in data
                else getattr(source, 'source_config_json', '{}')
            )
            source_config_json = serialize_source_config(source_type, raw_source_config)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

        target_enabled = bool(data.get('enabled', source.enabled))
        if target_enabled and source_type == 'v4l2':
            conflict = _find_conflicting_v4l2_source(source_url, exclude_source_id=source.id)
            if conflict is not None:
                return jsonify({
                    'error': (
                        f"本地视频节点 {source_url} 已被已启用的视频源 "
                        f"「{conflict.name}」({conflict.source_code}) 占用，请先停用冲突源或更换节点"
                    )
                }), 409

        stream_url_changed = source_url != previous_source_url
        running = (
            source.status in {'STARTING', 'RUNNING', 'DRAINING'}
            and target_enabled
        )

        decode_keyframes_only = data.get(
            'decode_keyframes_only',
            getattr(source, 'decode_keyframes_only', None),
        )
        if (
            'decode_keyframes_only' in data
            and decode_keyframes_only is not None
            and not isinstance(decode_keyframes_only, bool)
        ):
            return jsonify({
                'error': 'decode_keyframes_only 必须是布尔值或 null',
            }), 400
        if source_type == 'v4l2':
            decode_keyframes_only = None

        with db.atomic():
            source.name = data.get('name', source.name)
            source.enabled = target_enabled
            source.source_code = data.get('source_code', source.source_code)
            source.source_type = source_type
            source.source_url = source_url
            source.source_config_json = source_config_json
            source.source_decode_width = data.get(
                'source_decode_width', source.source_decode_width
            )
            source.source_decode_height = data.get(
                'source_decode_height', source.source_decode_height
            )
            source.source_fps = data.get('source_fps', source.source_fps)
            source.decode_keyframes_only = decode_keyframes_only
            if source_type == 'v4l2':
                source.source_codec = 'unknown'
            elif 'source_codec' in data:
                source.source_codec = normalize_video_codec(
                    data.get('source_codec'),
                    allow_unknown=True,
                )
            elif stream_url_changed:
                source.source_codec = 'unknown'
            source.save()

            if not source.enabled or source_type == 'v4l2':
                clear_deferred_stream_switch(source.id)
                stream_switch = (
                    'immediate'
                    if (stream_url_changed and running and source_type == 'v4l2')
                    else ('next_start' if stream_url_changed else 'unchanged')
                )
            elif stream_url_changed and running and not switch_immediately:
                defer_stream_switch(
                    source.id,
                    active_url=previous_source_url,
                    active_codec=previous_source_codec,
                    pending_url=source.source_url,
                    requested_by=current_username('admin'),
                )
                stream_switch = 'deferred'
            elif stream_url_changed:
                clear_deferred_stream_switch(source.id)
                stream_switch = 'immediate' if running else 'next_start'
            else:
                stream_switch = 'unchanged'

        return jsonify({
            'message': (
                '视频源已更新，当前流失效后将切换到新地址'
                if stream_switch == 'deferred'
                else '视频源更新成功'
            ),
            'stream_url_changed': stream_url_changed,
            'switch_stream_immediately': switch_immediately,
            'stream_switch': stream_switch,
        })
    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404

@app.route('/api/video-sources/<int:id>', methods=['DELETE'])
@require_auth
def delete_video_source(id):
    try:
        source = VideoSource.get_by_id(id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        with db.atomic():
            clear_deferred_stream_switch(source.id)
            source.delete_instance(recursive=True)
        return jsonify({'message': '视频源删除成功'})
    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404
    except Exception as e:
        app.logger.error(f"删除视频源失败 (ID={id}): {e}")
        return jsonify({'error': str(e)}), 500

# ========== 健康监控API ==========

@app.route('/api/video-sources/<int:source_id>/health', methods=['GET'])
@require_auth
def get_source_health(source_id):
    """获取视频源的健康状态"""
    try:
        source = VideoSource.get_by_id(source_id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response

        # 共享内存属于 worker 容器，必须在 worker 内采样；API 容器直接连接
        # 必然会把正常运行的视频源误报为 Buffer not found。
        health, status_code = fetch_source_health(source_id)
        if status_code != 200:
            app.logger.warning(
                "视频源 %s 实时状态探测失败，worker_status=%s: %s",
                source_id,
                status_code,
                health.get('error'),
            )
            return jsonify({
                'source_id': source_id,
                'name': source.name,
                'status': source.status,
                'enabled': source.enabled,
                'is_healthy': None,
                'health_state': 'unavailable',
                'error': health.get('error') or 'Worker 实时探测服务不可用',
            }), status_code
        return jsonify(health)

    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404

@app.route('/api/video-sources/<int:source_id>/health-logs', methods=['GET'])
@require_auth
def get_source_health_logs(source_id):
    """获取视频源的健康事件日志"""
    try:
        source = VideoSource.get_by_id(source_id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response

        # 获取查询参数
        event_type = request.args.get('event_type')
        severity = request.args.get('severity')
        limit = int(request.args.get('limit', 100))
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 30))

        # 构建查询
        query = SourceHealthLog.select().where(SourceHealthLog.source == source_id)

        if event_type:
            query = query.where(SourceHealthLog.event_type == event_type)
        if severity:
            query = query.where(SourceHealthLog.severity == severity)

        # 获取总数
        total = query.count()

        # 计算分页
        total_pages = (total + per_page - 1) // per_page
        offset = (page - 1) * per_page

        # 获取分页数据
        logs = query.order_by(SourceHealthLog.created_at.desc()).limit(per_page).offset(offset)

        return jsonify({
            'data': [{
                'id': log.id,
                'event_type': log.event_type,
                'details': log.details_dict,
                'severity': log.severity,
                'created_at': log.created_at.isoformat()
            } for log in logs],
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': total_pages
            }
        })

    except VideoSource.DoesNotExist:
        return jsonify({'error': '视频源不存在'}), 404
    except Exception as e:
        app.logger.error(f"获取健康日志失败: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/health/event-types', methods=['GET'])
@require_auth
def get_health_event_types():
    """获取所有健康事件类型"""
    event_types = [
        {'value': 'no_frame_warning', 'label': '无帧警告'},
        {'value': 'no_frame_critical', 'label': '无帧严重'},
        {'value': 'no_initial_frame', 'label': '启动后无首帧'},
        {'value': 'process_exit', 'label': '进程退出'},
        {'value': 'rotation_drain_timeout', 'label': '轮转排空超时'},
        {'value': 'low_fps', 'label': '低帧率'},
        {'value': 'high_error_rate', 'label': '高错误率'},
        {'value': 'restart_backoff', 'label': '重启退避'},
        {'value': 'resource_wait', 'label': '硬解资源等待'},
        {'value': 'sw_fallback', 'label': '软解兜底'},
        {'value': 'hw_upgrade', 'label': '硬解升级'}
    ]
    return jsonify(event_types)

@app.route('/api/health/stats', methods=['GET'])
@require_auth
def get_health_stats():
    """获取整体健康统计信息"""
    try:
        import time
        from datetime import datetime, timedelta

        # 统计各类状态的视频源数量
        source_query = apply_owner_scope(VideoSource.select(), VideoSource)
        total_sources = source_query.count()
        running_count = source_query.where(VideoSource.status == 'RUNNING').count()
        starting_count = source_query.where(VideoSource.status == 'STARTING').count()
        draining_count = source_query.where(VideoSource.status == 'DRAINING').count()
        stopped_count = source_query.where(VideoSource.status == 'STOPPED').count()
        error_count = source_query.where(VideoSource.status == 'ERROR').count()

        # 统计最近24小时的健康事件
        start_time = datetime.now() - timedelta(hours=24)
        accessible_source_ids = apply_owner_scope(VideoSource.select(VideoSource.id), VideoSource)
        recent_logs = SourceHealthLog.select().where(
            (SourceHealthLog.created_at >= start_time) &
            (SourceHealthLog.source.in_(accessible_source_ids))
        )

        # 按严重级别统计
        severity_stats = {}
        for log in recent_logs:
            severity = log.severity
            severity_stats[severity] = severity_stats.get(severity, 0) + 1

        # 按事件类型统计
        event_type_stats = {}
        for log in recent_logs:
            event_type = log.event_type
            event_type_stats[event_type] = event_type_stats.get(event_type, 0) + 1

        return jsonify({
            'sources': {
                'total': total_sources,
                'running': running_count,
                'starting': starting_count,
                'draining': draining_count,
                'stopped': stopped_count,
                'error': error_count,
                'enabled': source_query.where(VideoSource.enabled == True).count()
            },
            'last_24h_events': {
                'by_severity': severity_stats,
                'by_event_type': event_type_stats,
                'total': recent_logs.count()
            }
        })

    except Exception as e:
        app.logger.error(f"获取健康统计失败: {e}")
        return jsonify({'error': str(e)}), 500

# Video file management API
ALLOWED_VIDEO_EXTENSIONS = {'.mp4', '.avi', '.mov', '.mkv', '.flv', '.m4v', '.webm', '.wmv'}

@app.route('/api/video-sources/upload', methods=['POST'])
@require_auth
def upload_video_file():
    """上传视频文件到服务器"""
    try:
        if 'file' not in request.files:
            return jsonify({'success': False, 'error': '没有上传文件'}), 400

        file = request.files['file']
        if file.filename == '':
            return jsonify({'success': False, 'error': '文件名为空'}), 400

        # 验证文件类型
        filename = secure_filename(file.filename)
        if not filename:
            return jsonify({'success': False, 'error': '无效的文件名'}), 400

        file_ext = os.path.splitext(filename)[1].lower()
        if file_ext not in ALLOWED_VIDEO_EXTENSIONS:
            return jsonify({'success': False, 'error': f'不支持的文件格式，允许的格式: {", ".join(ALLOWED_VIDEO_EXTENSIONS)}'}), 400

        # 避免文件名重复
        base, ext = os.path.splitext(filename)
        counter = 1
        final_filename = filename
        while os.path.exists(os.path.join(VIDEO_SOURCE_PATH, final_filename)):
            final_filename = f"{base}_{counter}{ext}"
            counter += 1

        # 保存文件
        filepath = os.path.join(VIDEO_SOURCE_PATH, final_filename)
        file.save(filepath)

        # 获取文件信息
        file_size = os.path.getsize(filepath)

        # 可选：使用 ffprobe 获取视频信息
        video_info = {}
        try:
            cmd = [
                'ffprobe',
                '-v', 'quiet',
                '-print_format', 'json',
                '-show_streams',
                '-select_streams', 'v:0',
                filepath
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
            if result.returncode == 0:
                probe_data = json.loads(result.stdout)
                if probe_data.get('streams'):
                    stream = probe_data['streams'][0]
                    video_info = {
                        'width': stream.get('width', 0),
                        'height': stream.get('height', 0),
                        'fps': stream.get('r_frame_rate', '0/1'),
                        'duration': stream.get('duration', 0),
                        'codec': stream.get('codec_name', 'unknown')
                    }
        except Exception as e:
            app.logger.warning(f"获取视频信息失败: {e}")

        return jsonify({
            'success': True,
            'data': {
                'filename': final_filename,
                'path': filepath,
                'size': file_size,
                'info': video_info
            }
        })

    except Exception as e:
        app.logger.error(f"视频上传失败: {str(e)}")
        return jsonify({'success': False, 'error': f'上传失败: {str(e)}'}), 500

@app.route('/api/video-sources/files', methods=['GET'])
@require_auth
def list_video_files():
    """列出可用的视频文件"""
    try:
        files = []
        if not os.path.exists(VIDEO_SOURCE_PATH):
            return jsonify({'success': True, 'data': []})

        for filename in os.listdir(VIDEO_SOURCE_PATH):
            filepath = os.path.join(VIDEO_SOURCE_PATH, filename)
            if os.path.isfile(filepath):
                file_ext = os.path.splitext(filename)[1].lower()
                if file_ext in ALLOWED_VIDEO_EXTENSIONS:
                    file_size = os.path.getsize(filepath)
                    file_stat = os.stat(filepath)

                    files.append({
                        'filename': filename,
                        'path': filepath,
                        'size': file_size,
                        'created_at': file_stat.st_ctime,
                        'modified_at': file_stat.st_mtime
                    })

        # 按修改时间倒序排列
        files.sort(key=lambda x: x['modified_at'], reverse=True)

        return jsonify({'success': True, 'data': files})

    except Exception as e:
        app.logger.error(f"列出视频文件失败: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/video-sources/files/<path:filename>', methods=['DELETE'])
@require_auth
def delete_video_file(filename):
    """删除视频文件"""
    try:
        # 安全处理文件名
        filename = secure_filename(filename)
        if not filename:
            return jsonify({'success': False, 'error': '无效的文件名'}), 400

        filepath = os.path.join(VIDEO_SOURCE_PATH, filename)

        # 验证文件在允许的目录内
        filepath = os.path.abspath(filepath)
        source_path = os.path.abspath(VIDEO_SOURCE_PATH)
        if not filepath.startswith(source_path + os.sep) and filepath != source_path:
            return jsonify({'success': False, 'error': '路径遍历检测'}), 403

        if not os.path.exists(filepath):
            return jsonify({'success': False, 'error': '文件不存在'}), 404

        if not os.path.isfile(filepath):
            return jsonify({'success': False, 'error': '不是文件'}), 400

        # 检查是否有视频源正在使用此文件
        # 这里简单检查 source_url 是否包含此文件名
        sources_using = VideoSource.select().where(VideoSource.source_url.contains(filename))
        if sources_using.count() > 0:
            source_names = [s.name for s in sources_using]
            return jsonify({
                'success': False,
                'error': f'文件正在被以下视频源使用: {", ".join(source_names)}，请先删除这些视频源'
            }), 400

        # 删除文件
        os.remove(filepath)

        return jsonify({'success': True, 'message': f'文件 {filename} 已删除'})

    except Exception as e:
        app.logger.error(f"删除视频文件失败: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

# Alert API
@app.route('/api/alerts', methods=['GET'])
@require_auth
def get_alerts():
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 30))

    query = apply_alert_filters(
        apply_owner_scope(Alert.select(), Alert),
        parse_alert_filters(request.args),
    )
    
    # 获取总数
    total = query.count()
    
    # 计算分页
    total_pages = (total + per_page - 1) // per_page
    offset = (page - 1) * per_page
    
    # 获取分页数据
    alerts = query.order_by(Alert.alert_time.desc()).limit(per_page).offset(offset)
    alert_list = list(alerts)
    review_map = {review.alert_id: review for review in AlertReview.select().where(
        AlertReview.alert.in_([alert.id for alert in alert_list])
    )} if alert_list else {}
    
    media_config = get_public_media_config()
    return jsonify({
        'data': [{
            'id': a.id,
            'source_id': a.video_source.id,
            'task_id': a.video_source.id,  # 兼容旧字段
            'workflow_id': a.workflow.id if a.workflow else None,
            'workflow_name': a.workflow.name if a.workflow else None,
            'alert_time': a.alert_time.isoformat(),
            'alert_type': a.alert_type,
            'alert_message': a.alert_message,
            'alert_image': a.alert_image,
            'alert_image_url': build_public_media_url('image', a.alert_image, config=media_config),
            'alert_image_ori': a.alert_image_ori,
            'alert_image_ori_url': build_public_media_url('image', a.alert_image_ori, config=media_config),
            'alert_video': a.alert_video,
            'alert_video_url': build_public_media_url('video', a.alert_video, config=media_config),
            'detection_count': a.detection_count,
            'window_stats': a.window_stats,
            'detection_images': add_public_media_urls_to_detection_images(
                a.detection_images,
                config=media_config,
            ),
            'created_by': a.created_by,
            'review': ({
                'status': review_map[a.id].status,
                'due_at': review_map[a.id].due_at.isoformat(),
                'started_at': review_map[a.id].started_at.isoformat() if review_map[a.id].started_at else None,
                'completed_at': review_map[a.id].completed_at.isoformat() if review_map[a.id].completed_at else None,
                'sample_count': review_map[a.id].sample_count,
                'detection_summary': review_map[a.id].detection_summary,
                'image_url': build_public_media_url('image', review_map[a.id].image, config=media_config),
                'image_ori_url': build_public_media_url('image', review_map[a.id].image_ori, config=media_config),
                'error': review_map[a.id].error,
            } if a.id in review_map else None),
        } for a in alert_list],
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages
        }
    })

@app.route('/api/alerts', methods=['POST'])
@require_auth
def create_alert():
    data = request.json
    try:
        source_id = data.get('source_id') or data.get('task_id')  # 兼容旧参数
        workflow_id = data.get('workflow_id')  # 可选的 workflow_id
        source = VideoSource.get_by_id(source_id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response

        # 准备 Alert 创建参数
        alert_params = {
            'video_source': source,
            'alert_time': datetime.fromisoformat(data.get('alert_time', datetime.now().isoformat())),
            'alert_type': data['alert_type'],
            'alert_message': data['alert_message'],
            'alert_image': data.get('alert_image'),
            'alert_video': data.get('alert_video'),
            'created_by': getattr(source, 'created_by', current_username('admin')),
        }

        # 如果提供了 workflow_id，添加到参数中
        if workflow_id is not None:
            from app.core.database_models import Workflow
            try:
                workflow = Workflow.get_by_id(workflow_id)
                workflow_owner_response = require_resource_owner(workflow)
                if workflow_owner_response:
                    return workflow_owner_response
                alert_params['workflow'] = workflow
            except Workflow.DoesNotExist:
                return jsonify({'error': f'Workflow {workflow_id} does not exist'}), 400

        with db.atomic():
            alert = Alert.create(**alert_params)
            enqueue_alert_delivery(alert)
        
        return jsonify({'id': alert.id, 'message': 'Alert created'}), 201
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/alert-types', methods=['GET'])
@require_auth
def get_alert_types():
    """获取所有可用的告警类型"""
    alert_types = apply_owner_scope(
        Alert.select(Alert.alert_type).distinct().order_by(Alert.alert_type),
        Alert,
    )
    return jsonify([at.alert_type for at in alert_types])

@app.route('/api/alerts/today-count', methods=['GET'])
@require_auth
def get_today_alerts_count():
    """获取今日告警数量"""
    from datetime import datetime, date

    # 获取今天的开始和结束时间
    today = date.today()
    start_of_day = datetime.combine(today, datetime.min.time())
    end_of_day = datetime.combine(today, datetime.max.time())

    # 查询今日告警数量
    count = apply_owner_scope(Alert.select(), Alert).where(
        (Alert.alert_time >= start_of_day) &
        (Alert.alert_time <= end_of_day)
    ).count()

    return jsonify({
        'count': count,
        'start': start_of_day.strftime('%Y-%m-%d %H:%M:%S'),
        'end': end_of_day.strftime('%Y-%m-%d %H:%M:%S'),
    })

@app.route('/api/alerts/trend', methods=['GET'])
@require_auth
def get_alert_trend():
    """获取告警趋势数据，支持时/日/周/月/年时间维度切换。"""
    from datetime import datetime, timedelta

    period = request.args.get('period')

    if period is not None:
        now = datetime.now()
        scoped = apply_owner_scope(Alert.select(), Alert)
        return jsonify(query_alert_trend(scoped, period, now=now))

    # 兼容旧版按最近若干自然日查询的接口参数。
    days = request.args.get('days', 7, type=int)
    days = max(1, min(days, 30))

    end_date = datetime.now().replace(hour=23, minute=59, second=59)
    start_date = (end_date - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0)
    scoped = apply_owner_scope(Alert.select(), Alert)
    return jsonify({'trend': query_alert_daily_trend(scoped, start_date, end_date)})

@app.route('/api/alerts/channel-stats', methods=['GET'])
@require_auth
def get_alert_channel_stats():
    """按通道统计告警数量，支持时/日/周/月/年时间维度切换。"""
    period = request.args.get('period', 'day')
    now = datetime.now()
    spec = get_alert_period_spec(period, now=now)

    # 在数据库侧按通道聚合告警数量，避免加载全部 ORM 行
    scoped = apply_owner_scope(Alert.select(), Alert)
    counts = query_alert_channel_stats(scoped, period=spec.period, now=now)

    # 返回所有视频源（无告警的通道 count 为 0），按告警数降序
    channels = []
    for source in apply_owner_scope(VideoSource.select(), VideoSource):
        channels.append({
            'id': source.id,
            'name': source.name,
            'count': counts.get(source.id, 0),
        })
    channels.sort(key=lambda c: (-c['count'], c['id']))

    return jsonify({
        'period': spec.period,
        'start': spec.start.strftime('%Y-%m-%d %H:%M:%S'),
        'end': spec.end.strftime('%Y-%m-%d %H:%M:%S'),
        'channels': channels,
    })

# ========== 时间窗口检测API ==========

@app.route('/api/window/stats/<int:source_id>/<algorithm_id>', methods=['GET'])
@require_auth
def get_window_stats(source_id, algorithm_id):
    """获取指定视频源和算法的窗口统计信息"""
    try:
        source = VideoSource.get_by_id(source_id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        window_detector = get_window_detector()
        stats = window_detector.get_stats(source_id, algorithm_id)
        
        # 判断当前状态
        if stats['config']['enable']:
            mode = stats['config']['mode']
            threshold = stats['config']['threshold']
            
            if mode == 'count':
                passed = stats['detection_count'] >= threshold
            elif mode == 'ratio':
                passed = stats['detection_ratio'] >= threshold
            elif mode == 'consecutive':
                passed = stats['max_consecutive'] >= threshold
            else:
                passed = False
            
            stats['status'] = 'above_threshold' if passed else 'below_threshold'
        else:
            stats['status'] = 'disabled'
        
        return jsonify(stats)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/window/stats/<int:source_id>', methods=['GET'])
@require_auth
def get_source_window_stats(source_id):
    """获取指定视频源的所有算法窗口统计信息"""
    try:
        source = VideoSource.get_by_id(source_id)
        owner_response = require_resource_owner(source)
        if owner_response:
            return owner_response
        # 注意：此API需要工作流系统来管理视频源和算法的关联
        # 目前返回空列表
        return jsonify([])
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/window/memory', methods=['GET'])
@require_auth
def get_window_memory_usage():
    """获取窗口检测器的内存使用情况"""
    try:
        window_detector = get_window_detector()
        memory_info = window_detector.get_memory_usage()
        return jsonify(memory_info)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ========== 图片服务接口 ==========

@app.route('/api/image/<path:file_path>', methods=['GET'])
def get_image(file_path):
    """
    安全的图片返回接口
    支持的图片路径：
    - frames/ 下的帧图片
    - snapshots/ 下的原始快照图片
    - detection_snapshots/ 下的「最新检测帧」（带检测框 + ROI）
    """
    try:
        # 定义允许访问的基础路径
        allowed_bases = {
            'frames': FRAME_SAVE_PATH,
            'snapshots': SNAPSHOT_SAVE_PATH,
            'detection_snapshots': DETECTION_SNAPSHOT_SAVE_PATH,
        }
        
        # 解析路径的第一部分作为基础目录类型
        path_parts = file_path.split('/', 1)
        if len(path_parts) < 2:
            abort(400, description="Invalid path format")
            
        base_type, relative_path = path_parts
        
        # 检查基础路径是否被允许
        if base_type not in allowed_bases:
            abort(403, description="Access to this directory is not allowed")

        if base_type == 'frames' and not verify_public_media_signature(
            request.path,
            request.args.get('expires'),
            request.args.get('signature'),
        ):
            abort(403, description="Media URL signature is missing, invalid, or expired")
            
        if base_type == 'detection_snapshots':
            from app.core.workflow_executor import touch_detection_snapshot_viewer_lease
            source_stem = Path(relative_path).stem
            touch_detection_snapshot_viewer_lease(source_stem)

        base_path = allowed_bases[base_type]
        
        # 构建完整的文件路径
        full_path = os.path.join(base_path, relative_path)
        
        # 规范化路径，防止路径遍历攻击
        full_path = os.path.abspath(full_path)
        base_path = os.path.abspath(base_path)
        
        # 确保请求的文件在允许的基础路径内
        if not full_path.startswith(base_path + os.sep) and full_path != base_path:
            abort(403, description="Path traversal detected")
            
        # 检查文件是否存在
        if not os.path.exists(full_path) or not os.path.isfile(full_path):
            abort(404, description="Image not found")
            
        # 验证文件扩展名（只允许常见的图片格式）
        allowed_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff'}
        file_ext = Path(full_path).suffix.lower()
        if file_ext not in allowed_extensions:
            abort(400, description="File type not supported")
            
        # 返回图片文件
        return send_file(full_path, as_attachment=False)
        
    except HTTPException:
        raise
    except Exception as e:
        app.logger.error(f"Error serving image {file_path}: {str(e)}")
        abort(500, description="Internal server error")

@app.route('/api/video/<path:file_path>', methods=['GET'])
def get_video(file_path):
    """
    安全的视频返回接口
    支持的视频路径：
    - videos/<相对路径>
    - <相对路径>（兼容历史数据）
    支持 Range 请求以便视频播放器可以 seek
    """
    try:
        if not verify_public_media_signature(
            request.path,
            request.args.get('expires'),
            request.args.get('signature'),
        ):
            abort(403, description="Media URL signature is missing, invalid, or expired")

        normalized_path = (file_path or '').replace('\\', '/').strip()
        normalized_path = normalized_path.lstrip('/')

        if normalized_path.startswith('api/video/'):
            normalized_path = normalized_path[len('api/video/'):]

        while normalized_path.startswith('videos/videos/'):
            normalized_path = normalized_path[len('videos/'):]

        videos_marker = '/videos/'
        videos_index = normalized_path.rfind(videos_marker)
        if videos_index != -1:
            normalized_path = normalized_path[videos_index + len(videos_marker):]

        if normalized_path.startswith('videos/'):
            relative_path = normalized_path[len('videos/'):]
        else:
            relative_path = normalized_path

        if not relative_path:
            abort(400, description="Invalid path format")

        base_path = os.path.abspath(VIDEO_SAVE_PATH)

        # 构建完整的文件路径
        full_path = os.path.join(base_path, relative_path)
        
        # 规范化路径，防止路径遍历攻击
        full_path = os.path.abspath(full_path)
        
        # 确保请求的文件在允许的基础路径内
        if not full_path.startswith(base_path + os.sep) and full_path != base_path:
            abort(403, description="Path traversal detected")
            
        # 检查文件是否存在
        if not os.path.exists(full_path) or not os.path.isfile(full_path):
            abort(404, description="Video not found")
            
        # 验证文件扩展名（只允许常见的视频格式）
        allowed_extensions = {'.mp4', '.avi', '.mov', '.mkv', '.webm', '.flv', '.wmv', '.m4v'}
        file_ext = Path(full_path).suffix.lower()
        if file_ext not in allowed_extensions:
            abort(400, description="File type not supported")

        mime_type = 'video/mp4' if file_ext == '.mp4' else f'video/{file_ext[1:]}'
        # Stream the file. Never slurp the whole mp4 into memory — that
        # used to OOM gunicorn workers and surface as nginx 502.
        return send_file(
            full_path,
            mimetype=mime_type,
            as_attachment=False,
            conditional=True,
            etag=True,
        )

    except HTTPException:
        raise
    except Exception as e:
        app.logger.error(f"Error serving video {file_path}: {str(e)}")
        abort(500, description=f"Error serving video {file_path}: {str(e)}")

# ========== 流检测API ==========

@app.route('/api/stream/detect', methods=['POST'])
@require_auth
def detect_stream_info():
    """检测视频流或本地采集设备的分辨率和帧率"""
    try:
        data = request.get_json(silent=True) or {}
        url = str(data.get('url') or '').strip()
        source_type = data.get('source_type')
        
        if not url:
            return jsonify({'success': False, 'error': '缺少URL参数'}), 400

        if is_v4l2_source(url, source_type):
            try:
                validated_path = validate_v4l2_device_path(url)
            except ValueError as exc:
                return jsonify({'success': False, 'error': str(exc)}), 400
            probe_body, probe_status = probe_local_video_device(validated_path)
            return jsonify(probe_body), probe_status
        
        # 使用ffprobe检测流信息
        try:
            # 根据URL类型构建不同的ffprobe命令
            if url.startswith('rtsp://'):
                # RTSP流需要特殊参数
                cmd = [
                    'ffprobe',
                    '-print_format', 'json',
                    '-show_streams',
                    '-select_streams', 'v:0',
                    '-rtsp_transport', 'tcp',  # 使用TCP传输
                    '-timeout', '5000000',   # 5秒超时（微秒）
                    '-analyzeduration', '2000000',  # 分析时长2秒
                    '-probesize', '2000000',  # 探测大小2MB
                    url
                ]
            elif url.startswith('rtmp://'):
                # RTMP流
                cmd = [
                    'ffprobe',
                    '-v', 'quiet',
                    '-print_format', 'json',
                    '-show_streams',
                    '-select_streams', 'v:0',
                    '-analyzeduration', '1000000',
                    '-probesize', '1000000',
                    url
                ]
            else:
                # HTTP/HTTPS/文件等其他类型
                cmd = [
                    'ffprobe',
                    '-v', 'quiet',
                    '-print_format', 'json',
                    '-show_streams',
                    '-select_streams', 'v:0',
                    '-analyzeduration', '2000000',  # 分析时长2秒
                    '-probesize', '2000000',  # 探测大小2MB
                    url
                ]
            
            # 设置超时时间（15秒，给RTSP流更多时间）
            result = subprocess.run(
                cmd, 
                capture_output=True, 
                text=True, 
                timeout=15,
                check=False  # 不自动抛出异常，我们手动处理
            )
            
            # 检查stderr是否有错误信息
            if result.returncode != 0:
                error_output = result.stderr.strip() if result.stderr else '未知错误'
                app.logger.error(f"ffprobe失败 (返回码 {result.returncode}): {error_output}")
                
                # 解析常见错误并提供更友好的提示
                if '503 ServerUnavailable' in error_output:
                    return jsonify({'success': False, 'error': 'RTSP服务器不可用（503），请检查摄像头是否在线或是否被其他客户端占用'}), 400
                elif '401 Unauthorized' in error_output or 'Authentication' in error_output:
                    return jsonify({'success': False, 'error': '认证失败，请检查用户名和密码是否正确'}), 400
                elif 'Connection refused' in error_output:
                    return jsonify({'success': False, 'error': '连接被拒绝，请检查IP地址和端口是否正确'}), 400
                elif 'Connection timed out' in error_output or 'timeout' in error_output.lower():
                    return jsonify({'success': False, 'error': '连接超时，请检查网络连接或摄像头是否可达'}), 400
                elif 'No route to host' in error_output:
                    return jsonify({'success': False, 'error': '无法到达主机，请检查网络配置'}), 400
                else:
                    return jsonify({'success': False, 'error': f'ffprobe执行失败: {error_output}'}), 400
            
            # 解析JSON输出
            if not result.stdout.strip():
                return jsonify({'success': False, 'error': 'ffprobe未返回任何数据，请检查URL是否正确'}), 400
                
            probe_data = json.loads(result.stdout)
            
            # 调试信息
            app.logger.info(f"ffprobe成功，流数量: {len(probe_data.get('streams', []))}")
            if result.stderr:
                app.logger.debug(f"ffprobe stderr: {result.stderr}")
            
            if not probe_data.get('streams'):
                # 如果没有找到视频流，尝试获取所有流信息
                if probe_data.get('format'):
                    format_info = probe_data['format']
                    return jsonify({
                        'success': False, 
                        'error': f'未找到视频流。格式信息: {format_info.get("format_name", "unknown")}, 时长: {format_info.get("duration", "unknown")}秒'
                    }), 400
                else:
                    return jsonify({'success': False, 'error': '无法解析流信息，请检查URL是否可访问'}), 400
            
            stream = probe_data['streams'][0]
            
            # 提取分辨率和帧率信息
            width = stream.get('width', 0)
            height = stream.get('height', 0)
            
            # 尝试获取帧率
            fps = 0
            if 'r_frame_rate' in stream:
                # 解析分数形式的帧率，如 "30/1"
                fps_str = stream['r_frame_rate']
                if '/' in fps_str:
                    num, den = fps_str.split('/')
                    fps = float(num) / float(den) if float(den) != 0 else 0
                else:
                    fps = float(fps_str)
            
            # 如果无法获取帧率，尝试使用avg_frame_rate
            if fps == 0 and 'avg_frame_rate' in stream:
                fps_str = stream['avg_frame_rate']
                if '/' in fps_str:
                    num, den = fps_str.split('/')
                    fps = float(num) / float(den) if float(den) != 0 else 0
                else:
                    fps = float(fps_str)
            
            # 如果仍然无法获取帧率，尝试使用fps
            if fps == 0 and 'fps' in stream:
                fps = float(stream['fps'])
            
            if width == 0 or height == 0:
                return jsonify({'success': False, 'error': '无法获取视频分辨率'}), 400
            
            return jsonify({
                'success': True,
                'width': int(width),
                'height': int(height),
                'fps': round(fps, 2) if fps > 0 else 0,
                'codec': stream.get('codec_name', 'unknown'),
                'duration': stream.get('duration', 0)
            })
            
        except subprocess.TimeoutExpired:
            return jsonify({'success': False, 'error': '检测超时（15秒），请检查URL是否可访问或网络连接是否正常'}), 400
        except FileNotFoundError:
            return jsonify({'success': False, 'error': 'ffprobe未安装，请安装FFmpeg: brew install ffmpeg'}), 400
        except json.JSONDecodeError as e:
            return jsonify({'success': False, 'error': f'解析ffprobe输出失败: {str(e)}'}), 400
        except Exception as e:
            return jsonify({'success': False, 'error': f'检测过程中发生错误: {str(e)}'}), 400
            
    except Exception as e:
        app.logger.error(f"流检测失败: {str(e)}")
        return jsonify({'success': False, 'error': f'检测失败: {str(e)}'}), 500

# ========== 管理后台页面路由 ==========

@app.route('/')
def index():
    return render_template('dashboard.html')

@app.route('/admin/algorithms')
def admin_algorithms():
    return render_template('algorithms.html')

@app.route('/admin/tasks')
@app.route('/admin/video-sources')
def admin_video_sources():
    return render_template('video_sources.html')

@app.route('/admin/alerts')
def admin_alerts():
    return render_template('alerts.html')

def _normalize_frontend_base_url(raw_url):
    candidate = str(raw_url or '').strip().rstrip('/')
    if not candidate or any(ord(ch) <= 32 for ch in candidate):
        return ''
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        return ''
    if (
        parsed.scheme not in ('http', 'https')
        or not parsed.hostname
        or (port is not None and not (1 <= port <= 65535))
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        return ''
    return candidate


def _resolve_frontend_port():
    for env_name in ('FRONTEND_PORT', 'HTTP_PORT'):
        raw = str(os.getenv(env_name) or '').strip()
        if not raw or not (raw.isascii() and raw.isdigit()):
            continue
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    return 8080


_LOCAL_LOOPBACK_ADDRS = ('127.0.0.1', '::1', '::ffff:127.0.0.1')
_FRONTEND_ASSET_FILENAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_FRONTEND_PROXY_TIMEOUT_SECONDS = 5.0
_FRONTEND_PROXY_SAFE_RESPONSE_HEADERS = ('Content-Type', 'Cache-Control')
_FRONTEND_PROXY_REDIRECT_STATUSES = (301, 302, 303, 307, 308)


def _sanitize_request_query_string():
    raw_query = request.query_string.decode('utf-8', errors='ignore')
    if '\r' in raw_query or '\n' in raw_query:
        return ''
    return raw_query


def _resolve_frontend_gpu_calculator_url():
    raw_query = _sanitize_request_query_string()
    query_suffix = f'?{raw_query}' if raw_query else ''

    for env_name in ('FRONTEND_PUBLIC_URL', 'FRONTEND_BASE_URL'):
        base_url = _normalize_frontend_base_url(os.getenv(env_name))
        if base_url:
            return f'{base_url}/gpu-calculator{query_suffix}'

    try:
        media_config = get_public_media_config()
        public_base_url = _normalize_frontend_base_url(
            getattr(media_config, 'public_base_url', '')
        )
    except Exception as exc:
        app.logger.warning(f'读取公共访问地址配置失败，回退默认前端重定向策略: {exc}')
        public_base_url = ''

    if public_base_url:
        return f'{public_base_url}/gpu-calculator{query_suffix}'

    remote_addr = str(request.remote_addr or '').strip().lower()
    if remote_addr in _LOCAL_LOOPBACK_ADDRS:
        frontend_port = _resolve_frontend_port()
        netloc = 'localhost' if frontend_port == 80 else f'localhost:{frontend_port}'
        return f'http://{netloc}/gpu-calculator{query_suffix}'

    return f'/gpu-calculator{query_suffix}'


def _resolve_internal_frontend_base_url():
    for env_name in ('FRONTEND_INTERNAL_URL', 'FRONTEND_PUBLIC_URL', 'FRONTEND_BASE_URL'):
        base_url = _normalize_frontend_base_url(os.getenv(env_name))
        if base_url:
            return base_url

    try:
        media_config = get_public_media_config()
        public_base_url = _normalize_frontend_base_url(
            getattr(media_config, 'public_base_url', '')
        )
    except Exception as exc:
        app.logger.warning(f'读取公共访问地址配置失败，回退本机前端转发地址: {exc}')
        public_base_url = ''

    if public_base_url:
        return public_base_url

    return f'http://127.0.0.1:{_resolve_frontend_port()}'


def _is_safe_frontend_asset_filename(filename):
    if not filename or filename.startswith('.') or '..' in filename:
        return False
    if '/' in filename or '\\' in filename:
        return False
    return bool(_FRONTEND_ASSET_FILENAME_RE.fullmatch(filename))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_internal_frontend_resource(
    target_url,
    method='GET',
    timeout=_FRONTEND_PROXY_TIMEOUT_SECONDS,
):
    req = urllib.request.Request(
        target_url,
        headers={'Accept-Encoding': 'identity'},
        method=method,
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    try:
        with opener.open(req, timeout=timeout) as upstream_resp:
            body = b'' if method == 'HEAD' else upstream_resp.read()
            headers = dict(upstream_resp.headers.items())
            return upstream_resp.status, body, headers
    except urllib.error.HTTPError as exc:
        try:
            body = b'' if method == 'HEAD' else exc.read()
            headers = dict(exc.headers.items()) if exc.headers else {}
            return exc.code, body, headers
        finally:
            exc.close()


def _proxy_internal_frontend_request(target_path, expect_static_asset=False):
    base_url = _resolve_internal_frontend_base_url()
    raw_query = _sanitize_request_query_string()
    query_suffix = f'?{raw_query}' if raw_query else ''
    target_url = f'{base_url}{target_path}{query_suffix}'
    method = 'HEAD' if request.method == 'HEAD' else 'GET'

    try:
        status_code, body, upstream_headers = _fetch_internal_frontend_resource(
            target_url,
            method=method,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        app.logger.warning(f'转发前端资源失败 ({target_path}): {exc}')
        return Response(
            b'' if method == 'HEAD' else 'Frontend service unavailable',
            status=502,
            mimetype='text/plain',
        )

    if status_code in _FRONTEND_PROXY_REDIRECT_STATUSES:
        app.logger.warning(f'前端上游返回非预期重定向 ({target_path}): status={status_code}')
        return Response(
            b'' if method == 'HEAD' else 'Frontend upstream returned unexpected redirect',
            status=502,
            mimetype='text/plain',
        )

    headers_lower = {str(k).lower(): str(v) for k, v in (upstream_headers or {}).items()}
    raw_content_type = headers_lower.get('content-type', '')
    media_type = raw_content_type.split(';', 1)[0].strip().lower()

    if (
        expect_static_asset
        and status_code < 400
        and media_type in ('text/html', 'application/xhtml+xml')
    ):
        return Response(
            b'' if method == 'HEAD' else 'Not Found',
            status=404,
            mimetype='text/plain',
        )

    safe_headers = {}
    for header_name in _FRONTEND_PROXY_SAFE_RESPONSE_HEADERS:
        header_value = headers_lower.get(header_name.lower())
        if header_value and '\r' not in header_value and '\n' not in header_value:
            safe_headers[header_name] = header_value

    return Response(
        b'' if method == 'HEAD' else body,
        status=status_code,
        headers=safe_headers,
    )


@app.route('/admin/gpu-calculator')
def admin_gpu_calculator():
    return redirect(_resolve_frontend_gpu_calculator_url(), code=302)


@app.route('/gpu-calculator', methods=['GET', 'HEAD'])
def frontend_gpu_calculator():
    return _proxy_internal_frontend_request('/gpu-calculator', expect_static_asset=False)


@app.route('/umi.js', methods=['GET', 'HEAD'])
@app.route('/umi.css', methods=['GET', 'HEAD'])
@app.route('/preload_helper.js', methods=['GET', 'HEAD'])
@app.route('/favicon.ico', methods=['GET', 'HEAD'])
def frontend_static_root_asset():
    target_path = request.path
    return _proxy_internal_frontend_request(
        target_path,
        expect_static_asset=target_path.endswith(('.js', '.css')),
    )


@app.route('/<string:chunk_name>.async.js', methods=['GET', 'HEAD'])
def frontend_async_js_asset(chunk_name):
    filename = f'{chunk_name}.async.js'
    if not _is_safe_frontend_asset_filename(filename):
        abort(404)
    return _proxy_internal_frontend_request(f'/{filename}', expect_static_asset=True)


@app.route('/<string:chunk_name>.chunk.css', methods=['GET', 'HEAD'])
def frontend_chunk_css_asset(chunk_name):
    filename = f'{chunk_name}.chunk.css'
    if not _is_safe_frontend_asset_filename(filename):
        abort(404)
    return _proxy_internal_frontend_request(f'/{filename}', expect_static_asset=True)

@app.route('/admin/roi-config')
def admin_roi_config():
    return render_template('roi_config.html')

# 添加简短的路由别名
@app.route('/tasks')
@app.route('/video-sources')
def video_sources():
    return render_template('video_sources.html')

@app.route('/algorithms')
def algorithms():
    return render_template('algorithms.html')

@app.route('/algorithm-wizard')
def algorithm_wizard():
    """算法配置向导"""
    return render_template('algorithm_wizard.html')

@app.route('/test-templates')
def test_templates():
    """测试检测器模板API"""
    return render_template('test_templates.html')

@app.route('/alerts')
def alerts():
    return render_template('alerts.html')

@app.route('/roi-config')
def roi_config():
    return render_template('roi_config.html')

@app.route('/alert-wall')
def alert_wall():
    """告警大屏页面"""
    return render_template('alert_wall.html')

# ========== 脚本管理页面路由 ==========

@app.route('/scripts')
def scripts():
    """脚本管理页面"""
    return render_template('scripts.html')

@app.route('/scripts/templates')
def script_templates():
    """脚本模板页面"""
    return render_template('script_templates.html')

@app.route('/admin/scripts')
def admin_scripts():
    """脚本管理页面（管理后台路径）"""
    return render_template('scripts.html')

# ========== 模型管理页面路由 ==========

@app.route('/models')
def models():
    """模型管理页面"""
    return render_template('models.html')

@app.route('/admin/models')
def admin_models():
    """模型管理页面（管理后台路径）"""
    return render_template('models.html')

@app.route('/workflows')
def workflows():
    """工作流管理页面"""
    return render_template('workflows.html')

@app.route('/admin/workflows')
def admin_workflows():
    """工作流管理页面（管理后台路径）"""
    return render_template('workflows.html')

@app.route('/api/upload/model', methods=['POST'])
@require_auth
@require_admin
def upload_model_file():
    try:
        if 'model_file' not in request.files:
            return jsonify({'success': False, 'error': '缺少文件字段 model_file'}), 400
        file = request.files['model_file']
        if file.filename == '':
            return jsonify({'success': False, 'error': '未选择文件'}), 400

        # 安全的文件名
        filename = secure_filename(file.filename)
        if not filename:
            return jsonify({'success': False, 'error': '无效的文件名'}), 400

        # 允许的扩展名
        allowed_exts = {'.pt', '.onnx', '.engine', '.bin', '.tflite', '.xml', '.param', '.json', '.rknn'}
        ext = os.path.splitext(filename)[1].lower()
        if ext not in allowed_exts:
            return jsonify({'success': False, 'error': '不支持的文件类型'}), 400

        # 创建存储路径（按日期分目录）
        date_dir = datetime.now().strftime('%Y%m%d')
        save_dir = os.path.join(MODEL_SAVE_PATH, date_dir)
        os.makedirs(save_dir, exist_ok=True)

        # 防止重名覆盖
        base, extname = os.path.splitext(filename)
        counter = 0
        final_name = filename
        while os.path.exists(os.path.join(save_dir, final_name)):
            counter += 1
            final_name = f"{base}_{counter}{extname}"

        save_path = os.path.join(save_dir, final_name)
        file.save(save_path)

        return jsonify({'success': True, 'saved_path': save_path})
    except Exception as e:
        app.logger.error(f"模型上传失败: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

# ========== 注册脚本管理API ==========
try:
    from app.web.api.scripts import register_scripts_api
    register_scripts_api(app)
    app.logger.info("脚本管理API已注册")
except ImportError as e:
    app.logger.warning(f"脚本管理API注册失败: {e}")

# ========== 注册模型管理API ==========
try:
    from app.web.api.models import register_models_api
    register_models_api(app)
    app.logger.info("模型管理API已注册")
except ImportError as e:
    app.logger.warning(f"模型管理API注册失败: {e}")

# ========== 注册检测器模板API ==========
try:
    app.logger.info("检测器模板API已注册")
except ImportError as e:
    app.logger.warning(f"检测器模板API注册失败: {e}")

# ========== 注册外部 API 管理API ==========
try:
    from app.web.api.external_apis import register_external_apis_api
    register_external_apis_api(app)
    from app.web.api.http_requests import register_http_requests_api
    register_http_requests_api(app)
    app.logger.info("外部 API 管理API已注册")
except ImportError as e:
    app.logger.warning(f"外部 API 管理API注册失败: {e}")

# ========== 注册对外集成 API 与 API Key 管理 ==========
try:
    from app.web.api.public_api import register_public_api
    register_public_api(app)
    app.logger.info("对外集成 API 与 API Key 管理已注册")
except ImportError as e:
    app.logger.warning(f"对外集成 API 注册失败: {e}")

# ========== 注册工作流管理API ==========
try:
    from app.web.api.workflows import register_workflows_api
    from app.web.api.workflow_debug import register_workflow_debug_api
    from app.web.api.people_flow import people_flow_bp
    register_workflows_api(app)
    register_workflow_debug_api(app)
    app.register_blueprint(people_flow_bp)
    app.logger.info("工作流管理API已注册")

except ImportError as e:
    app.logger.warning(f"检测器模板API注册失败: {e}")

# ========== 编排模板跨设备迁移 API ==========
try:
    from app.web.api.template_transfers import register_template_transfer_api
    register_template_transfer_api(app)
    app.logger.info("编排模板迁移API已注册")
except ImportError as e:
    app.logger.warning(f"编排模板迁移API注册失败: {e}")

# ========== 注册工作流测试API ==========
try:
    from app.web.api.workflow_test import register_workflow_test_api
    register_workflow_test_api(app)
    app.logger.info("工作流测试API已注册")
except ImportError as e:
    app.logger.warning(f"工作流测试API注册失败: {e}")

# ========== 注册视频源导入API ==========
try:
    from app.web.api.source_import import register_source_import_api
    register_source_import_api(app)
    app.logger.info("视频源导入API已注册")
except ImportError as e:
    app.logger.warning(f"视频源导入API注册失败: {e}")

# ========== 注册 ONVIF 扫描 API ==========
try:
    from app.web.api.onvif_scan import register_onvif_scan_api
    register_onvif_scan_api(app)
    app.logger.info("ONVIF 扫描 API 已注册")
except ImportError as e:
    app.logger.warning(f"ONVIF 扫描 API 注册失败: {e}")

# ========== 注册实时预览API（WebRTC / 最新检测帧）==========
try:
    from app.web.api.preview import register_preview_api
    register_preview_api(app)
    app.logger.info("实时预览API已注册")
except ImportError as e:
    app.logger.warning(f"实时预览API注册失败: {e}")

# ========== 注册告警导出 API ==========
from app.web.api.alert_exports import register_alert_exports_api
register_alert_exports_api(app)
app.logger.info("告警导出API已注册")

# ========== 注册离线许可证 API ==========
from app.web.api.license import register_license_api
register_license_api(app)

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5002)
