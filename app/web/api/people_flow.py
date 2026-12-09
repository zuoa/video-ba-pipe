"""Authenticated cross-workflow people flow dashboard."""

from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
from hashlib import sha256
from hmac import compare_digest, digest
import json
from math import isfinite
import os
import re
from uuid import uuid4

from flask import Blueprint, Response, jsonify, make_response, request, send_file, url_for
from peewee import PostgresqlDatabase

from app.core.database_models import (
    PeopleCrossingDeliveryTask,
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    ReIdModelBundle,
    SystemSetting,
    VideoSource,
    Workflow,
)
from app.core.people_counting import (
    find_crossing_snapshot,
    list_crossing_events,
    render_crossing_crop_jpeg,
    resolve_crossing_crop_path,
    summarize_people_flow,
    summarize_people_flow_trend,
    workflow_counting_configs,
)
from app.core.people_flow_dedup import recompute_dedup_for_date
from app.core.people_flow_dedup_config import (
    get_people_flow_dedup_config,
    get_people_flow_dedup_status,
    save_people_flow_dedup_config,
    validate_people_flow_dedup_payload,
)
from app.core.public_media_config import verify_public_media_signature
from app.web.api.auth import (
    SECRET_KEY,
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
PEOPLE_FLOW_DISPLAY_ENABLED_KEY = 'people_flow_display_enabled'
MAX_TITLE_LENGTH = 60
MAX_REGION_NAME_LENGTH = 60
DISPLAY_SNAPSHOT_LIMIT = 6
DISPLAY_SNAPSHOT_TTL = 30
DISPLAY_ID = re.compile(r'[a-f0-9]{32}')
DISPLAY_SECRET = re.compile(r'[a-f0-9]{64}')


def _visible_workflows():
    return apply_owner_scope(Workflow.select().where(~Workflow.is_template), Workflow)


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


def _region_workflow_ids(workflow_refs, workflows):
    if not workflow_refs:
        return set()
    stored_ids = [int(id_) for id_ in workflow_refs]
    workflows = _counting_workflows(workflows.where(Workflow.id.in_(stored_ids)))
    # SQLite can reuse the numeric ID of a deleted workflow.
    return {
        workflow.id for workflow in workflows
        if workflow_refs[str(workflow.id)] in (workflow.portable_id, f'created:{workflow.created_at}')
    }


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
    visible_ids = _region_workflow_ids(stored['workflow_refs'], _visible_workflows())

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
    database = PeopleCrossingEvent._meta.database
    # Crossing detail and hourly totals must come from the same snapshot.
    options = {'isolation_level': 'REPEATABLE READ'} if isinstance(database, PostgresqlDatabase) else {}
    with database.atomic(**options):
        summary = summarize_people_flow(workflow_ids, day_start, end, include_peak=True)
    return jsonify({'day_start': day_start, 'end': end, 'updated_at': now.timestamp(), **summary})


@people_flow_bp.get('/trend')
@require_auth
def get_trend():
    parsed, error_response = _parse_day_and_workflows()
    if error_response is not None:
        return error_response
    now, day_start, _, workflow_ids = parsed
    selected = datetime.fromtimestamp(day_start, REPORT_TIMEZONE).date()
    period = request.args.get('period')

    if period == 'year':
        dates = [date(selected.year, month, 1) for month in range(1, 13)] + [date(selected.year + 1, 1, 1)]
    elif period == 'month':
        first = selected.replace(day=1)
        next_month = (first + timedelta(days=32)).replace(day=1)
        dates = [first + timedelta(days=day) for day in range((next_month - first).days + 1)]
    elif period == 'week':
        monday = selected - timedelta(days=selected.weekday())
        dates = [monday + timedelta(days=day) for day in range(8)]
    else:
        return jsonify({'error': '客流趋势周期无效'}), 400

    boundaries = [int(datetime.combine(day, time.min, REPORT_TIMEZONE).timestamp()) for day in dates]
    end = min(now.timestamp(), boundaries[-1])
    values = summarize_people_flow_trend(
        workflow_ids, boundaries, end, include_unique=request.args.get('include_unique') == 'true',
    )
    return jsonify({
        'live': now.timestamp() < boundaries[-1],
        'buckets': [
            {'start': start, 'end': stop, 'values': bucket}
            for start, stop, bucket in zip(boundaries, boundaries[1:], values)
        ],
    })


def _display_enabled():
    setting = SystemSetting.get_or_none(SystemSetting.key == PEOPLE_FLOW_DISPLAY_ENABLED_KEY)
    return setting is not None and setting.value == 'true'


@people_flow_bp.get('/display/settings')
@require_auth
@require_admin
def get_display_settings():
    return jsonify(enabled=_display_enabled())


@people_flow_bp.put('/display/settings')
@require_auth
@require_admin
def update_display_settings():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get('enabled'), bool):
        return jsonify(error='enabled must be a boolean'), 400

    enabled = payload['enabled']
    changes = {
        'value': json.dumps(enabled),
        'updated_at': datetime.now(),
        'updated_by': current_username('admin'),
    }
    SystemSetting.insert(
        key=PEOPLE_FLOW_DISPLAY_ENABLED_KEY,
        description='HDMI 客流大屏开关',
        **changes,
    ).on_conflict(conflict_target=[SystemSetting.key], update=changes).execute()
    return jsonify(enabled=enabled)


def _display_workflow_ids():
    region_id = os.environ.get('PEOPLE_FLOW_DISPLAY_REGION_ID', '')
    if not DISPLAY_ID.fullmatch(region_id):
        return set()
    value = _saved_regions_value()
    if not value:
        return set()
    stored = json.loads(value)
    refs = stored['workflow_refs']
    region = next((region for region in stored['regions'] if region['id'] == region_id), None)
    if region is None:
        return set()
    selected = {str(id_): refs[str(id_)] for id_ in region['workflow_ids'] if str(id_) in refs}
    return _region_workflow_ids(selected, Workflow.select().where(~Workflow.is_template))


def _require_display(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        expected = os.environ.get('PEOPLE_FLOW_DISPLAY_TOKEN_SHA256', '')
        scheme, _, token = request.headers.get('Authorization', '').partition(' ')
        if not DISPLAY_SECRET.fullmatch(expected):
            response = make_response(jsonify(error='Display is disabled'), 404)
        elif (scheme.lower() != 'bearer' or not DISPLAY_SECRET.fullmatch(token)
              or not compare_digest(sha256(token.encode('ascii')).hexdigest(), expected)):
            response = make_response(jsonify(error='Unauthorized'), 401)
        else:
            response = make_response(f(*args, **kwargs))
        response.headers['Cache-Control'] = 'private, no-store'
        return response
    return decorated


def _require_display_data(f):
    @_require_display
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _display_enabled():
            return jsonify(error='Display is turned off'), 403
        workflow_ids = _display_workflow_ids()
        if not workflow_ids:
            return jsonify(error='Display region has no counting workflows'), 409
        return f(workflow_ids, *args, **kwargs)
    return decorated


@people_flow_bp.get('/display/status')
@_require_display
def get_display_status():
    return jsonify(enabled=_display_enabled())


def _display_day():
    now = datetime.now(REPORT_TIMEZONE)
    start = datetime.combine(now.date(), time.min, REPORT_TIMEZONE)
    return now.date().isoformat(), int(start.timestamp()), now.timestamp()


def _display_snapshots(workflow_ids, start, end):
    event = PeopleCrossingEvent
    has_crop = event.crop_path.is_null(False) & (event.crop_path != '')
    has_crop_source = (
        event.frame_path.is_null(False) & (event.frame_path != '')
        & event.crop_bbox.is_null(False) & (event.crop_bbox != '')
    )
    return list(
        event.select(event.event_id, event.direction, event.occurred_at)
        .where(event.workflow.in_(workflow_ids), event.occurred_at >= start,
               event.occurred_at < end, has_crop | has_crop_source)
        .order_by(event.occurred_at.desc(), event.event_id.desc())
        .limit(DISPLAY_SNAPSHOT_LIMIT)
    )


def _display_snapshot_signature(event_id, expires):
    # Bind grants to the current device and region across API workers.
    region = os.environ['PEOPLE_FLOW_DISPLAY_REGION_ID']
    token_hash = os.environ['PEOPLE_FLOW_DISPLAY_TOKEN_SHA256']
    grant = f'people-flow-display:{region}:{token_hash}:{event_id}:{expires}'
    return digest(SECRET_KEY.encode('utf-8'), grant.encode('ascii'), 'sha256').hex()


def _has_display_snapshot_grant(event_id, now):
    expiry, _, signature = request.args.get('ticket', '').partition('.')
    if not DISPLAY_SECRET.fullmatch(signature):
        return False
    try:
        expires = int(expiry)
    except ValueError:
        return False
    return (
        now < expires <= now + DISPLAY_SNAPSHOT_TTL
        and compare_digest(signature, _display_snapshot_signature(event_id, expires))
    )


@people_flow_bp.get('/display/summary')
@_require_display_data
def get_display_summary(workflow_ids):
    day, start, end = _display_day()
    summary = summarize_people_flow(workflow_ids, start, end, include_dedup=False)
    hours = [hour for hour in summary['hours'] if start <= hour['start'] < end]
    events = _display_snapshots(workflow_ids, start, end)
    expires = int(datetime.now(REPORT_TIMEZONE).timestamp()) + DISPLAY_SNAPSHOT_TTL
    return jsonify(
        date=day,
        in_count=sum(hour['in_count'] for hour in hours),
        out_count=sum(hour['out_count'] for hour in hours),
        updated_at=end,
        snapshots=[
            {
                'id': event.event_id,
                'direction': event.direction,
                'occurred_at': event.occurred_at,
                'image_url': url_for(
                    '.get_display_snapshot',
                    event_id=event.event_id,
                    ticket=f'{expires}.{_display_snapshot_signature(event.event_id, expires)}',
                ),
            }
            for event in events
        ],
    )


@people_flow_bp.get('/display/snapshots/<event_id>')
@_require_display_data
def get_display_snapshot(workflow_ids, event_id):
    not_found = jsonify(error='Snapshot not found'), 404
    _, start, end = _display_day()
    if not DISPLAY_ID.fullmatch(event_id) or not _has_display_snapshot_grant(event_id, end):
        return not_found

    event = PeopleCrossingEvent.get_or_none(
        PeopleCrossingEvent.event_id == event_id,
        PeopleCrossingEvent.workflow.in_(workflow_ids),
        PeopleCrossingEvent.occurred_at >= start,
        PeopleCrossingEvent.occurred_at < end,
    )
    if event is None:
        return not_found

    crop = resolve_crossing_crop_path(event.crop_path)
    if crop is not None and crop.is_file():
        try:
            return send_file(crop, mimetype='image/jpeg', conditional=False)
        except FileNotFoundError:
            pass
    frame = resolve_crossing_crop_path(event.frame_path)
    payload = render_crossing_crop_jpeg(frame, event.crop_bbox)
    return Response(payload, mimetype='image/jpeg') if payload else not_found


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

    try:
        offset = int(request.args.get('offset', '0'))
        if not 0 <= offset <= 2147483647:
            raise ValueError()
    except ValueError:
        return jsonify({'error': '偏移量参数无效'}), 400

    raw_only_unique = (request.args.get('only_unique') or '').strip().lower()
    only_unique = raw_only_unique in ('1', 'true', 'yes', 'on')
    visitor_id = (request.args.get('visitor_id') or '').strip() or None
    if visitor_id and len(visitor_id) > 32:
        return jsonify({'error': '访客编号参数无效'}), 400

    before = None
    before_at = request.args.get('before_at')
    before_id = request.args.get('before_id')
    if before_at is not None or before_id is not None:
        try:
            timestamp = float(before_at)
            if not isfinite(timestamp) or not before_id or len(before_id) > 32 or visitor_id:
                raise ValueError()
            before = (timestamp, before_id)
        except (TypeError, ValueError):
            return jsonify({'error': '客流记录分页参数无效'}), 400

    events, total = list_crossing_events(
        workflow_ids,
        day_start,
        end,
        direction=direction or None,
        limit=limit,
        offset=offset,
        only_unique=only_unique,
        visitor_id=visitor_id,
        before=before,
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
            PeopleCrossingEvent.frame_overlay,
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
    return _send_crossing_crop(event)


@people_flow_bp.get('/media/<event_id>/crop')
def get_delivered_event_crop(event_id: str):
    if not verify_public_media_signature(request.path, request.args.get('expires'), request.args.get('signature')):
        return jsonify({'error': '抓拍链接签名无效或已过期'}), 403
    event = (
        PeopleCrossingEvent.select(
            PeopleCrossingEvent.crop_path, PeopleCrossingEvent.frame_path, PeopleCrossingEvent.crop_bbox,
        )
        .join(PeopleCrossingDeliveryTask)
        .where((PeopleCrossingEvent.event_id == event_id) & (PeopleCrossingDeliveryTask.delivery_mode == 'url'))
        .first()
    )
    return _send_crossing_crop(event)


def _send_crossing_crop(event):
    if event is None:
        return jsonify({'error': '抓拍不存在'}), 404
    path, bbox = find_crossing_snapshot(event)
    if path is None:
        return jsonify({'error': '抓拍文件不存在'}), 404
    payload = render_crossing_crop_jpeg(path, bbox) if bbox else None
    if payload:
        response = Response(payload, mimetype='image/jpeg')
    else:
        response = send_file(path, mimetype='image/jpeg', max_age=3600)
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response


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
    if event.frame_overlay:
        response.headers['X-People-Flow-Overlay'] = event.frame_overlay
        response.headers['Access-Control-Expose-Headers'] = 'X-People-Flow-Overlay'
    return response
