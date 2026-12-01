import io
import json
import threading
from datetime import datetime

import cv2
import numpy as np
from flask import Flask
from peewee import SqliteDatabase

from app.core import algorithm_test_service, license_service
from app.core.database_models import Algorithm, SystemSetting, User, VideoSource, Workflow, WorkflowTestResult
from app.web.api import workflow_test, workflows
from app.web.api.auth import generate_token


def test_workflow_media_runs_in_worker_and_reports_failed_nodes(tmp_path, monkeypatch):
    database_path = tmp_path / 'test.db'
    frames_path = tmp_path / 'frames'
    videos_path = tmp_path / 'videos'
    scripts_path = tmp_path / 'scripts'
    scripts_path.mkdir()
    monkeypatch.setenv('DB_BACKEND', 'sqlite')
    monkeypatch.setenv('DB_PATH', str(database_path))
    monkeypatch.setenv('FRAME_SAVE_PATH', str(frames_path))
    monkeypatch.setenv('VIDEO_SAVE_PATH', str(videos_path))
    monkeypatch.setenv('USER_SCRIPTS_ROOT', str(scripts_path))
    monkeypatch.setattr(workflow_test, 'VIDEO_SAVE_PATH', str(videos_path))

    (scripts_path / 'detector.py').write_text(
        'SCRIPT_METADATA = {"name": "Detector", "version": "1"}\n'
        'def process(frame_width):\n'
        '    assert frame_width == 32\n'
        '    return {"detections": [{"box": [2, 2, 14, 14], "confidence": 0.9}]}\n',
        encoding='utf-8',
    )
    frame = np.zeros((24, 32, 3), dtype=np.uint8)
    ok, jpeg = cv2.imencode('.jpg', frame)
    assert ok
    video = tmp_path / 'upload.avi'
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 5, (32, 24))
    assert writer.isOpened()
    try:
        for _ in range(3):
            writer.write(frame)
    finally:
        writer.release()

    database = SqliteDatabase(database_path)
    monkeypatch.setattr(license_service, 'db', database)
    models = [User, SystemSetting, VideoSource, Algorithm, Workflow, WorkflowTestResult]
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        now = datetime.now()
        user = User.create(username='workflow-owner', password_hash='unused', role='admin', created_at=now)
        source = VideoSource.create(
            name='Test Source', source_code='test-source', source_url=str(video), created_by=user.username,
        )
        algorithm = Algorithm.create(name='Detector', script_path='detector.py', created_by=user.username)
        graph = {
            'nodes': [
                {'id': 'source', 'type': 'source', 'dataId': source.id},
                {'id': 'detect', 'type': 'algorithm', 'name': algorithm.name, 'algorithmId': algorithm.id, 'config': None},
                {'id': 'alarm', 'type': 'alert'},
            ],
            'connections': [{'from': 'source', 'to': 'detect'}, {'from': 'detect', 'to': 'alarm'}],
        }
        workflow = Workflow.create(
            name='Test workflow', workflow_data=json.dumps(graph), video_source=source,
            created_by=user.username, created_at=now, updated_at=now,
        )
        app = Flask(__name__)
        workflows.register_workflows_api(app)
        workflow_test.register_workflow_test_api(app)
        token = generate_token(user.id, user.username, user.role)
        headers = {'Authorization': f'Bearer {token}'}
        url = f'/api/workflows/{workflow.id}/test'

        runner = algorithm_test_service.AlgorithmTestJobRunner(queue_size=0, timeout_seconds=15)
        server = algorithm_test_service._AlgorithmTestHttpServer(('127.0.0.1', 0), runner)
        monkeypatch.setattr(algorithm_test_service, 'ALGORITHM_TEST_WORKER_URL', f'http://127.0.0.1:{server.server_port}')
        monkeypatch.setattr(algorithm_test_service, '_WORKFLOW_TEST_TIMEOUT_SECONDS', 15)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = app.test_client()
            capture = client.get(f'/api/workflows/capture_frame/{source.id}', headers=headers)
            assert capture.status_code == 200
            assert capture.get_json()['source'] == 'direct'
            captured_frame = {'image': capture.get_json()['image']}
            image = client.post(url, json=captured_frame, headers=headers)
            uploaded_image = client.post(url, data={'media': (io.BytesIO(jpeg.tobytes()), 'upload.jpg')}, headers=headers)
            upload = client.post(url, data={'media': (io.BytesIO(video.read_bytes()), video.name)}, headers=headers)
            for response, media_type in [(image, 'image'), (uploaded_image, 'image'), (upload, 'video')]:
                assert response.status_code == 200, response.get_json()
                result = response.get_json()
                assert result['success'] is True, result
                nodes = {node['node_id']: node for node in result['nodes']}
                assert nodes['detect']['data']['detection_count'] == 1
                assert nodes['alarm']['data']['alert_triggered'] is True
                record = WorkflowTestResult.get_by_id(result['test_record_id'])
                assert record.media_type == media_type
                assert (frames_path / record.alert_image).is_file()
                assert (frames_path / record.alert_image_ori).is_file()
            assert upload.get_json()['video_summary']['sampled_frames'] > 0
            assert not list(videos_path.rglob('.image_*'))

            Algorithm.update(script_path='missing.py').where(Algorithm.id == algorithm.id).execute()
            failed = client.post(url, json=captured_frame, headers=headers)
            assert failed.status_code == 200
            result = failed.get_json()
            assert result['success'] is False
            nodes = {node['node_id']: node for node in result['nodes']}
            assert nodes['detect']['success'] is False
            assert 'missing.py' in nodes['detect']['error']
            assert 'alarm' not in nodes
        finally:
            server.shutdown()
            server.server_close()
            runner.close()
            thread.join()
