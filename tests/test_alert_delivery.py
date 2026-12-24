import base64
from datetime import datetime, timedelta

from PIL import Image
from peewee import SqliteDatabase

from app.core import alert_delivery
from app.core.database_models import Alert, AlertDeliveryTask, VideoSource, Workflow
from app.core.object_storage import UploadedObject
from app.core.public_media_config import PublicMediaConfig


def _message(alert):
    return {
        "alert_id": alert.id,
        "external_alert_id": f"box-1-{alert.id}",
        "node_id": "box-1",
        "alert_type": alert.alert_type,
        "alert_image_url": "/local/image",
        "alert_image_ori_url": "/local/original",
        "alert_video_url": None,
    }


def _create_alert(tmp_path):
    image_dir = tmp_path / "frames" / "camera"
    image_dir.mkdir(parents=True)
    Image.new("RGB", (1600, 1000), color=(180, 40, 20)).save(image_dir / "alert.jpg")
    source = VideoSource.create(
        name="Camera",
        source_code="camera-1",
        source_url="rtsp://camera/live",
    )
    return Alert.create(
        video_source=source,
        alert_time=datetime.now(),
        alert_type="person",
        alert_image="camera/alert.jpg",
    )


def test_inline_delivery_embeds_bounded_jpeg(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        task = AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="inline",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(delivery_mode="inline", inline_max_bytes=80_000)
        published = []
        monkeypatch.setattr(alert_delivery, "FRAME_SAVE_PATH", str(tmp_path / "frames"))
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)

        worker = alert_delivery.AlertDeliveryWorker()
        assert worker.run_once() is True

        task = AlertDeliveryTask.get_by_id(task.id)
        assert task.status == "succeeded"
        assert published[0]["media_delivery_mode"] == "inline"
        assert published[0]["media"]["status"] == "ready"
        image = published[0]["media"]["image"]
        assert image["kind"] == "inline"
        assert image["encoding"] == "base64"
        assert "url" not in image
        assert len(image["data"].encode("ascii")) <= 80_000
        assert image["size_bytes"] == len(base64.b64decode(image["data"]))
        assert published[0]["alert_image_url"] is None


def test_object_storage_sends_created_then_media_ready(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="object_storage",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(
            delivery_mode="object_storage",
            object_storage_endpoint_url="https://s3.example.com",
            object_storage_bucket="alerts",
            object_storage_access_key_id="key",
            object_storage_secret_access_key="secret",
        )
        published = []
        monkeypatch.setattr(alert_delivery, "FRAME_SAVE_PATH", str(tmp_path / "frames"))
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "get_node_id", lambda: "box-1")
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)
        monkeypatch.setattr(
            alert_delivery,
            "upload_alert_image",
            lambda *args, **kwargs: UploadedObject(
                object_key=kwargs["object_key"],
                url="https://signed.example/alert.jpg",
                expires_at=datetime(2030, 1, 1),
            ),
        )

        worker = alert_delivery.AlertDeliveryWorker()
        assert worker.run_once() is True
        assert worker.run_once() is True

        assert [event["event_type"] for event in published] == [
            "alert.created",
            "alert.media.ready",
        ]
        assert published[0]["media"]["status"] == "pending"
        assert published[0]["media_delivery_mode"] == "object_storage"
        assert published[0]["media"]["image"] is None
        assert published[1]["media_delivery_mode"] == "object_storage"
        assert published[1]["media"]["image"]["kind"] == "url"
        assert "data" not in published[1]["media"]["image"]
        assert published[1]["media"]["image"]["url"] == "https://signed.example/alert.jpg"
        assert AlertDeliveryTask.select().where(AlertDeliveryTask.status == "succeeded").count() == 2


def test_url_delivery_uses_url_fields_without_base64(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="url",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(delivery_mode="url")
        published = []
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)

        assert alert_delivery.AlertDeliveryWorker().run_once() is True

        event = published[0]
        assert event["media_delivery_mode"] == "url"
        assert event["media"]["status"] == "ready"
        assert event["media"]["image"] == {"kind": "url", "url": "/local/image"}
        assert "data" not in event["media"]["image"]


def test_failed_publish_is_scheduled_for_retry(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        task = AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="url",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(delivery_mode="url", async_max_attempts=3)
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: False)

        assert alert_delivery.AlertDeliveryWorker().run_once() is True
        task = AlertDeliveryTask.get_by_id(task.id)
        assert task.status == "retrying"
        assert task.attempts == 1
        assert task.next_attempt_at > datetime.now()


def test_inline_unreadable_image_degrades_to_text_alert(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        (tmp_path / "frames" / "camera" / "alert.jpg").unlink()
        task = AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="inline",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(delivery_mode="inline")
        published = []
        monkeypatch.setattr(alert_delivery, "FRAME_SAVE_PATH", str(tmp_path / "frames"))
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)

        assert alert_delivery.AlertDeliveryWorker().run_once() is True

        assert AlertDeliveryTask.get_by_id(task.id).status == "succeeded"
        assert published[0]["media"] == {
            "status": "unavailable",
            "image": None,
            "error_code": "inline_unreadable",
        }


def test_stale_processing_task_is_recovered_during_runtime(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        task = AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="url",
            status="processing",
            attempts=0,
            next_attempt_at=datetime.now(),
            locked_at=datetime.now() - timedelta(seconds=alert_delivery._LEASE_SECONDS + 1),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(delivery_mode="url")
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: True)

        assert alert_delivery.AlertDeliveryWorker().run_once() is True
        assert AlertDeliveryTask.get_by_id(task.id).status == "succeeded"


def test_minio_delivery_sends_single_mq_and_isolates_video_upload_worker(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        video_dir = tmp_path / "videos" / "camera"
        video_dir.mkdir(parents=True)
        video_file = video_dir / "alert.mp4"
        video_file.write_bytes(b"fake-mp4-content")
        alert.alert_video = "camera/alert.mp4"
        alert.alert_time = datetime(2026, 12, 24, 15, 10, 0)
        alert.save(only=[Alert.alert_video, Alert.alert_time])

        AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="minio",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(
            delivery_mode="minio",
            minio_endpoint_url="http://10.0.0.5:9000",
            minio_bucket="alert-media",
            minio_access_key_id="edge-writer",
            minio_secret_access_key="secret",
            minio_key_prefix="alerts",
        )
        published = []
        uploaded_images = []
        uploaded_videos = []
        monkeypatch.setattr(alert_delivery, "FRAME_SAVE_PATH", str(tmp_path / "frames"))
        monkeypatch.setattr(alert_delivery, "VIDEO_SAVE_PATH", str(tmp_path / "videos"))
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(
            alert_delivery,
            "get_message_queue_config",
            lambda: type("Cfg", (), {"enabled": True})(),
        )
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "get_node_id", lambda: "box-1")
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)
        monkeypatch.setattr(
            alert_delivery,
            "upload_minio_image",
            lambda cfg, *, local_path, object_key: uploaded_images.append((local_path, object_key)) or object_key,
        )
        monkeypatch.setattr(
            alert_delivery,
            "upload_minio_video",
            lambda cfg, *, local_path, object_key: uploaded_videos.append((local_path, object_key)) or object_key,
        )

        fast_worker = alert_delivery.AlertDeliveryWorker()
        video_worker = alert_delivery.AlertVideoUploadWorker()

        # 1. Fast worker publishes single alert.created and enqueues alert.image.upload
        assert fast_worker.run_once() is True
        assert len(published) == 1
        event = published[0]
        assert event["event_type"] == "alert.created"
        assert event["media_delivery_mode"] == "minio"
        assert event["alert_image_url"] is None
        assert event["alert_video_url"] is None
        expected_image_key = f"alerts/box-1/2026/12/24/box-1-{alert.id}.jpg"
        expected_video_key = f"alerts/box-1/2026/12/24/box-1-{alert.id}.mp4"
        assert event["media"] == {
            "status": "uploading",
            "storage": "minio",
            "bucket": "alert-media",
            "image": {
                "kind": "object_key",
                "status": "uploading",
                "bucket": "alert-media",
                "object_key": expected_image_key,
                "content_type": "image/jpeg",
            },
            "video": {
                "kind": "object_key",
                "status": "uploading",
                "bucket": "alert-media",
                "object_key": expected_video_key,
                "content_type": "video/mp4",
            },
        }

        # 2. Recording finishes and enqueues alert.video.upload; fast worker must NOT claim video upload
        video_task = alert_delivery.enqueue_alert_video_upload(alert.id)
        assert video_task is not None
        assert video_task.event_type == "alert.video.upload"
        assert alert_delivery.has_unfinished_delivery_for_path("camera/alert.mp4") is True

        assert fast_worker.run_once() is True  # processes alert.image.upload
        assert fast_worker.run_once() is False  # ignores alert.video.upload
        assert len(published) == 1  # still only one MQ message
        assert uploaded_images == [(str(tmp_path / "frames" / "camera" / "alert.jpg"), expected_image_key)]
        assert uploaded_videos == []

        # 3. Video worker claims alert.video.upload and uploads with exact pre-assigned object_key
        assert video_worker.run_once() is True
        assert video_worker.run_once() is False
        assert len(published) == 1
        assert uploaded_videos == [(str(video_file), expected_video_key)]
        assert alert_delivery.has_unfinished_delivery_for_path("camera/alert.mp4") is False
        assert AlertDeliveryTask.select().where(AlertDeliveryTask.status == "succeeded").count() == 3


def test_minio_delivery_without_video_sets_video_null_and_skips_video_enqueue(tmp_path, monkeypatch):
    test_db = SqliteDatabase(":memory:")
    models = [VideoSource, Workflow, Alert, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.created",
            delivery_mode="minio",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        config = PublicMediaConfig(
            delivery_mode="minio",
            minio_endpoint_url="http://10.0.0.5:9000",
            minio_bucket="alert-media",
            minio_access_key_id="edge-writer",
            minio_secret_access_key="secret",
        )
        published = []
        monkeypatch.setattr(alert_delivery, "get_public_media_config", lambda: config)
        monkeypatch.setattr(
            alert_delivery,
            "get_message_queue_config",
            lambda: type("Cfg", (), {"enabled": True})(),
        )
        monkeypatch.setattr(alert_delivery, "format_alert_message", _message)
        monkeypatch.setattr(alert_delivery, "get_node_id", lambda: "box-1")
        monkeypatch.setattr(alert_delivery, "publish_alert_to_mq", lambda event: published.append(event) or True)

        assert alert_delivery.AlertDeliveryWorker().run_once() is True
        assert published[0]["media"]["video"] is None
        assert alert_delivery.enqueue_alert_video_upload(alert.id) is None


def test_minio_write_only_connection_test_ignores_delete_access_denied(monkeypatch):
    from app.core import object_storage

    class FakeAccessDenied(object_storage.ClientError):
        def __init__(self):
            self.response = {
                "Error": {"Code": "AccessDenied"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            }

    uploaded = []

    class FakeClient:
        def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None):
            uploaded.append((bucket, key, fileobj.read(), ExtraArgs))

        def delete_object(self, Bucket, Key):
            raise FakeAccessDenied()

    config = PublicMediaConfig(
        delivery_mode="minio",
        minio_endpoint_url="http://10.0.0.5:9000",
        minio_bucket="alert-media",
        minio_access_key_id="edge-writer",
        minio_secret_access_key="secret",
        minio_key_prefix="alerts",
    )
    monkeypatch.setattr(object_storage, "_minio_client", lambda cfg: FakeClient())

    result = object_storage.test_minio_storage(config)
    assert result["writable"] is True
    assert result["cleanup_deleted"] is False
    assert "只写凭证" in result["message"]
    assert len(uploaded) == 1
    assert uploaded[0][0] == "alert-media"
    assert uploaded[0][1].startswith("alerts/.connection-test/")


def test_cleaner_protects_pending_video_upload(tmp_path, monkeypatch):
    from app.core import alert_media_cleaner
    from app.core.database_models import AlertReview

    test_db = SqliteDatabase(str(tmp_path / "cleaner.db"))
    models = [VideoSource, Workflow, Alert, AlertReview, AlertDeliveryTask]
    with test_db.bind_ctx(models):
        test_db.create_tables(models)
        alert = _create_alert(tmp_path)
        video_dir = tmp_path / "videos" / "camera"
        video_dir.mkdir(parents=True)
        video_file = video_dir / "alert.mp4"
        video_file.write_bytes(b"fake-video")
        alert.alert_video = "camera/alert.mp4"
        alert.alert_time = datetime.now() - timedelta(days=30)
        alert.save(only=[Alert.alert_video, Alert.alert_time])
        AlertDeliveryTask.create(
            alert=alert,
            event_type="alert.video.upload",
            delivery_mode="minio",
            status="pending",
            attempts=0,
            next_attempt_at=datetime.now(),
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )

        monkeypatch.setattr(alert_media_cleaner, "FRAME_SAVE_PATH", str(tmp_path / "frames"))
        monkeypatch.setattr(alert_media_cleaner, "VIDEO_SAVE_PATH", str(tmp_path / "videos"))
        monkeypatch.setattr(alert_media_cleaner, "db", test_db)

        cleaner = alert_media_cleaner.AlertMediaCleaner()
        protected = cleaner._pending_delivery_paths()
        assert video_file.resolve() in protected

        changed = cleaner._purge_alert_media(alert, purge_images=True, purge_video=True)
        assert changed is False
        assert video_file.exists()
        assert Alert.get_by_id(alert.id).alert_video == "camera/alert.mp4"


def test_video_recorder_notify_recording_completed_enqueues_video_upload(monkeypatch):
    from app.core.video_recorder import VideoRecorder

    enqueued = []
    monkeypatch.setattr(alert_delivery, "enqueue_alert_video_upload", lambda alert_id: enqueued.append(alert_id))
    VideoRecorder._notify_recording_completed(99)
    assert enqueued == [99]


def test_upload_minio_video_uses_upload_file_with_mp4_content_type(tmp_path, monkeypatch):
    from app.core import object_storage

    calls = []

    class FakeClient:
        def upload_file(self, filename, bucket, key, **kwargs):
            calls.append((filename, bucket, key, kwargs))

    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"mp4-bytes")
    config = PublicMediaConfig(
        delivery_mode="minio",
        minio_endpoint_url="http://10.0.0.5:9000",
        minio_bucket="alert-media",
        minio_access_key_id="edge-writer",
        minio_secret_access_key="secret",
    )
    monkeypatch.setattr(object_storage, "_minio_client", lambda cfg: FakeClient())

    returned_key = object_storage.upload_minio_video(
        config,
        local_path=str(video_path),
        object_key="alerts/box-1/2026/12/24/box-1-1.mp4",
    )
    assert returned_key == "alerts/box-1/2026/12/24/box-1-1.mp4"
    assert len(calls) == 1
    filename, bucket, key, kwargs = calls[0]
    assert filename == str(video_path)
    assert bucket == "alert-media"
    assert key == "alerts/box-1/2026/12/24/box-1-1.mp4"
    assert kwargs["ExtraArgs"] == {"ContentType": "video/mp4"}
