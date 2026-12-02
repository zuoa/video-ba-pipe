from datetime import datetime
import hashlib
import json
import os

import pytest
from flask import Flask
from peewee import SqliteDatabase

from app.core import workflow_debug_log as debug_log
from app.core.database_models import (
    ApiKey,
    BaseModel,
    User,
    VideoSource,
    Workflow,
)
from app.web.api import public_api, workflow_debug as workflow_debug_api, workflows as workflows_api
from app.web.api.auth import generate_token


@pytest.fixture
def debug_api_client(tmp_path, monkeypatch):
    monkeypatch.setattr(debug_log, 'WORKFLOW_DEBUG_DIR', str(tmp_path))
    monkeypatch.setattr(debug_log, 'WORKFLOW_DEBUG_STATE_POLL_INTERVAL_SECONDS', 0.05)
    debug_log.reset_debug_manager_cache()

    test_db = SqliteDatabase(':memory:', pragmas={'foreign_keys': 1})
    models = list(BaseModel.__subclasses__())

    with test_db.bind_ctx(models):
        test_db.connect()
        test_db.create_tables(models)
        monkeypatch.setattr(workflows_api, 'db', test_db)

        owner = User.create(
            username='wf-owner',
            password_hash='unused',
            role='user',
            created_at=datetime.now(),
        )
        other = User.create(
            username='other-user',
            password_hash='unused',
            role='user',
            created_at=datetime.now(),
        )
        source = VideoSource.create(
            name='Gate Cam',
            source_code='gate-001',
            source_url='rtsp://example/gate',
            status='RUNNING',
            created_by=owner.username,
        )

        raw_key = 'test-public-api-key'
        ApiKey.create(
            name='test-key',
            key_prefix=raw_key[:8],
            key_hash=hashlib.sha256(raw_key.encode('utf-8')).hexdigest(),
            enabled=True,
            created_at=datetime.now(),
            created_by=owner.username,
        )

        app = Flask(__name__)
        app.config['TESTING'] = True
        workflows_api.register_workflows_api(app)
        workflow_debug_api.register_workflow_debug_api(app)
        public_api.register_public_api(app)

        owner_headers = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        other_headers = {'Authorization': f'Bearer {generate_token(other.id, other.username, other.role)}'}
        api_key_headers = {'X-API-Key': raw_key}

        yield {
            'client': app.test_client(),
            'owner_headers': owner_headers,
            'other_headers': other_headers,
            'api_key_headers': api_key_headers,
            'source': source,
            'owner': owner,
        }

        debug_log.reset_debug_manager_cache()
        test_db.close()


def _create_workflow(source, owner, *, name='运行编排', is_active=True, is_template=False):
    graph = {
        'nodes': [{'id': 'source-1', 'type': 'source', 'dataId': None if is_template else source.id}],
        'connections': [],
    }
    return Workflow.create(
        name=name,
        description='debug test',
        workflow_data=json.dumps(graph),
        is_active=is_active,
        is_template=is_template,
        video_source=None if is_template else source,
        created_by=owner.username,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )


def test_start_rejects_template_and_inactive_workflows(debug_api_client):
    client = debug_api_client['client']
    headers = debug_api_client['owner_headers']
    source = debug_api_client['source']
    owner = debug_api_client['owner']

    tpl = _create_workflow(source, owner, name='模板', is_active=False, is_template=True)
    inactive = _create_workflow(source, owner, name='未激活', is_active=False, is_template=False)

    r_tpl = client.post(f'/api/workflows/{tpl.id}/debug/start', headers=headers)
    assert r_tpl.status_code == 400
    assert r_tpl.get_json()['code'] == 'template_not_debuggable'

    r_inactive = client.post(f'/api/workflows/{inactive.id}/debug/start', headers=headers)
    assert r_inactive.status_code == 400
    assert r_inactive.get_json()['code'] == 'workflow_inactive'


def test_start_stop_logs_download_clear_and_no_config_version_bump(debug_api_client):
    client = debug_api_client['client']
    headers = debug_api_client['owner_headers']
    other_headers = debug_api_client['other_headers']
    source = debug_api_client['source']
    owner = debug_api_client['owner']

    wf = _create_workflow(source, owner, name='人员检测', is_active=True)
    initial_version = wf.config_version

    # 权限校验：非所属用户禁止访问
    assert client.post(f'/api/workflows/{wf.id}/debug/start', headers=other_headers).status_code == 403
    assert client.get(f'/api/workflows/{wf.id}/debug/logs', headers=other_headers).status_code == 403

    # 开启调试
    r_start = client.post(f'/api/workflows/{wf.id}/debug/start', headers=headers)
    assert r_start.status_code == 200
    start_body = r_start.get_json()
    assert start_body['debug_session']['status'] == 'recording'
    assert start_body['already_active'] is False
    assert start_body['warning'] is None

    # 确认不会递增 config_version（零重启）
    assert Workflow.get_by_id(wf.id).config_version == initial_version

    # 模拟 worker 写入日志
    debug_log.record_workflow_debug_event(wf.id, 'INFO', '算法命中 2 个目标', node_id='algo-1')
    debug_log.record_workflow_debug_event(wf.id, 'ERROR', '外部接口超时', node_id='http-1')
    debug_log.flush_workflow_debug(wf.id)

    # 列表与详情包含 debug_session
    list_resp = client.get('/api/workflows', headers=headers)
    assert list_resp.status_code == 200
    item = next(w for w in list_resp.get_json() if w['id'] == wf.id)
    assert item['debug_session']['status'] == 'recording'
    assert item['debug_session']['has_logs'] is True

    detail_resp = client.get(f'/api/workflows/{wf.id}', headers=headers)
    assert detail_resp.status_code == 200
    assert detail_resp.get_json()['debug_session']['status'] == 'recording'

    # 录制中禁止清空
    assert client.delete(f'/api/workflows/{wf.id}/debug/logs', headers=headers).status_code == 400

    # 停止调试
    r_stop = client.post(f'/api/workflows/{wf.id}/debug/stop', headers=headers)
    assert r_stop.status_code == 200
    assert r_stop.get_json()['debug_session']['status'] == 'stopped'
    assert r_stop.get_json()['debug_session']['stop_reason'] == 'manual'

    # 查询过滤日志
    r_logs = client.get(f'/api/workflows/{wf.id}/debug/logs?level=ERROR&q=超时', headers=headers)
    assert r_logs.status_code == 200
    logs_body = r_logs.get_json()
    assert logs_body['matched_entries'] == 1
    assert logs_body['entries'][0]['node_id'] == 'http-1'
    assert set(logs_body['available_nodes']) >= {'algo-1', 'http-1'}

    # 下载纯文本日志
    r_dl = client.get(f'/api/workflows/{wf.id}/debug/logs/download', headers=headers)
    assert r_dl.status_code == 200
    assert 'attachment; filename="workflow-' in r_dl.headers['Content-Disposition']
    text = r_dl.get_data(as_text=True)
    assert '算法命中 2 个目标' in text
    assert '外部接口超时' in text

    # 清空日志
    r_clear = client.delete(f'/api/workflows/{wf.id}/debug/logs', headers=headers)
    assert r_clear.status_code == 200
    assert r_clear.get_json()['debug_session']['status'] == 'idle'
    assert client.get(f'/api/workflows/{wf.id}/debug/logs/download', headers=headers).status_code == 404


def test_deactivate_auto_stops_and_delete_cleans_artifacts(debug_api_client):
    client = debug_api_client['client']
    headers = debug_api_client['owner_headers']
    api_key_headers = debug_api_client['api_key_headers']
    source = debug_api_client['source']
    owner = debug_api_client['owner']

    # 1. 单个 deactivate
    wf1 = _create_workflow(source, owner, name='W1', is_active=True)
    client.post(f'/api/workflows/{wf1.id}/debug/start', headers=headers)
    debug_log.record_workflow_debug_event(wf1.id, 'INFO', 'w1 log')
    debug_log.flush_workflow_debug(wf1.id)
    assert client.post(f'/api/workflows/{wf1.id}/deactivate', headers=headers).status_code == 200
    s1 = debug_log.get_workflow_debug_summary(wf1.id)
    assert s1['status'] == 'stopped'
    assert s1['stop_reason'] == 'deactivated'
    assert s1['has_logs'] is True

    # 2. batch-deactivate
    wf2 = _create_workflow(source, owner, name='W2', is_active=True)
    client.post(f'/api/workflows/{wf2.id}/debug/start', headers=headers)
    assert client.post(
        '/api/workflows/batch-deactivate',
        json={'workflow_ids': [wf2.id]},
        headers=headers,
    ).status_code == 200
    assert debug_log.get_workflow_debug_summary(wf2.id)['stop_reason'] == 'deactivated'

    # 3. PUT is_active=False
    wf3 = _create_workflow(source, owner, name='W3', is_active=True)
    client.post(f'/api/workflows/{wf3.id}/debug/start', headers=headers)
    assert client.put(
        f'/api/workflows/{wf3.id}',
        json={'is_active': False},
        headers=headers,
    ).status_code == 200
    assert debug_log.get_workflow_debug_summary(wf3.id)['stop_reason'] == 'deactivated'

    # 4. public API deactivate
    wf4 = _create_workflow(source, owner, name='W4', is_active=True)
    client.post(f'/api/workflows/{wf4.id}/debug/start', headers=headers)
    assert client.post(
        f'/openapi/v1/workflows/{wf4.id}/deactivate',
        headers=api_key_headers,
    ).status_code == 200
    assert debug_log.get_workflow_debug_summary(wf4.id)['stop_reason'] == 'deactivated'

    # 5. delete & batch-delete 清理目录
    assert os.path.isdir(debug_log.get_workflow_debug_dir(wf1.id))
    assert client.delete(f'/api/workflows/{wf1.id}', headers=headers).status_code == 200
    assert not os.path.exists(debug_log.get_workflow_debug_dir(wf1.id))

    assert os.path.isdir(debug_log.get_workflow_debug_dir(wf2.id))
    assert client.post(
        '/api/workflows/batch-delete',
        json={'workflow_ids': [wf2.id]},
        headers=headers,
    ).status_code == 200
    assert not os.path.exists(debug_log.get_workflow_debug_dir(wf2.id))
