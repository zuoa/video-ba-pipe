"""Publish persisted crossing events and snapshots through the configured MQTT broker."""

from datetime import datetime
from io import BytesIO
import logging

from peewee import chunked

from app.core.alert_delivery import DeliveryWorker, encode_inline_image
from app.core.database_models import PeopleCrossingDeliveryTask
from app.core.message_queue_config import get_message_queue_config
from app.core.mqtt_config import get_mqtt_config
from app.core.mqtt_publisher import (
    PEOPLE_FLOW_CROSSING,
    PEOPLE_FLOW_MEDIA_READY,
    publish_alert_to_mqtt,
)
from app.core.node_identity import get_node_id
from app.core.object_storage import (
    build_alert_object_key,
    build_minio_object_key,
    upload_jpeg,
    upload_minio_jpeg,
)
from app.core.people_counting import REPORT_TIMEZONE, find_crossing_snapshot, render_crossing_crop_jpeg
from app.core.public_media_config import build_public_media_url, get_public_media_config


logger = logging.getLogger(__name__)
PEOPLE_FLOW_IMAGE_UPLOAD = "people_flow.image.upload"


def _delivery_enabled() -> bool:
    if not get_mqtt_config().publish_people_flow:
        return False
    config = get_message_queue_config()
    return config.enabled and config.provider == "mqtt"


def _task_defaults(delivery_mode):
    now = datetime.now()
    return {
        "delivery_mode": delivery_mode,
        "next_attempt_at": now,
        "created_at": now,
        "updated_at": now,
    }


def enqueue_crossing_deliveries(event_ids) -> None:
    if not _delivery_enabled():
        return
    defaults = _task_defaults(get_public_media_config().delivery_mode)
    for batch in chunked(event_ids, 100):
        PeopleCrossingDeliveryTask.insert_many(
            {"crossing": event_id, "event_type": PEOPLE_FLOW_CROSSING, **defaults}
            for event_id in batch
        ).on_conflict(action="nothing").execute()


def _open_snapshot(path, bbox):
    if bbox:
        cropped = render_crossing_crop_jpeg(path, bbox)
        if cropped:
            return BytesIO(cropped)
    return path.open("rb")


def _crossing_minio_object_key(crossing, node_id, config) -> str:
    return build_minio_object_key(
        config,
        node_id=node_id,
        external_alert_id=f"people-flow-{crossing.event_id}",
        occurred_at=datetime.fromtimestamp(crossing.occurred_at, REPORT_TIMEZONE),
        extension=".jpg",
    )


def _crossing_media(crossing, node_id, mode, config, path, bbox):
    crossing_id = crossing.event_id
    if path is None:
        return {"status": "unavailable", "image": None, "error_code": "no_image"}
    if mode == "url":
        url = build_public_media_url("people_flow_snapshot", crossing_id, config=config)
        return {"status": "ready", "image": {"kind": "url", "url": url}}
    if mode == "object_storage":
        return {"status": "pending", "image": None}
    if mode == "minio":
        object_key = _crossing_minio_object_key(crossing, node_id, config)
        return {
            "status": "uploading",
            "storage": "minio",
            "bucket": config.minio_bucket,
            "image": {
                "kind": "object_key",
                "status": "uploading",
                "bucket": config.minio_bucket,
                "object_key": object_key,
                "content_type": "image/jpeg",
            },
        }

    try:
        with _open_snapshot(path, bbox) as snapshot:
            image = encode_inline_image(config, snapshot)
        if image:
            return {"status": "ready", "image": image}
        error_code = "inline_too_large"
    except (OSError, ValueError) as exc:
        logger.warning("内嵌客流抓拍不可读 event=%s: %s", crossing_id, exc)
        error_code = "inline_unreadable"
    return {"status": "unavailable", "image": None, "error_code": error_code}


def _uploaded_media(crossing, node_id, config, path, bbox):
    if path is None:
        raise FileNotFoundError("客流抓拍文件不存在")
    object_key = build_alert_object_key(
        config,
        node_id=node_id,
        external_alert_id=f"people-flow-{crossing.event_id}",
        occurred_at=datetime.fromtimestamp(crossing.occurred_at, REPORT_TIMEZONE),
    )
    with _open_snapshot(path, bbox) as snapshot:
        uploaded = upload_jpeg(config, snapshot, object_key=object_key)
    return {
        "status": "ready",
        "image": {
            "kind": "url",
            "url": uploaded.url,
            "object_key": uploaded.object_key,
            "expires_at": uploaded.expires_at.isoformat(),
        },
    }


class PeopleCrossingDeliveryWorker(DeliveryWorker):
    task_model = PeopleCrossingDeliveryTask
    worker_name = "people-crossing-delivery"

    def run_once(self) -> bool:
        return _delivery_enabled() and super().run_once()

    def _process(self, task: PeopleCrossingDeliveryTask) -> None:
        crossing = task.crossing
        crossing_id = crossing.event_id
        node_id = get_node_id()
        config = get_public_media_config()
        path, bbox = find_crossing_snapshot(crossing)
        if task.event_type == PEOPLE_FLOW_IMAGE_UPLOAD:
            if path is None:
                raise FileNotFoundError("客流抓拍文件不存在")
            object_key = _crossing_minio_object_key(crossing, node_id, config)
            with _open_snapshot(path, bbox) as snapshot:
                upload_minio_jpeg(config, snapshot, object_key=object_key)
            return
        if task.event_type == PEOPLE_FLOW_CROSSING:
            event_id = crossing_id
            media = _crossing_media(crossing, node_id, task.delivery_mode, config, path, bbox)
        elif task.event_type == PEOPLE_FLOW_MEDIA_READY:
            event_id = f"{crossing_id}:media-ready"
            media = _uploaded_media(crossing, node_id, config, path, bbox)
        else:
            raise ValueError(f"不支持的客流投递事件类型: {task.event_type}")

        event = {
            "event_id": event_id,
            "event_type": task.event_type,
            "crossing_event_id": crossing_id,
            "node_id": node_id,
            "workflow_id": crossing.workflow_id,
            "workflow_node_id": crossing.node_id,
            "source_id": crossing.source_id,
            "gate_id": crossing.gate_id,
            "gate_name": crossing.gate_name,
            "direction": crossing.direction,
            "occurred_at": crossing.occurred_at,
            "track_id": crossing.track_id,
            "media_delivery_mode": task.delivery_mode,
            "media": media,
        }
        if not _delivery_enabled() or not publish_alert_to_mqtt(event):
            raise RuntimeError("客流 MQTT 投递失败或已停用")

        if media["status"] == "pending":
            PeopleCrossingDeliveryTask.get_or_create(
                crossing=crossing,
                event_type=PEOPLE_FLOW_MEDIA_READY,
                defaults=_task_defaults(task.delivery_mode),
            )
        elif task.delivery_mode == "minio" and media["status"] == "uploading":
            PeopleCrossingDeliveryTask.get_or_create(
                crossing=crossing,
                event_type=PEOPLE_FLOW_IMAGE_UPLOAD,
                defaults=_task_defaults("minio"),
            )


people_crossing_delivery_worker = PeopleCrossingDeliveryWorker()
