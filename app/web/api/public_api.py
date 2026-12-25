"""System API-key management and versioned public integration APIs."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from copy import deepcopy
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import current_app, jsonify, request, send_file
from peewee import IntegrityError

from app.config import DEFAULT_DECODE_HEIGHT, DEFAULT_DECODE_WIDTH
from app.core.audit_log import record_audit_log
from app.core.database_models import ApiKey, VideoSource, Workflow, db
from app.core.mediamtx_client import mediamtx_client
from app.core.source_stream_switch import (
    clear_deferred_stream_switch,
    defer_stream_switch,
)
from app.core.license_service import LicenseError, quota_capacity
from app.core.time_schedule import validate_workflow_time_schedule_nodes
from app.core.detection_filter import validate_workflow_detection_filter_nodes
from app.core.video_probe import normalize_video_codec
from app.core.video_source_types import (
    get_effective_source_type,
    infer_video_source_type,
    is_v4l2_source,
    normalize_source_config,
    serialize_source_config,
    supports_webrtc_preview,
    validate_v4l2_device_path,
)
from app.core.webhook_workflow_config import mask_workflow_webhook_secrets
from app.core.http_request_workflow import mask_workflow_http_request_secrets
from app.core.workflow_runtime import (
    normalize_source_node_fields,
    validate_template_source_node,
)
from app.core.workflow_configuration import (
    ConfigurationError,
    apply_entry_configuration,
    configuration_view,
    dry_run_value,
    validate_fields,
)
from app.core.workflow_configuration_service import (
    check_version,
    configure_batch,
    runtime_workflow,
    save_configurations,
    validate_configuration,
)
from app.web.api.auth import current_username, require_admin, require_auth


API_KEY_PREFIX = 'vbp_'
API_INTEGRATION_OWNER = 'api-integration'
_SAFE_SOURCE_CODE_PATTERN = re.compile(r'^[A-Za-z0-9._~-]+$')
_INTEGER_STRING_PATTERN = re.compile(r'^[+-]?\d+$')

# docs/ 目录位于仓库根目录(app/web/api/public_api.py 上三级)
_DOCS_DIR = Path(__file__).resolve().parents[3] / 'docs'


def _success(data=None, status=200):
    return jsonify({'success': True, 'data': data}), status


def _error(code, message, status):
    return jsonify({'success': False, 'code': code, 'message': message}), status


def _configuration_endpoint(func):
    """Translate configuration errors without exposing unexpected exceptions."""
    @wraps(func)
    def decorated(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except ConfigurationError as exc:
            details = exc.details or [{}]
            if 'workflow_id' in kwargs:
                details = [{'workflow_id': kwargs['workflow_id'], **item} for item in details]
            return jsonify({
                'success': False, 'code': exc.code, 'message': str(exc),
                'details': details,
            }), exc.status
        except Exception:
            current_app.logger.exception('运行编排配置操作失败')
            return _error('internal_error', '配置操作失败', 500)
    return decorated


def _hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode('utf-8')).hexdigest()


def _generate_api_key() -> str:
    return f'{API_KEY_PREFIX}{secrets.token_urlsafe(32)}'


def require_api_key(func):
    """Authenticate a public API call using the X-API-Key header."""

    @wraps(func)
    def decorated(*args, **kwargs):
        raw_key = (request.headers.get('X-API-Key') or '').strip()
        if not raw_key:
            return _error('api_key_required', '缺少 X-API-Key 请求头', 401)

        key_hash = _hash_api_key(raw_key)
        api_key = (
            ApiKey.select()
            .where((ApiKey.key_hash == key_hash) & (ApiKey.enabled == True))
            .first()
        )
        if api_key is None:
            return _error('invalid_api_key', 'API Key 无效或已禁用', 401)

        now = datetime.now()
        ApiKey.update(last_used_at=now).where(ApiKey.id == api_key.id).execute()
        request.api_key = {
            'id': api_key.id,
            'name': api_key.name,
        }
        return func(*args, **kwargs)

    return decorated


def _serialize_api_key(item: ApiKey):
    return {
        'id': item.id,
        'name': item.name,
        'key_prefix': item.key_prefix,
        'enabled': item.enabled,
        'created_at': item.created_at.isoformat() if item.created_at else None,
        'last_used_at': item.last_used_at.isoformat() if item.last_used_at else None,
        'created_by': item.created_by,
    }


def _serialize_source(source: VideoSource):
    source_type = get_effective_source_type(source)
    return {
        'id': source.id,
        'name': source.name,
        'enabled': source.enabled,
        'source_code': source.source_code,
        'source_type': source_type,
        'source_url': source.source_url,
        'source_config': (
            normalize_source_config('v4l2', getattr(source, 'source_config_json', None))
            if source_type == 'v4l2'
            else {}
        ),
        'source_decode_width': source.source_decode_width,
        'source_decode_height': source.source_decode_height,
        'source_fps': source.source_fps,
        'source_codec': getattr(source, 'source_codec', 'unknown'),
        'decode_keyframes_only': getattr(source, 'decode_keyframes_only', None),
        'webrtc_preview_supported': supports_webrtc_preview(source),
        'status': source.status,
    }


def _serialize_workflow(workflow: Workflow):
    source = workflow.video_source if workflow.video_source_id is not None else None
    template = workflow.source_template if workflow.source_template_id is not None else None
    return {
        'id': workflow.id,
        'name': workflow.name,
        'description': workflow.description,
        'workflow_data': mask_workflow_http_request_secrets(
            mask_workflow_webhook_secrets(workflow.data_dict)
        ),
        'is_active': workflow.is_active,
        'is_template': workflow.is_template,
        'source_template_id': workflow.source_template_id,
        'source_template_name': template.name if template is not None else None,
        'video_source_id': workflow.video_source_id,
        'source_code': source.source_code if source is not None else None,
        'config_version': workflow.config_version,
        'created_at': workflow.created_at.isoformat() if workflow.created_at else None,
        'updated_at': workflow.updated_at.isoformat() if workflow.updated_at else None,
    }


def _get_source_by_code(source_code: str):
    return VideoSource.get_or_none(VideoSource.source_code == source_code)


def _sync_mediamtx_path(app, source: VideoSource, source_url: str | None = None):
    effective_url = source_url or source.source_url
    if is_v4l2_source(effective_url, getattr(source, 'source_type', None)):
        return
    try:
        mediamtx_client.register_path(
            source.source_code,
            effective_url,
        )
    except Exception as exc:
        app.logger.warning(
            'MediaMTX 路径同步失败（忽略）source=%s: %s',
            source.source_code,
            exc,
        )


def _parse_positive_integer(value, field_name):
    if isinstance(value, bool):
        raise ValueError(f'{field_name} 必须是正整数')
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and _INTEGER_STRING_PATTERN.fullmatch(value.strip()):
        parsed = int(value.strip())
    else:
        raise ValueError(f'{field_name} 必须是正整数')
    if parsed <= 0:
        raise ValueError(f'{field_name} 必须是正整数')
    return parsed


def _validate_positive_integer(data, field_name, default=None):
    if field_name not in data:
        return default
    return _parse_positive_integer(data[field_name], field_name)


def _parse_template_id(value):
    try:
        return _parse_positive_integer(value, 'template_workflow_id')
    except ValueError as exc:
        raise ValueError('template_workflow_id 必须是正整数') from exc


def _validate_source_code(source_code: str):
    if len(source_code) > 255:
        raise ValueError('source_code 不能超过 255 个字符')
    if not _SAFE_SOURCE_CODE_PATTERN.fullmatch(source_code):
        raise ValueError(
            'source_code 只能包含字母、数字、点、下划线、波浪号和连字符'
        )


def _generate_workflow_name(source: VideoSource, template: Workflow) -> str:
    name = f'{source.name}-{template.name}'
    return name if len(name) <= 50 else f'{name[:47]}...'


def register_public_api(app):
    """Register admin API-key management and /openapi/v1 endpoints."""

    @app.route('/api/system/api-keys', methods=['GET'])
    @require_auth
    @require_admin
    def list_api_keys():
        keys = ApiKey.select().order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
        return jsonify({
            'success': True,
            'keys': [_serialize_api_key(item) for item in keys],
        })

    @app.route('/api/system/api-keys', methods=['POST'])
    @require_auth
    @require_admin
    def create_api_key():
        data = request.get_json(silent=True) or {}
        name = str(data.get('name') or '').strip()
        if not name:
            return jsonify({'success': False, 'error': 'Key 名称不能为空'}), 400
        if len(name) > 100:
            return jsonify({'success': False, 'error': 'Key 名称不能超过 100 个字符'}), 400

        raw_key = _generate_api_key()
        try:
            item = ApiKey.create(
                name=name,
                key_prefix=raw_key[:12],
                key_hash=_hash_api_key(raw_key),
                enabled=True,
                created_at=datetime.now(),
                created_by=current_username('admin'),
            )
        except IntegrityError:
            return jsonify({'success': False, 'error': 'Key 名称已存在'}), 409

        payload = _serialize_api_key(item)
        record_audit_log(
            'api_key.create',
            status='success',
            target_type='api_key',
            target_id=item.id,
            target_name=item.name,
            details={'key_prefix': item.key_prefix},
        )
        payload['key'] = raw_key
        return jsonify({
            'success': True,
            'key': payload,
            'message': 'API Key 已生成，请立即复制保存，之后无法再次查看完整 Key',
        }), 201

    @app.route('/api/system/api-keys/<int:key_id>', methods=['PATCH'])
    @require_auth
    @require_admin
    def update_api_key(key_id):
        item = ApiKey.get_or_none(ApiKey.id == key_id)
        if item is None:
            return jsonify({'success': False, 'error': 'API Key 不存在'}), 404
        data = request.get_json(silent=True) or {}
        if 'enabled' not in data or not isinstance(data['enabled'], bool):
            return jsonify({'success': False, 'error': 'enabled 必须是布尔值'}), 400
        item.enabled = data['enabled']
        item.save(only=[ApiKey.enabled])
        record_audit_log(
            'api_key.update',
            status='success',
            target_type='api_key',
            target_id=item.id,
            target_name=item.name,
            details={'enabled': bool(item.enabled), 'key_prefix': item.key_prefix},
        )
        return jsonify({'success': True, 'key': _serialize_api_key(item)})

    def _serve_doc_file(filename, download_name, mimetype):
        file_path = (_DOCS_DIR / filename).resolve()
        if not file_path.is_file() or file_path.parent != _DOCS_DIR:
            return jsonify({'success': False, 'error': '文档文件不存在'}), 404
        return send_file(
            file_path,
            as_attachment=True,
            download_name=download_name,
            mimetype=mimetype,
        )

    @app.route('/api/system/openapi/spec', methods=['GET'])
    @require_auth
    def download_openapi_spec():
        return _serve_doc_file(
            'openapi.yaml',
            'video-ba-pipe-openapi.yaml',
            'application/yaml',
        )

    @app.route('/api/system/openapi/guide', methods=['GET'])
    @require_auth
    def download_openapi_guide():
        return _serve_doc_file(
            'openapi_usage.md',
            'video-ba-pipe-api-usage.md',
            'text/markdown',
        )

    @app.route('/openapi/v1/video-sources', methods=['POST'])
    @require_api_key
    def public_create_video_source():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _error('invalid_request', '请求体必须是 JSON 对象', 400)

        source_code = str(data.get('source_code') or '').strip()
        name = str(data.get('name') or '').strip()
        source_url = str(data.get('source_url') or '').strip()
        if not source_code or not name or not source_url:
            return _error(
                'missing_required_field',
                'source_code、name 和 source_url 为必填字段',
                400,
            )
        try:
            _validate_source_code(source_code)
        except ValueError as exc:
            return _error('invalid_field', str(exc), 400)
        if 'enabled' in data and not isinstance(data['enabled'], bool):
            return _error('invalid_field', 'enabled 必须是布尔值', 400)
        if (
            'decode_keyframes_only' in data
            and data['decode_keyframes_only'] is not None
            and not isinstance(data['decode_keyframes_only'], bool)
        ):
            return _error('invalid_field', 'decode_keyframes_only 必须是布尔值或 null', 400)

        try:
            source_type = infer_video_source_type(source_url, data.get('source_type'))
            if source_type == 'v4l2':
                source_url = validate_v4l2_device_path(source_url)
            source_config_json = serialize_source_config(
                source_type, data.get('source_config')
            )
            with quota_capacity('video_sources'):
                source = VideoSource.create(
                    name=name,
                    enabled=data.get('enabled', True),
                    source_code=source_code,
                    source_type=source_type,
                    source_url=source_url,
                    source_config_json=source_config_json,
                    source_decode_width=_validate_positive_integer(
                        data, 'source_decode_width', DEFAULT_DECODE_WIDTH
                    ),
                    source_decode_height=_validate_positive_integer(
                        data, 'source_decode_height', DEFAULT_DECODE_HEIGHT
                    ),
                    source_fps=_validate_positive_integer(data, 'source_fps', 5),
                    source_codec=(
                        'unknown'
                        if source_type == 'v4l2'
                        else normalize_video_codec(
                            data.get('source_codec'), allow_unknown=True
                        )
                    ),
                    decode_keyframes_only=(
                        None if source_type == 'v4l2' else data.get('decode_keyframes_only')
                    ),
                    status='STOPPED',
                    decoder_pid=None,
                    created_by=API_INTEGRATION_OWNER,
                )
        except LicenseError as exc:
            return _error(exc.code, exc.message, 403)
        except IntegrityError:
            return _error('source_code_exists', '视频源编码已存在', 409)
        except ValueError as exc:
            return _error('invalid_field', str(exc), 400)

        _sync_mediamtx_path(app, source)
        return _success(_serialize_source(source), 201)

    @app.route('/openapi/v1/video-sources/<string:source_code>', methods=['PATCH'])
    @require_api_key
    def public_update_video_source(source_code):
        source = _get_source_by_code(source_code)
        if source is None:
            return _error('video_source_not_found', '视频源不存在', 404)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            return _error('invalid_request', '请求体必须是非空 JSON 对象', 400)

        forbidden_fields = {'source_code', 'source_url', 'status', 'decoder_pid'}
        forbidden = sorted(forbidden_fields.intersection(data))
        if forbidden:
            return _error(
                'field_not_allowed',
                f"不允许通过此接口修改字段: {', '.join(forbidden)}",
                400,
            )
        allowed_fields = {
            'name',
            'enabled',
            'source_decode_width',
            'source_decode_height',
            'source_fps',
            'source_codec',
            'decode_keyframes_only',
            'source_config',
        }
        unknown = sorted(set(data) - allowed_fields)
        if unknown:
            return _error(
                'unknown_field',
                f"未知字段: {', '.join(unknown)}",
                400,
            )

        try:
            if 'name' in data:
                name = str(data['name'] or '').strip()
                if not name:
                    raise ValueError('name 不能为空')
                source.name = name
            if 'enabled' in data:
                if not isinstance(data['enabled'], bool):
                    raise ValueError('enabled 必须是布尔值')
                source.enabled = data['enabled']
            for field_name in (
                'source_decode_width',
                'source_decode_height',
                'source_fps',
            ):
                if field_name in data:
                    setattr(
                        source,
                        field_name,
                        _validate_positive_integer(data, field_name),
                    )
            if 'source_codec' in data:
                source.source_codec = normalize_video_codec(
                    data.get('source_codec'), allow_unknown=True
                )
            if 'decode_keyframes_only' in data:
                value = data['decode_keyframes_only']
                if value is not None and not isinstance(value, bool):
                    raise ValueError('decode_keyframes_only 必须是布尔值或 null')
                source.decode_keyframes_only = value
            if 'source_config' in data:
                source.source_config_json = serialize_source_config(
                    get_effective_source_type(source),
                    data.get('source_config'),
                )
            source.save()
        except ValueError as exc:
            return _error('invalid_field', str(exc), 400)

        return _success(_serialize_source(source))

    @app.route(
        '/openapi/v1/video-sources/<string:source_code>/source-url',
        methods=['PUT'],
    )
    @require_api_key
    def public_update_video_source_url(source_code):
        source = _get_source_by_code(source_code)
        if source is None:
            return _error('video_source_not_found', '视频源不存在', 404)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _error('invalid_request', '请求体必须是 JSON 对象', 400)
        source_url = str(data.get('source_url') or '').strip()
        if not source_url:
            return _error('invalid_field', 'source_url 不能为空', 400)
        unknown = sorted(
            set(data) - {'source_url', 'switch_stream_immediately'}
        )
        if unknown:
            return _error(
                'unknown_field',
                f"未知字段: {', '.join(unknown)}",
                400,
            )

        switch_immediately = data.get('switch_stream_immediately', False)
        if not isinstance(switch_immediately, bool):
            return _error(
                'invalid_field',
                'switch_stream_immediately 必须是布尔值',
                400,
            )

        previous_source_url = source.source_url
        previous_source_codec = getattr(source, 'source_codec', 'unknown')
        changed = previous_source_url != source_url
        running = (
            source.enabled
            and source.status in {'STARTING', 'RUNNING', 'DRAINING'}
        )
        if changed:
            with db.atomic():
                source.source_url = source_url
                source.source_codec = 'unknown'
                source.save(only=[VideoSource.source_url, VideoSource.source_codec])
                if running and not switch_immediately:
                    defer_stream_switch(
                        source.id,
                        active_url=previous_source_url,
                        active_codec=previous_source_codec,
                        pending_url=source.source_url,
                        requested_by=(
                            f"api-key:{request.api_key['id']}"
                        ),
                    )
                    stream_switch = 'deferred'
                else:
                    clear_deferred_stream_switch(source.id)
                    stream_switch = 'immediate' if running else 'next_start'
            if stream_switch != 'deferred':
                _sync_mediamtx_path(app, source)
        else:
            stream_switch = 'unchanged'

        payload = {
            'source_code': source.source_code,
            'source_url': source.source_url,
            'changed': changed,
            'switch_stream_immediately': switch_immediately,
            'stream_switch': stream_switch,
            'reload_scheduled': bool(
                changed and running and switch_immediately
            ),
            'switch_deferred': bool(
                changed and running and not switch_immediately
            ),
        }
        return _success(payload, 202 if changed and running else 200)

    @app.route('/openapi/v1/workflow-templates', methods=['GET'])
    @require_api_key
    def public_list_workflow_templates():
        query = (
            Workflow.select()
            .where(Workflow.is_template == True)
            .order_by(Workflow.updated_at.desc(), Workflow.id.desc())
        )
        items = [_serialize_workflow(item) for item in query]
        return _success({'items': items, 'total': len(items)})

    @app.route('/openapi/v1/workflow-activations', methods=['POST'])
    @require_api_key
    def public_activate_workflow():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _error('invalid_request', '请求体必须是 JSON 对象', 400)
        source_code = str(data.get('source_code') or '').strip()
        try:
            template_id = _parse_template_id(data.get('template_workflow_id'))
        except ValueError:
            return _error(
                'invalid_field', 'template_workflow_id 必须是正整数', 400
            )
        if not source_code:
            return _error('missing_required_field', 'source_code 为必填字段', 400)

        source = _get_source_by_code(source_code)
        if source is None:
            return _error('video_source_not_found', '视频源不存在', 404)
        template = Workflow.get_or_none(Workflow.id == template_id)
        if template is None or not template.is_template:
            return _error('workflow_template_not_found', '编排模板不存在', 404)

        template_data = template.data_dict
        valid, message = validate_template_source_node(template_data)
        if not valid:
            return _error('invalid_workflow_template', message, 400)
        valid, message = validate_workflow_detection_filter_nodes(template_data)
        if not valid:
            return _error('invalid_workflow_template', message, 400)
        valid, message = validate_workflow_time_schedule_nodes(template_data)
        if not valid:
            return _error('invalid_workflow_template', message, 400)

        existing = (
            Workflow.select()
            .where(
                (Workflow.source_template == template.id)
                & (Workflow.video_source == source.id)
            )
            .first()
        )
        created = False
        workflow = existing
        if workflow is None:
            workflow_data = normalize_source_node_fields(
                deepcopy(template_data), source
            )
            now = datetime.now()
            try:
                with db.atomic():
                    workflow = Workflow.create(
                        name=_generate_workflow_name(source, template),
                        description=f"从模板 '{template.name}' 复制",
                        workflow_data=json.dumps(workflow_data),
                        is_active=True,
                        is_template=False,
                        source_template=template,
                        video_source=source,
                        created_at=now,
                        updated_at=now,
                        created_by=API_INTEGRATION_OWNER,
                    )
                created = True
            except IntegrityError:
                workflow = (
                    Workflow.select()
                    .where(
                        (Workflow.source_template == template.id)
                        & (Workflow.video_source == source.id)
                    )
                    .first()
                )
                if workflow is None:
                    raise

        if not workflow.is_active:
            Workflow.update(
                is_active=True,
                updated_at=datetime.now(),
            ).where(Workflow.id == workflow.id).execute()
            workflow.is_active = True

        payload = {
            'workflow_id': workflow.id,
            'template_workflow_id': template.id,
            'source_code': source.source_code,
            'created': created,
            'is_active': True,
        }
        return _success(payload, 201 if created else 200)

    @app.route(
        '/openapi/v1/workflows/<int:workflow_id>/deactivate', methods=['POST']
    )
    @require_api_key
    def public_deactivate_workflow(workflow_id):
        workflow = Workflow.get_or_none(Workflow.id == workflow_id)
        if workflow is None:
            return _error('workflow_not_found', '编排不存在', 404)
        if workflow.is_template:
            return _error(
                'workflow_template_not_deactivatable', '编排模板不能去激活', 400
            )
        if workflow.is_active:
            Workflow.update(
                is_active=False,
                updated_at=datetime.now(),
            ).where(Workflow.id == workflow.id).execute()
            workflow.is_active = False
            from app.core.workflow_debug_log import stop_debug_session
            stop_debug_session(workflow.id, reason='deactivated')
        return _success({'workflow_id': workflow.id, 'is_active': False})

    @app.route('/openapi/v1/workflows', methods=['GET'])
    @require_api_key
    def public_list_workflows():
        source_code = (request.args.get('source_code') or '').strip()
        query = Workflow.select().where(Workflow.is_template == False)
        if source_code:
            source = _get_source_by_code(source_code)
            if source is None:
                return _error('video_source_not_found', '视频源不存在', 404)
            query = query.where(Workflow.video_source == source.id)
        query = query.order_by(Workflow.updated_at.desc(), Workflow.id.desc())
        items = [_serialize_workflow(item) for item in query]
        return _success({'items': items, 'total': len(items)})

    @app.route('/openapi/v1/workflows/<int:workflow_id>/configuration', methods=['GET'])
    @require_api_key
    @_configuration_endpoint
    def public_workflow_configuration(workflow_id):
        return _success(configuration_view(runtime_workflow(workflow_id)))

    def configure_entry(workflow_id, node_type, field):
        data = request.get_json(silent=True)
        validate_fields(data, {'expected_version', 'dry_run', field}, {'expected_version', field})
        dry_run = dry_run_value(data)
        workflow = runtime_workflow(workflow_id)
        check_version(workflow, data['expected_version'])
        graph, change = apply_entry_configuration(workflow.data_dict, node_type, data[field])
        validate_configuration(graph, workflow_id)
        version = workflow.config_version
        if not dry_run and change['action'] != 'unchanged':
            versions = save_configurations({workflow_id: graph}, {workflow_id: version}, db)
            version = versions[str(workflow_id)]
        return _success({
            'workflow_id': workflow_id, 'config_version': version,
            'dry_run': dry_run, 'change': change,
            'configuration': data[field],
            'is_active': workflow.is_active,
            'message': '预检通过' if dry_run else '配置已保存，已激活编排将异步加载',
        })

    @app.route('/openapi/v1/workflows/<int:workflow_id>/configuration/time-schedule', methods=['PUT'])
    @require_api_key
    @_configuration_endpoint
    def public_configure_time_schedule(workflow_id):
        return configure_entry(workflow_id, 'time_schedule', 'weekly_schedule')

    @app.route('/openapi/v1/workflows/<int:workflow_id>/configuration/roi', methods=['PUT'])
    @require_api_key
    @_configuration_endpoint
    def public_configure_roi(workflow_id):
        return configure_entry(workflow_id, 'roi_draw', 'roi_regions')

    @app.route('/openapi/v1/workflows/batch-config', methods=['POST'])
    @require_api_key
    @_configuration_endpoint
    def public_batch_configure_workflows():
        return _success(configure_batch(request.get_json(silent=True), db))
