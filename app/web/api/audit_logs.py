"""Admin API endpoints for querying and exporting security audit logs."""

from __future__ import annotations

from datetime import datetime
from flask import Blueprint, Response, jsonify, request

from app.core.audit_log import (
    parse_iso_datetime,
    query_audit_logs,
    render_audit_logs_csv,
)
from app.web.api.auth import require_admin, require_auth

audit_logs_bp = Blueprint('audit_logs', __name__, url_prefix='/api/audit-logs')


def _parse_filter_params():
    action = (request.args.get('action') or '').strip() or None
    status = (request.args.get('status') or '').strip().lower() or None
    if status not in ('success', 'failure'):
        status = None
    keyword = (request.args.get('keyword') or request.args.get('q') or '').strip() or None
    start_time = parse_iso_datetime(request.args.get('start_time') or request.args.get('start'))
    end_time = parse_iso_datetime(request.args.get('end_time') or request.args.get('end'))
    return {
        'action': action,
        'status': status,
        'keyword': keyword,
        'start_time': start_time,
        'end_time': end_time,
    }


@audit_logs_bp.route('', methods=['GET'])
@audit_logs_bp.route('/', methods=['GET'])
@require_auth
@require_admin
def list_audit_logs():
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    try:
        page_size = max(1, min(100, int(request.args.get('page_size', 20))))
    except ValueError:
        page_size = 20

    filters = _parse_filter_params()
    result = query_audit_logs(
        page=page,
        page_size=page_size,
        **filters,
    )
    return jsonify({
        'success': True,
        **result,
    })


@audit_logs_bp.route('/export', methods=['GET'])
@require_auth
@require_admin
def export_audit_logs():
    filters = _parse_filter_params()
    csv_body = render_audit_logs_csv(**filters)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'audit_logs_{stamp}.csv'
    return Response(
        csv_body,
        mimetype='text/csv; charset=utf-8',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'no-store',
        },
    )
