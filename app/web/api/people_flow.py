"""Authenticated cross-workflow people flow dashboard."""

from datetime import date, datetime, time, timedelta, timezone

from flask import Blueprint, jsonify, request

from app.core.database_models import PeopleCrossingEvent, PeopleCrossingHourly, VideoSource, Workflow
from app.core.people_counting import summarize_people_flow, workflow_counting_configs
from app.web.api.auth import apply_owner_scope, require_auth


people_flow_bp = Blueprint('people_flow', __name__, url_prefix='/api/people-flow')
# The dashboard uses the reporting day shared by the deployed video boxes.
REPORT_TIMEZONE = timezone(timedelta(hours=8))


def _visible_workflows():
    return apply_owner_scope(Workflow.select().where(Workflow.is_template == False), Workflow)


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
    now = datetime.now(REPORT_TIMEZONE)
    try:
        selected_date = date.fromisoformat(request.args.get('date', ''))
        workflow_ids = {int(value) for value in request.args.getlist('workflow_id')}
        if selected_date > now.date() or not workflow_ids or any(not 0 < id_ <= 2147483647 for id_ in workflow_ids):
            raise ValueError()
        day_start = int(datetime.combine(selected_date, time.min, REPORT_TIMEZONE).timestamp())
    except (ValueError, OverflowError, OSError):
        return jsonify({'error': '请输入有效的统计日期和编排 ID'}), 400

    visible_ids = {
        workflow.id for workflow in _visible_workflows().select(Workflow.id).where(Workflow.id.in_(workflow_ids))
    }
    if visible_ids != workflow_ids:
        return jsonify({'error': '无法访问所选编排'}), 403

    end = min(now.timestamp(), day_start + 86400)
    return jsonify({'day_start': day_start, 'end': end, 'updated_at': now.timestamp(),
                    **summarize_people_flow(workflow_ids, day_start, end)})
