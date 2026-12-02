"""Verify the scoreboard's device credentials and scoped media access."""

from datetime import datetime, timedelta
from hashlib import sha256

import cv2
from flask import Flask
import numpy as np
from peewee import SqliteDatabase
import pytest

from app.core.database_models import (
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    SystemSetting,
    User,
    VideoSource,
    Workflow,
)
from app.core.people_counting import persist_crossings
from app.web.api import people_flow
from app.web.api.auth import generate_token


DISPLAY = '/api/people-flow/display'
DISPLAY_SETTINGS = f'{DISPLAY}/settings'
REGIONS = '/api/people-flow/regions'
TOKEN = 'a' * 64


@pytest.mark.parametrize('with_rollups', [False, True])
def test_display_reuses_today_counts_and_exposes_only_latest_scoped_crops(tmp_path, monkeypatch, with_rollups):
    class ReportClock(datetime):
        value = datetime(2026, 12, 2, 14, 0, 10, tzinfo=people_flow.REPORT_TIMEZONE)

        @classmethod
        def now(cls, tz=None):
            return cls.value.astimezone(tz) if tz is not None else cls.value.replace(tzinfo=None)

    monkeypatch.setattr(people_flow, 'datetime', ReportClock)
    monkeypatch.setattr(people_flow, 'SECRET_KEY', 'display-test-signing-secret')
    monkeypatch.setattr('app.config.PEOPLE_CROSSING_CROP_PATH', str(tmp_path))
    monkeypatch.setenv('PEOPLE_FLOW_DISPLAY_TOKEN_SHA256', sha256(TOKEN.encode()).hexdigest())
    frame = np.full((60, 80, 3), 120, dtype=np.uint8)
    assert cv2.imwrite(str(tmp_path / 'frame.jpg'), frame)
    assert cv2.imwrite(str(tmp_path / 'crop.jpg'), frame[0:30, 0:20])
    start = ReportClock.value.replace(hour=0, minute=0, second=0).timestamp()
    end = ReportClock.value.timestamp()
    models = [User, VideoSource, Workflow, SystemSetting, PeopleCrossingEvent]
    if with_rollups:
        models.append(PeopleCrossingHourly)
    database = SqliteDatabase(':memory:')

    def event(number, timestamp, direction='in', **media):
        return {
            'event_id': f'{number:032x}',
            'occurred_at': timestamp,
            'gate_id': 'door',
            'gate_name': '一号门',
            'direction': direction,
            'tracking_session_id': 'session',
            'track_id': number,
            **media,
        }

    def snapshot(number):
        return f'{DISPLAY}/snapshots/{number:032x}'

    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        now = datetime.now()
        owner = User.create(username='admin', role='admin', password_hash='unused', created_at=now)
        member = User.create(username='member', role='user', password_hash='unused', created_at=now)
        workflow = Workflow.create(name='大屏区域', created_at=now, updated_at=now)
        other = Workflow.create(name='其他区域', created_at=now, updated_at=now)
        persist_crossings(workflow.id, 1, 'counter', [
            event(1, start - 1, crop_path='crop.jpg'),
            *[event(number, start + number, crop_path='crop.jpg') for number in range(2, 8)],
            event(8, end - 4, 'out', frame_path='frame.jpg', crop_bbox=[0, 0, .4, .5]),
            event(9, end - 3, 'out', crop_path='missing.jpg'),
            event(10, end - 2, 'out', frame_path='frame.jpg'),
        ])
        persist_crossings(other.id, 2, 'counter', [event(11, end - 1, crop_path='crop.jpg')])
        flask_app = Flask(__name__)
        flask_app.register_blueprint(people_flow.people_flow_bp)
        client = flask_app.test_client()
        admin = {'Authorization': f'Bearer {generate_token(owner.id, owner.username, owner.role)}'}
        viewer = {'Authorization': f'Bearer {generate_token(member.id, member.username, member.role)}'}
        device = {'Authorization': f'Bearer {TOKEN}'}
        region = client.put(REGIONS, headers=admin, json={
            'version': client.get(REGIONS, headers=admin).json['version'],
            'regions': [{'name': '值班室', 'workflow_ids': [workflow.id]}],
        }).json['regions'][0]

        assert client.get(DISPLAY_SETTINGS, headers=admin).json == {'enabled': False}
        assert client.put(DISPLAY_SETTINGS, headers=viewer, json={'enabled': True}).status_code == 403
        assert client.put(DISPLAY_SETTINGS, headers=device, json={'enabled': True}).status_code == 401
        assert client.put(DISPLAY_SETTINGS, headers=admin, json={'enabled': 'true'}).status_code == 400
        assert client.get(f'{DISPLAY}/status', headers=admin).status_code == 401
        assert client.get(f'{DISPLAY}/status', headers=device).json == {'enabled': False}
        assert client.get(f'{DISPLAY}/summary', headers=device).status_code == 403
        assert client.put(DISPLAY_SETTINGS, headers=admin, json={'enabled': True}).json == {'enabled': True}
        assert client.get(DISPLAY_SETTINGS, headers=admin).json == {'enabled': True}
        assert client.get(f'{DISPLAY}/status', headers=device).json == {'enabled': True}
        assert client.get(f'{DISPLAY}/summary', headers=device).status_code == 409
        monkeypatch.setenv('PEOPLE_FLOW_DISPLAY_REGION_ID', region['id'])
        assert client.get(f'{DISPLAY}/summary').status_code == 401
        assert client.get(f'{DISPLAY}/summary', headers=admin).status_code == 401

        result = client.get(f'{DISPLAY}/summary?workflow_id={other.id}&date=2026-12-01', headers=device)
        assert result.status_code == 200
        assert result.headers['Cache-Control'] == 'private, no-store'
        assert result.json['date'] == '2026-12-02'
        assert (result.json['in_count'], result.json['out_count']) == (6, 3)
        assert result.json['updated_at'] == end
        snapshots = result.json['snapshots']
        assert [(item['id'], item['direction'], item['occurred_at']) for item in snapshots] == [
            (f'{number:032x}', direction, timestamp)
            for number, direction, timestamp in [
                (9, 'out', end - 3), (8, 'out', end - 4),
                *((number, 'in', start + number) for number in range(7, 3, -1)),
            ]
        ]
        urls = {int(item['id'], 16): item['image_url'] for item in snapshots}
        assert all(url.startswith(f'{snapshot(number)}?ticket=') for number, url in urls.items())

        for number in (7, 8):
            image = client.get(urls[number], headers=device)
            assert image.status_code == 200 and image.mimetype == 'image/jpeg'
            assert image.headers['Cache-Control'] == 'private, no-store'
            decoded = cv2.imdecode(np.frombuffer(image.data, dtype=np.uint8), cv2.IMREAD_COLOR)
            assert decoded.shape[0] < frame.shape[0] and decoded.shape[1] < frame.shape[1]
        for number in (1, 3, 7, 10, 11):
            assert client.get(snapshot(number), headers=device).status_code == 404
        assert client.get(urls[9], headers=device).status_code == 404
        assert client.get(urls[7]).status_code == 401
        for number in (1, 3, 11):
            reused_ticket = urls[7].replace(snapshot(7), snapshot(number))
            assert client.get(reused_ticket, headers=device).status_code == 404
        assert client.get('/api/people-flow/settings', headers=device).status_code == 401
        assert client.get(f'/api/people-flow/events/{8:032x}/frame', headers=device).status_code == 401

        assert client.put(DISPLAY_SETTINGS, headers=admin, json={'enabled': False}).json == {'enabled': False}
        assert client.get(f'{DISPLAY}/status', headers=device).json == {'enabled': False}
        assert client.get(f'{DISPLAY}/summary', headers=device).status_code == 403
        assert client.get(urls[7], headers=device).status_code == 403
        assert client.get(
            f'/api/people-flow/summary?date=2026-12-02&workflow_id={workflow.id}', headers=admin,
        ).status_code == 200
        assert client.put(DISPLAY_SETTINGS, headers=admin, json={'enabled': True}).json == {'enabled': True}

        persist_crossings(workflow.id, 1, 'counter', [event(12, end - .5, crop_path='crop.jpg')])
        newer = client.get(f'{DISPLAY}/summary', headers=device).json
        assert f'{4:032x}' not in {item['id'] for item in newer['snapshots']}
        assert client.get(urls[4], headers=device).status_code == 200

        # Region membership is checked again even when the signature is valid.
        PeopleCrossingEvent.update(workflow=other).where(PeopleCrossingEvent.event_id == f'{4:032x}').execute()
        assert client.get(urls[4], headers=device).status_code == 404
        ReportClock.value += timedelta(seconds=31)
        assert client.get(urls[7], headers=device).status_code == 404

        ReportClock.value = (ReportClock.value + timedelta(days=1)).replace(hour=0, minute=0, second=1)
        tomorrow = client.get(f'{DISPLAY}/summary', headers=device).json
        assert (tomorrow['date'], tomorrow['in_count'], tomorrow['out_count'], tomorrow['snapshots']) == (
            '2026-12-03', 0, 0, [],
        )
        assert client.get(urls[7], headers=device).status_code == 404

        monkeypatch.setenv('PEOPLE_FLOW_DISPLAY_TOKEN_SHA256', 'b' * 64)
        assert client.get(f'{DISPLAY}/summary', headers=device).status_code == 401
