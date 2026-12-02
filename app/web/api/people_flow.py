"""Authenticated cross-workflow people flow dashboard."""

from datetime import date, datetime, time, timedelta, timezone

from flask import Blueprint, Response, jsonify, request, send_file

from app.core.database_models import (
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    SystemSetting,
    VideoSource,
    Workflow,
)
from app.core.people_counting import (
    list_crossing_events,
    parse_crossing_bbox,
    render_crossing_crop_jpeg,
    resolve_crossing_crop_path,
    summarize_people_flow,
    workflow_counting_configs,
)
from app.web.api.auth import (
    apply_owner_scope,
    current_username,
    is_admin_user,
    require_admin,
    require_auth,
)


people_flow_bp = Blueprint('people_flow', __name__, url_prefix='/api/people-flow')
# The dashboard uses the reporting day shared by the deployed video boxes.
REPORT_TIMEZONE = timezone(timedelta(hours=8))
PEOPLE_FLOW_TITLE_SETTING_KEY = 'people_flow_title'
MAX_TITLE_LENGTH = 60


def _visible_workflows():
    return apply_owner_scope(Workflow.select().where(Workflow.is_template == False), Workflow)


def _parse_day_and_workflows():
    now = datetime.now(REPORT_TIMEZONE)
    try:
        selected_date = date.fromisoformat(request.args.get('date', ''))
        workflow_ids = {int(value) for value in request.args.getlist('workflow_id')}
        if selected_date > now.date() or not workflow_ids or any(not 0 < id_ <= 2147483647 for id_ in workflow_ids):
            raise ValueError()
        day_start = int(datetime.combine(selected_date, time.min, REPORT_TIMEZONE).timestamp())
    except (ValueError, OverflowError, OSError):
        return None, (jsonify({'error': '请输入有效的统计日期和编排 ID'}), 400)

    visible_ids = {
        workflow.id for workflow in _visible_workflows().select(Workflow.id).where(Workflow.id.in_(workflow_ids))
    }
    if visible_ids != workflow_ids:
        return None, (jsonify({'error': '无法访问所选编排'}), 403)

    end = min(now.timestamp(), day_start + 86400)
    return (now, day_start, end, workflow_ids), None


def _get_saved_title() -> str:
    database = SystemSetting._meta.database
    if not database.table_exists(SystemSetting._meta.table_name):
        return ''
    record = SystemSetting.get_or_none(SystemSetting.key == PEOPLE_FLOW_TITLE_SETTING_KEY)
    if record is None or not record.value:
        return ''
    return str(record.value).strip()[:MAX_TITLE_LENGTH]


@people_flow_bp.get('/settings')
@require_auth
def get_settings():
    return jsonify({
        'title': _get_saved_title(),
        'can_edit': is_admin_user(),
    })


@people_flow_bp.put('/settings')
@require_auth
@require_admin
def update_settings():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or 'title' not in payload:
        return jsonify({'error': '请提供有效的页面标题'}), 400
    raw_title = payload.get('title')
    if raw_title is None:
        raw_title = ''
    if not isinstance(raw_title, str):
        return jsonify({'error': '页面标题必须为文本'}), 400
    title = ' '.join(raw_title.strip().split())
    if len(title) > MAX_TITLE_LENGTH:
        return jsonify({'error': f'页面标题不能超过 {MAX_TITLE_LENGTH} 个字符'}), 400

    now = datetime.now()
    updated_by = current_username('admin') or 'admin'
    SystemSetting.insert(
        key=PEOPLE_FLOW_TITLE_SETTING_KEY,
        value=title,
        description='客流监测页面标题',
        updated_at=now,
        updated_by=updated_by,
    ).on_conflict(
        conflict_target=[SystemSetting.key],
        update={
            SystemSetting.value: title,
            SystemSetting.updated_at: now,
            SystemSetting.updated_by: updated_by,
        },
    ).execute()
    return jsonify({
        'title': title,
        'can_edit': True,
    })


@people_flow_bp.get('/workflows')
@require_auth
def list_counting_workflows():
    workflows = _visible_workflows().order_by(Workflow.name, Workflow.id)
    database = Workflow._meta.database
    for model, field in ((PeopleCrossingHourly, PeopleCrossingHourly.id),
                         (PeopleCrossingEvent, PeopleCrossingEvent.event_id)):
        if database.table_exists(model._meta.table_name):
            history = model.select(field).where(model.workflow == Workflow.id).limit(1)
            workflows = workflows.select_extend(history.alias('has_history'))
            break

    counting_workflows = []
    for workflow in workflows:
        if getattr(workflow, 'has_history', None) is None:
            nodes = [node for node in workflow.data_dict.get('nodes') or [] if isinstance(node, dict)]
            configs = workflow_counting_configs(nodes)
            if not any(config.get('counting_gates') for config in configs.values()):
                continue
        counting_workflows.append(workflow)

    source_ids = {workflow.video_source_id for workflow in counting_workflows} - {None}
    sources = {}
    if source_ids:
        sources = {
            source['id']: source for source in apply_owner_scope(
                VideoSource.select(VideoSource.id, VideoSource.name, VideoSource.source_code).where(
                    VideoSource.id.in_(source_ids),
                ), VideoSource,
            ).dicts()
        }

    return jsonify({'workflows': [
        {
            'id': workflow.id,
            'name': workflow.name,
            'is_active': workflow.is_active,
            'source': sources.get(workflow.video_source_id),
        }
        for workflow in counting_workflows
    ]})


@people_flow_bp.get('/summary')
@require_auth
def get_summary():
    parsed, error_response = _parse_day_and_workflows()
    if error_response is not None:
        return error_response
    now, day_start, end, workflow_ids = parsed
    return jsonify({'day_start': day_start, 'end': end, 'updated_at': now.timestamp(),
                    **summarize_people_flow(workflow_ids, day_start, end)})


@people_flow_bp.get('/events')
@require_auth
def get_events():
    parsed, error_response = _parse_day_and_workflows()
    if error_response is not None:
        return error_response
    now, day_start, end, workflow_ids = parsed

    direction = (request.args.get('direction') or '').strip().lower()
    if direction and direction not in ('in', 'out'):
        return jsonify({'error': '方向参数无效'}), 400

    raw_limit = request.args.get('limit')
    limit = 36
    if raw_limit is not None and raw_limit != '':
        try:
            limit = int(raw_limit)
        except ValueError:
            return jsonify({'error': '条数参数无效'}), 400
        if limit < 1 or limit > 100:
            return jsonify({'error': '条数参数需在 1 至 100 之间'}), 400

    events, total = list_crossing_events(
        workflow_ids,
        day_start,
        end,
        direction=direction or None,
        limit=limit,
    )
    return jsonify({
        'day_start': day_start,
        'end': end,
        'updated_at': now.timestamp(),
        'total': total,
        'events': events,
    })


def _find_visible_crossing_event(event_id: str):
    database = PeopleCrossingEvent._meta.database
    if not database.table_exists(PeopleCrossingEvent._meta.table_name):
        return None
    visible_workflows = _visible_workflows().select(Workflow.id)
    return (
        PeopleCrossingEvent.select(
            PeopleCrossingEvent.event_id,
            PeopleCrossingEvent.crop_path,
            PeopleCrossingEvent.frame_path,
            PeopleCrossingEvent.crop_bbox,
        )
        .where(
            (PeopleCrossingEvent.event_id == event_id)
            & (PeopleCrossingEvent.workflow.in_(visible_workflows))
        )
        .first()
    )


@people_flow_bp.get('/events/<event_id>/crop')
@require_auth
def get_event_crop(event_id: str):
    event = _find_visible_crossing_event(event_id)
    if event is None:
        return jsonify({'error': '抓拍不存在'}), 404

    if event.crop_path:
        crop_file = resolve_crossing_crop_path(event.crop_path)
        if crop_file is not None and crop_file.is_file():
            response = send_file(crop_file, mimetype='image/jpeg', max_age=3600)
            response.headers['Cache-Control'] = 'private, max-age=3600'
            return response

    if event.frame_path:
        frame_file = resolve_crossing_crop_path(event.frame_path)
        if frame_file is not None and frame_file.is_file():
            bbox = parse_crossing_bbox(event.crop_bbox)
            if bbox is not None:
                payload = render_crossing_crop_jpeg(frame_file, bbox)
                if payload:
                    response = Response(payload, mimetype='image/jpeg')
                    response.headers['Cache-Control'] = 'private, max-age=3600'
                    return response
            response = send_file(frame_file, mimetype='image/jpeg', max_age=3600)
            response.headers['Cache-Control'] = 'private, max-age=3600'
            return response

    return jsonify({'error': '抓拍文件不存在'}), 404


@people_flow_bp.get('/events/<event_id>/frame')
@require_auth
def get_event_frame(event_id: str):
    event = _find_visible_crossing_event(event_id)
    if event is None or not event.frame_path:
        return jsonify({'error': '抓拍大图不存在'}), 404

    frame_file = resolve_crossing_crop_path(event.frame_path)
    if frame_file is None or not frame_file.is_file():
        return jsonify({'error': '抓拍大图文件不存在'}), 404

    response = send_file(frame_file, mimetype='image/jpeg', max_age=3600)
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response
