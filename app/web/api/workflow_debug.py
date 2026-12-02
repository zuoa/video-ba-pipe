"""
编排调试模式 API

提供按需开启/停止调试、查询调试会话状态、过滤读取/下载/清空运行日志的接口。
日志仅存储在共享文件系统 LOG_SAVE_PATH/workflow_debug 下，不写入数据库。
"""
from flask import Response, jsonify, request, stream_with_context

from app.core.database_models import VideoSource, Workflow
from app.core.workflow_debug_log import (
    DebugSessionActiveError,
    clear_debug_session,
    get_workflow_debug_summary,
    iter_workflow_debug_log_lines,
    read_workflow_debug_logs,
    start_debug_session,
    stop_debug_session,
)
from app.core.workflow_runtime import extract_source_id_from_workflow_data
from app.web.api.auth import current_username, require_auth, require_resource_owner


def _parse_bool_arg(value, default: bool = True) -> bool:
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


def _check_source_running_warning(workflow: Workflow):
    """检查编排关联视频源状态，未在运行时返回非阻塞提示。"""
    source_id = workflow.video_source_id or extract_source_id_from_workflow_data(workflow.data_dict)
    if not source_id:
        return '该编排未绑定视频源，开启调试后可能暂无运行日志产生'
    source = VideoSource.get_or_none(VideoSource.id == source_id)
    if source is None:
        return f'绑定的视频源 (#{source_id}) 不存在，开启调试后可能暂无运行日志产生'
    if source.status not in ('RUNNING', 'STARTING'):
        return f'绑定视频源「{source.name}」当前状态为 {source.status}，待视频源运行后才会产生帧执行日志'
    return None


def register_workflow_debug_api(app):
    """注册编排调试日志相关路由。"""

    def _load_owned_runtime_workflow(workflow_id: int, allow_template: bool = False):
        workflow = Workflow.get_or_none(Workflow.id == workflow_id)
        if workflow is None:
            return None, (jsonify({'error': '工作流不存在'}), 404)
        owner_response = require_resource_owner(workflow)
        if owner_response:
            return None, owner_response
        if not allow_template and workflow.is_template:
            return None, (
                jsonify({
                    'error': '编排模板不参与调度运行，不支持进入调试模式',
                    'code': 'template_not_debuggable',
                }),
                400,
            )
        return workflow, None

    @app.route('/api/workflows/<int:workflow_id>/debug/start', methods=['POST'])
    @require_auth
    def start_workflow_debug(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        if not workflow.is_active:
            return jsonify({
                'error': '仅运行中的编排可进入调试模式，请先激活编排',
                'code': 'workflow_inactive',
            }), 400

        payload = request.get_json(silent=True) or {}
        max_duration_seconds = payload.get('max_duration_seconds') if isinstance(payload, dict) else None
        summary, already_active = start_debug_session(
            workflow.id,
            started_by=current_username(),
            max_duration_seconds=max_duration_seconds,
        )
        warning = _check_source_running_warning(workflow)
        return jsonify({
            'message': '编排已在调试模式中' if already_active else '已进入调试模式，正在记录运行日志',
            'workflow_id': workflow.id,
            'already_active': already_active,
            'debug_session': summary,
            'warning': warning,
        })

    @app.route('/api/workflows/<int:workflow_id>/debug/stop', methods=['POST'])
    @require_auth
    def stop_workflow_debug(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        summary = stop_debug_session(workflow.id, reason='manual')
        return jsonify({
            'message': '已停止调试模式',
            'workflow_id': workflow.id,
            'debug_session': summary,
        })

    @app.route('/api/workflows/<int:workflow_id>/debug/status', methods=['GET'])
    @require_auth
    def get_workflow_debug_status(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        summary = get_workflow_debug_summary(workflow.id)
        return jsonify({
            'workflow_id': workflow.id,
            'workflow_name': workflow.name,
            'is_active': bool(workflow.is_active),
            'debug_session': summary,
        })

    @app.route('/api/workflows/<int:workflow_id>/debug/logs', methods=['GET'])
    @require_auth
    def get_workflow_debug_logs(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        level = request.args.get('level')
        node_id = request.args.get('node_id')
        query = request.args.get('q')
        tail = _parse_bool_arg(request.args.get('tail'), default=True)
        try:
            limit = int(request.args.get('limit', 500))
        except (TypeError, ValueError):
            limit = 500
        try:
            offset = int(request.args.get('offset', 0))
        except (TypeError, ValueError):
            offset = 0

        result = read_workflow_debug_logs(
            workflow.id,
            level=level,
            node_id=node_id,
            query=query,
            limit=limit,
            offset=offset,
            tail=tail,
        )
        return jsonify({
            'workflow_id': workflow.id,
            'workflow_name': workflow.name,
            'is_active': bool(workflow.is_active),
            **result,
        })

    @app.route('/api/workflows/<int:workflow_id>/debug/logs/download', methods=['GET'])
    @require_auth
    def download_workflow_debug_logs(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        summary = get_workflow_debug_summary(workflow.id)
        if not summary.get('has_logs'):
            return jsonify({'error': '暂无可下载的调试日志'}), 404

        session_id = summary.get('session_id') or 'latest'
        filename = f'workflow-{workflow.id}-debug-{session_id}.log'
        return Response(
            stream_with_context(
                iter_workflow_debug_log_lines(workflow.id, workflow_name=workflow.name)
            ),
            mimetype='text/plain; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Cache-Control': 'no-store',
            },
        )

    @app.route('/api/workflows/<int:workflow_id>/debug/logs', methods=['DELETE'])
    @require_auth
    def clear_workflow_debug_logs(workflow_id):
        workflow, err = _load_owned_runtime_workflow(workflow_id)
        if err:
            return err

        try:
            summary = clear_debug_session(workflow.id)
        except DebugSessionActiveError as exc:
            return jsonify({'error': str(exc), 'code': 'debug_session_active'}), 400

        return jsonify({
            'message': '调试日志已清空',
            'workflow_id': workflow.id,
            'debug_session': summary,
        })
