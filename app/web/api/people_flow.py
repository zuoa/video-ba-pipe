"""Authenticated cross-workflow people flow dashboard."""

from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import re
from uuid import uuid4

from flask import Blueprint, Response, jsonify, request, send_file

from app.core.database_models import (
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    ReIdModelBundle,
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
from app.core.people_flow_dedup import recompute_dedup_for_date
from app.core.people_flow_dedup_config import (
    get_people_flow_dedup_config,
    get_people_flow_dedup_status,
    save_people_flow_dedup_config,
    validate_people_flow_dedup_payload,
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
PEOPLE_FLOW_REGIONS_SETTING_KEY = 'people_flow_regions'
MAX_TITLE_LENGTH = 60
MAX_REGION_NAME_LENGTH = 60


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
        'dedup': get_people_flow_dedup_config().to_dict(),
        'dedup_runtime': get_people_flow_dedup_status(),
    })


@people_flow_bp.put('/settings')
@require_auth
@require_admin
def update_settings():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or ('title' not in payload and 'dedup' not in payload):
        return jsonify({'error': '请提供有效的页面标题或去重配置'}), 400

    updated_by = current_username('admin') or 'admin'
    title = _get_saved_title()
    if 'title' in payload:
        raw_title = payload.get('title')
        if raw_title is None:
            raw_title = ''
        if not isinstance(raw_title, str):
            return jsonify({'error': '页面标题必须为文本'}), 400
        title = ' '.join(raw_title.strip().split())
        if len(title) > MAX_TITLE_LENGTH:
            return jsonify({'error': f'页面标题不能超过 {MAX_TITLE_LENGTH} 个字符'}), 400

    dedup_cfg = get_people_flow_dedup_config()
    if 'dedup' in payload:
        validated, err = validate_people_flow_dedup_payload(payload['dedup'], base=dedup_cfg)
        if err is not None or validated is None:
            return jsonify({'error': err or '去重配置无效'}), 400
        if validated.model_bundle_id is not None:
            bundle = ReIdModelBundle.get_or_none(ReIdModelBundle.id == validated.model_bundle_id)
            if bundle is None:
                return jsonify({'error': '所选 ReID 模型包不存在'}), 400
            if not bundle.enabled:
                return jsonify({'error': '所选 ReID 模型包已禁用'}), 400
        dedup_cfg = validated

    if 'title' in payload:
        now = datetime.now()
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

    if 'dedup' in payload:
        dedup_cfg = save_people_flow_dedup_config(dedup_cfg, updated_by=updated_by)

    return jsonify({
        'title': title,
        'can_edit': True,
        'dedup': dedup_cfg.to_dict(),
        'dedup_runtime': get_people_flow_dedup_status(),
    })


@people_flow_bp.post('/dedup/recompute')
@require_auth
@require_admin
def recompute_dedup():
    from app.config import PEOPLE_CROSSING_DETAIL_RETENTION_DAYS

    payload = request.get_json(silent=True) or {}
    raw_date = str(payload.get('date') or '').strip()
    now = datetime.now(REPORT_TIMEZONE)
    try:
        selected_date = date.fromisoformat(raw_date)
    except ValueError:
        return jsonify({'error': '请提供有效的日期 (YYYY-MM-DD)'}), 400

    if selected_date > now.date():
        return jsonify({'error': '不能重算未来日期的客流去重'}), 400

    retention_days = max(1, int(PEOPLE_CROSSING_DETAIL_RETENTION_DAYS or 90))
    earliest_date = now.date() - timedelta(days=retention_days)
    if selected_date < earliest_date:
        return jsonify({'error': f'仅支持重算最近 {retention_days} 天保留期内的客流去重'}), 400

    requested_by = current_username('admin') or 'admin'
    queued_events = recompute_dedup_for_date(selected_date, requested_by=requested_by)
    return jsonify({
        'date': selected_date.isoformat(),
        'queued_events': queued_events,
        'status': 'queued',
    }), 202


def _counting_workflows(workflows):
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
    return counting_workflows


def _saved_regions_value():
    database = SystemSetting._meta.database
    if not database.table_exists(SystemSetting._meta.table_name):
        return None
    record = SystemSetting.get_or_none(SystemSetting.key == PEOPLE_FLOW_REGIONS_SETTING_KEY)
    return record.value if record is not None else None


def _regions_version(value):
    return sha256((value or '').encode('utf-8')).hexdigest()


def _region_settings(regions, version, configured):
    return jsonify({
        'regions': regions,
        'version': version,
        'configured': configured,
        'can_edit': is_admin_user(),
    })


@people_flow_bp.get('/regions')
@require_auth
def get_regions():
    value = _saved_regions_value()
    stored = json.loads(value) if value else {'regions': [], 'workflow_refs': {}}
    workflow_refs = stored['workflow_refs']
    visible_ids = set()
    if workflow_refs:
        stored_ids = [int(id_) for id_ in workflow_refs]
        workflows = _counting_workflows(_visible_workflows().where(Workflow.id.in_(stored_ids)))
        for workflow in workflows:
            # SQLite can reuse the numeric ID of a deleted workflow.
            if workflow_refs[str(workflow.id)] in (workflow.portable_id, f'created:{workflow.created_at}'):
                visible_ids.add(workflow.id)

    admin = is_admin_user()
    visible_regions = []
    for region in stored['regions']:
        ids = [id_ for id_ in region['workflow_ids'] if id_ in visible_ids]
        if ids or admin:
            visible_regions.append({**region, 'workflow_ids': ids})
    return _region_settings(visible_regions, _regions_version(value), bool(stored['regions']))


@people_flow_bp.put('/regions')
@require_auth
@require_admin
def update_regions():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get('regions'), list):
        return jsonify({'error': '请提供有效的区域配置'}), 400

    previous = _saved_regions_value()
    conflict = (jsonify({'error': '区域配置已更新，请刷新页面后重试'}), 409)
    if payload.get('version') != _regions_version(previous):
        return conflict

    regions = []
    region_ids = set()
    names = set()
    workflow_ids = set()
    for region in payload['regions']:
        if not isinstance(region, dict):
            return jsonify({'error': '请提供有效的区域配置'}), 400
        id_ = region.get('id')
        if id_ is None:
            id_ = uuid4().hex
        if not isinstance(id_, str) or not re.fullmatch(r'[0-9a-f]{32}', id_) or id_ in region_ids:
            return jsonify({'error': '请提供有效的区域配置'}), 400
        raw_name = region.get('name')
        name = ' '.join(raw_name.split()) if isinstance(raw_name, str) else ''
        if not 0 < len(name) <= MAX_REGION_NAME_LENGTH:
            return jsonify({'error': '区域名称须为 1 至 60 个字符'}), 400
        if name.casefold() in names:
            return jsonify({'error': '区域名称不能重复'}), 400
        ids = region.get('workflow_ids')
        if not isinstance(ids, list) or any(type(value) is not int or not 0 < value <= 2147483647 for value in ids):
            return jsonify({'error': '请选择有效的客流编排'}), 400
        region_ids.add(id_)
        names.add(name.casefold())
        workflow_ids.update(ids)
        regions.append({'id': id_, 'name': name, 'workflow_ids': list(dict.fromkeys(ids))})

    workflow_refs = {}
    if workflow_ids:
        available = _counting_workflows(_visible_workflows().where(Workflow.id.in_(workflow_ids)))
        workflow_refs = {
            workflow.id: workflow.portable_id or f'created:{workflow.created_at}'
            for workflow in available
        }
        if workflow_refs.keys() != workflow_ids:
            return jsonify({'error': '部分客流编排已不可用，请刷新页面后重试'}), 400

    value = json.dumps({'regions': regions, 'workflow_refs': workflow_refs}, ensure_ascii=False)
    now = datetime.now()
    updated_by = current_username('admin') or 'admin'
    updated = SystemSetting.insert(
        key=PEOPLE_FLOW_REGIONS_SETTING_KEY,
        value=value,
        description='客流监测区域与编排',
        updated_at=now,
        updated_by=updated_by,
    ).on_conflict(
        conflict_target=[SystemSetting.key],
        where=(SystemSetting.value == previous),
        update={
            SystemSetting.value: value,
            SystemSetting.updated_at: now,
            SystemSetting.updated_by: updated_by,
        },
    ).as_rowcount().execute()
    if not updated:
        return conflict
    return _region_settings(regions, _regions_version(value), bool(regions))


@people_flow_bp.get('/workflows')
@require_auth
def list_counting_workflows():
    counting_workflows = _counting_workflows(_visible_workflows().order_by(Workflow.name, Workflow.id))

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

    raw_only_unique = (request.args.get('only_unique') or '').strip().lower()
    only_unique = raw_only_unique in ('1', 'true', 'yes', 'on')
    visitor_id = (request.args.get('visitor_id') or '').strip() or None
    if visitor_id and len(visitor_id) > 32:
        return jsonify({'error': '访客编号参数无效'}), 400

    events, total = list_crossing_events(
        workflow_ids,
        day_start,
        end,
        direction=direction or None,
        limit=limit,
        only_unique=only_unique,
        visitor_id=visitor_id,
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
