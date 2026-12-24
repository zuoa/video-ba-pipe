import base64
from datetime import datetime
from io import BytesIO
from time import time
from urllib.parse import urlsplit

from flask import Flask
from peewee import SqliteDatabase
from PIL import Image
import pytest

from app.core import people_flow_delivery
from app.core.alert_delivery import get_delivery_stats, retry_failed_deliveries
from app.core.database_models import (
    Alert,
    AlertDeliveryTask,
    PeopleCrossingDeliveryTask,
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    SystemSetting,
    VideoSource,
    Workflow,
)
from app.core.message_queue_config import save_message_queue_config
from app.core.mqtt_config import MqttConfig, save_mqtt_config
from app.core.mqtt_publisher import build_alert_topic
from app.core.object_storage import UploadedObject
from app.core.people_counting import persist_crossings
from app.core.public_media_config import PublicMediaConfig
from app.web.api.people_flow import people_flow_bp


@pytest.fixture
def crossing(tmp_path, monkeypatch):
    monkeypatch.setattr('app.config.PEOPLE_CROSSING_CROP_PATH', str(tmp_path))
    monkeypatch.setattr(people_flow_delivery, 'get_node_id', lambda: 'box-1')
    database = SqliteDatabase(':memory:', pragmas={'foreign_keys': 1})
    models = [
        VideoSource, Workflow, SystemSetting, Alert, AlertDeliveryTask,
        PeopleCrossingEvent, PeopleCrossingHourly, PeopleCrossingDeliveryTask,
    ]
    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        source = VideoSource.create(name='Camera', source_code='cam', source_url='rtsp://camera/live')
        now = datetime.now()
        workflow = Workflow.create(name='Entrance', video_source=source, created_at=now, updated_at=now)
        Image.new('RGB', (640, 480), color='red').save(tmp_path / 'frame.jpg')
        save_message_queue_config({'enabled': True, 'provider': 'mqtt'})
        yield workflow, source, {
            'event_id': 'crossing-1',
            'direction': 'in',
            'gate_id': 'door',
            'gate_name': 'Front door',
            'occurred_at': time(),
            'track_id': 4,
            'tracking_session_id': 'test-session',
            'frame_path': 'frame.jpg',
            'crop_bbox': '[0.25,0.25,0.65,0.75]',
        }


def _save_crossing(crossing):
    workflow, source, event = crossing
    return persist_crossings(workflow.id, source.id, 'counter', [event], queue_mqtt_delivery=True)


def _enable_delivery(monkeypatch, mode):
    save_mqtt_config({'publish_people_flow': True})
    config = PublicMediaConfig(delivery_mode=mode, public_base_url='https://box.example')
    monkeypatch.setattr(people_flow_delivery, 'get_public_media_config', lambda: config)
    published = []
    monkeypatch.setattr(people_flow_delivery, 'publish_alert_to_mqtt', lambda event: published.append(event) or True)
    return published


def test_crossings_are_opt_in_and_do_not_backfill(crossing, monkeypatch):
    assert _save_crossing(crossing) == 1
    assert not PeopleCrossingDeliveryTask.select().exists()
    _enable_delivery(monkeypatch, 'inline')
    assert _save_crossing(crossing) == 0
    assert not PeopleCrossingDeliveryTask.select().exists()


def test_crossing_includes_cropped_jpeg_and_retries_without_creating_a_new_event(crossing, monkeypatch):
    published = _enable_delivery(monkeypatch, 'inline')
    assert _save_crossing(crossing) == 1
    assert _save_crossing(crossing) == 0
    assert PeopleCrossingDeliveryTask.select().count() == 1
    worker = people_flow_delivery.PeopleCrossingDeliveryWorker()
    publish = people_flow_delivery.publish_alert_to_mqtt

    def fail_after_publish(event):
        publish(event)
        return False

    with monkeypatch.context() as patch:
        patch.setattr(people_flow_delivery, 'publish_alert_to_mqtt', fail_after_publish)
        assert worker.run_once()
    task = PeopleCrossingDeliveryTask.get()
    assert (task.status, task.attempts) == ('retrying', 1)
    assert get_delivery_stats()['retrying'] == 1
    task.status = 'failed'
    task.save(only=[PeopleCrossingDeliveryTask.status])
    assert retry_failed_deliveries() == 1
    assert worker.run_once()
    assert not worker.run_once()
    assert PeopleCrossingDeliveryTask.get().status == 'succeeded'

    event = published[1]
    assert event['event_id'] == published[0]['event_id'] == 'crossing-1'
    assert event['crossing_event_id'] == 'crossing-1'
    assert event['event_type'] == 'people_flow.crossing'
    assert event['direction'] == 'in'
    assert event['workflow_node_id'] == 'counter'
    assert build_alert_topic(MqttConfig(), event) == 'video/alert/box-1/people-flow/crossing'
    assert event['media']['status'] == 'ready'
    image = event['media']['image']
    assert image['kind'] == 'inline'
    assert image['encoding'] == 'base64'
    assert image['content_type'] == 'image/jpeg'
    with Image.open(BytesIO(base64.b64decode(image['data'], validate=True))) as decoded:
        assert decoded.format == 'JPEG'
        assert decoded.width < 640 and decoded.height < 480


def test_crossing_url_serves_snapshot_with_media_signature(crossing, monkeypatch):
    published = _enable_delivery(monkeypatch, 'url')
    _save_crossing(crossing)
    assert people_flow_delivery.PeopleCrossingDeliveryWorker().run_once()
    url = urlsplit(published[0]['media']['image']['url'])
    assert url.netloc == 'box.example'

    app = Flask(__name__)
    app.register_blueprint(people_flow_bp)
    with app.test_client() as client:
        assert client.get(url.path).status_code == 403
        image = client.get(url.path, query_string=url.query)
        assert image.status_code == 200
        assert image.mimetype == 'image/jpeg'


def test_object_storage_followup_uses_same_topic_and_crossing_id(crossing, monkeypatch):
    published = _enable_delivery(monkeypatch, 'object_storage')

    def upload(config, image, *, object_key):
        with Image.open(image) as snapshot:
            assert snapshot.width < 640 and snapshot.height < 480
        return UploadedObject(object_key, 'https://objects.example/image.jpg', datetime.now())

    monkeypatch.setattr(people_flow_delivery, 'upload_jpeg', upload)
    _save_crossing(crossing)
    worker = people_flow_delivery.PeopleCrossingDeliveryWorker()
    assert worker.run_once()
    assert worker.run_once()
    assert not worker.run_once()

    created, ready = published
    assert created['media'] == {'status': 'pending', 'image': None}
    assert ready['event_type'] == 'people_flow.media.ready'
    assert ready['event_id'] != created['event_id']
    assert ready['crossing_event_id'] == created['crossing_event_id']
    assert ready['media']['image']['url'] == 'https://objects.example/image.jpg'
    assert build_alert_topic(MqttConfig(), created) == build_alert_topic(MqttConfig(), ready)


def test_missing_snapshot_still_delivers_crossing(crossing, monkeypatch):
    published = _enable_delivery(monkeypatch, 'inline')
    crossing[2].pop('frame_path')
    _save_crossing(crossing)
    assert people_flow_delivery.PeopleCrossingDeliveryWorker().run_once()
    assert published[0]['media'] == {'status': 'unavailable', 'image': None, 'error_code': 'no_image'}


def test_minio_crossing_sends_single_mqtt_and_uploads_async(crossing, monkeypatch):
    save_mqtt_config({'publish_people_flow': True})
    config = PublicMediaConfig(
        delivery_mode='minio',
        minio_endpoint_url='http://10.0.0.5:9000',
        minio_bucket='alert-media',
        minio_access_key_id='writer',
        minio_secret_access_key='secret',
        minio_key_prefix='alerts',
    )
    monkeypatch.setattr(people_flow_delivery, 'get_public_media_config', lambda: config)
    published = []
    uploaded = []
    monkeypatch.setattr(people_flow_delivery, 'publish_alert_to_mqtt', lambda event: published.append(event) or True)

    def fake_upload(cfg, image, *, object_key):
        with Image.open(image) as snapshot:
            assert snapshot.width < 640 and snapshot.height < 480
        uploaded.append((cfg.minio_bucket, object_key))
        return object_key

    monkeypatch.setattr(people_flow_delivery, 'upload_minio_jpeg', fake_upload)
    _save_crossing(crossing)
    worker = people_flow_delivery.PeopleCrossingDeliveryWorker()
    assert worker.run_once() is True
    assert worker.run_once() is True
    assert worker.run_once() is False

    assert len(published) == 1
    event = published[0]
    assert event['media_delivery_mode'] == 'minio'
    assert event['media']['storage'] == 'minio'
    assert event['media']['status'] == 'uploading'
    object_key = event['media']['image']['object_key']
    assert uploaded == [('alert-media', object_key)]
