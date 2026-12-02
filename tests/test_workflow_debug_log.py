import contextvars
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core import workflow_debug_log as debug_log


@pytest.fixture(autouse=True)
def isolated_debug_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(debug_log, 'WORKFLOW_DEBUG_DIR', str(tmp_path))
    monkeypatch.setattr(debug_log, 'WORKFLOW_DEBUG_STATE_POLL_INTERVAL_SECONDS', 0.05)
    debug_log.reset_debug_manager_cache()
    yield tmp_path
    debug_log.reset_debug_manager_cache()


def test_session_lifecycle_idempotency_and_clear():
    idle = debug_log.get_workflow_debug_summary(101)
    assert idle['status'] == 'idle'
    assert idle['has_logs'] is False

    started, already = debug_log.start_debug_session(101, started_by='tester')
    assert already is False
    assert started['status'] == 'recording'
    assert started['session_id']
    assert started['started_by'] == 'tester'

    # 幂等重复开启不覆盖原会话
    started_again, already_again = debug_log.start_debug_session(101, started_by='tester')
    assert already_again is True
    assert started_again['session_id'] == started['session_id']

    debug_log.record_workflow_debug_event(101, 'INFO', 'hello debug', node_id='algo-1')
    debug_log.flush_workflow_debug(101)

    # 录制中禁止清空
    with pytest.raises(debug_log.DebugSessionActiveError):
        debug_log.clear_debug_session(101)

    stopped = debug_log.stop_debug_session(101, reason='manual')
    assert stopped['status'] == 'stopped'
    assert stopped['stop_reason'] == 'manual'
    assert stopped['has_logs'] is True

    # 幂等重复停止保持原状态
    stopped_again = debug_log.stop_debug_session(101, reason='expired')
    assert stopped_again['status'] == 'stopped'
    assert stopped_again['stop_reason'] == 'manual'

    data = debug_log.read_workflow_debug_logs(101)
    assert any('hello debug' in e['message'] for e in data['entries'])

    cleared = debug_log.clear_debug_session(101)
    assert cleared['status'] == 'idle'
    assert cleared['has_logs'] is False


def test_auto_expiry_on_read_and_write(monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(debug_log.time, 'time', lambda: now[0])

    started, _ = debug_log.start_debug_session(202, max_duration_seconds=60)
    assert started['status'] == 'recording'
    debug_log.record_workflow_debug_event(202, 'INFO', 'before expiry', node_id='n1')
    debug_log.flush_workflow_debug(202)

    # 时间越过过期点
    now[0] += 61.0
    assert debug_log.is_workflow_debugging(202) is False

    summary = debug_log.get_workflow_debug_summary(202)
    assert summary['status'] == 'stopped'
    assert summary['stop_reason'] == 'expired'
    assert summary['has_logs'] is True


def test_max_bytes_truncation_stops_session():
    started, _ = debug_log.start_debug_session(303, max_bytes=1200)
    assert started['status'] == 'recording'

    for idx in range(50):
        debug_log.record_workflow_debug_event(
            303,
            'INFO',
            f'payload-{idx}-' + ('x' * 120),
            node_id='algo-cap',
        )

    summary = debug_log.get_workflow_debug_summary(303)
    assert summary['status'] == 'stopped'
    assert summary['stop_reason'] == 'max_size'
    assert summary['truncated'] is True

    data = debug_log.read_workflow_debug_logs(303, limit=100)
    assert any(e.get('event') == 'debug_truncated' for e in data['entries'])
    # 超限后的条目不再写入
    assert not any('payload-49-' in e.get('message', '') for e in data['entries'])


def test_multi_workflow_isolation_across_shared_thread_pool():
    debug_log.install_workflow_debug_log_handler(('workflow_executor', 'aj'))
    wf_logger = logging.getLogger('workflow_executor')
    aj_logger = logging.getLogger('aj')
    wf_logger.setLevel(logging.DEBUG)
    aj_logger.setLevel(logging.DEBUG)

    debug_log.start_debug_session(401)
    debug_log.start_debug_session(402)
    # 403 未进入调试模式

    def run_node_task(workflow_id, node_id, tag):
        with debug_log.workflow_debug_node_context(node_id):
            wf_logger.debug('wf-msg-%s-%s', workflow_id, tag)
            aj_logger.info('aj-msg-%s-%s', workflow_id, tag)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = []
        for i in range(6):
            with debug_log.workflow_debug_context(401, frame_ts=100.0 + i):
                ctx = contextvars.copy_context()
                futures.append(pool.submit(ctx.run, run_node_task, 401, f'node-a-{i % 2}', i))
            with debug_log.workflow_debug_context(402, frame_ts=200.0 + i):
                ctx = contextvars.copy_context()
                futures.append(pool.submit(ctx.run, run_node_task, 402, f'node-b-{i % 2}', i))
            # 403 不绑定调试上下文，不应产生调试文件
            ctx = contextvars.copy_context()
            futures.append(pool.submit(ctx.run, run_node_task, 403, 'node-c', i))
        for fut in futures:
            fut.result()

    debug_log.flush_workflow_debug(401)
    debug_log.flush_workflow_debug(402)

    logs_401 = debug_log.read_workflow_debug_logs(401, limit=500)
    logs_402 = debug_log.read_workflow_debug_logs(402, limit=500)
    logs_403 = debug_log.read_workflow_debug_logs(403, limit=500)

    msgs_401 = [e['message'] for e in logs_401['entries']]
    msgs_402 = [e['message'] for e in logs_402['entries']]

    assert any('wf-msg-401-0' in m for m in msgs_401)
    assert any('aj-msg-401-0' in m for m in msgs_401)
    assert not any('402' in m or '403' in m for m in msgs_401)
    assert set(logs_401['available_nodes']) == {'node-a-0', 'node-a-1'}

    assert any('wf-msg-402-0' in m for m in msgs_402)
    assert any('aj-msg-402-0' in m for m in msgs_402)
    assert not any('401' in m or '403' in m for m in msgs_402)
    assert set(logs_402['available_nodes']) == {'node-b-0', 'node-b-1'}

    assert logs_403['total_entries'] == 0
    assert not os.path.exists(debug_log.get_workflow_debug_dir(403))


def test_filtering_pagination_and_plain_text_export():
    debug_log.start_debug_session(505)
    debug_log.record_workflow_debug_event(505, 'DEBUG', 'step debug alpha', node_id='roi-1')
    debug_log.record_workflow_debug_event(505, 'INFO', 'person detected beta', node_id='algo-1')
    debug_log.record_workflow_debug_event(505, 'WARNING', 'window ratio low gamma', node_id='alert-1')
    debug_log.record_workflow_debug_event(505, 'ERROR', 'script timeout delta', node_id='algo-1')
    debug_log.flush_workflow_debug(505)
    debug_log.stop_debug_session(505, reason='manual')

    by_level = debug_log.read_workflow_debug_logs(505, level='ERROR')
    assert by_level['matched_entries'] == 1
    assert by_level['entries'][0]['node_id'] == 'algo-1'

    by_node = debug_log.read_workflow_debug_logs(505, node_id='algo-1')
    assert by_node['matched_entries'] == 2

    by_query = debug_log.read_workflow_debug_logs(505, query='GAMMA')
    assert by_query['matched_entries'] == 1
    assert by_query['entries'][0]['node_id'] == 'alert-1'

    tail_page = debug_log.read_workflow_debug_logs(505, limit=2, tail=True)
    assert len(tail_page['entries']) == 2
    assert 'delta' in tail_page['entries'][-1]['message']
    assert tail_page['has_more'] is True

    head_page = debug_log.read_workflow_debug_logs(505, limit=2, offset=1, tail=False)
    assert len(head_page['entries']) == 2

    exported = ''.join(debug_log.iter_workflow_debug_log_lines(505, workflow_name='测试编排'))
    assert '# Workflow Debug Log: 测试编排 (ID: 505)' in exported
    assert '[ERROR] [node=algo-1]' in exported
    assert 'script timeout delta' in exported


def test_io_error_never_breaks_caller(monkeypatch):
    debug_log.start_debug_session(606)
    monkeypatch.setattr(debug_log, '_log_path', lambda _wid: '/nonexistent_root_dir_xyz/session.jsonl')
    # 不应抛异常
    debug_log.record_workflow_debug_event(606, 'INFO', 'should swallow error', node_id='n1')


def test_batch_summaries_and_delete_artifacts():
    debug_log.start_debug_session(701)
    debug_log.record_workflow_debug_event(701, 'INFO', 'entry 701')
    debug_log.flush_workflow_debug(701)

    summaries = debug_log.get_workflow_debug_summaries([701, 702])
    assert summaries[701]['status'] == 'recording'
    assert summaries[701]['has_logs'] is True
    assert summaries[702]['status'] == 'idle'
    assert summaries[702]['has_logs'] is False

    debug_log.delete_debug_artifacts(701)
    assert not os.path.exists(debug_log.get_workflow_debug_dir(701))
    assert debug_log.get_workflow_debug_summary(701)['status'] == 'idle'
