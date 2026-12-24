"""Persistent asynchronous alert delivery for URL, inline and S3 media modes."""

from __future__ import annotations

import base64
import io
import logging
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from PIL import Image
from peewee import fn

from app.config import FRAME_SAVE_PATH, VIDEO_SAVE_PATH
from app.core.database_models import (
    Alert,
    AlertReview,
    AlertDeliveryTask,
    DeliveryTask,
    PeopleCrossingDeliveryTask,
    close_database_connection,
    db,
)
from app.core.message_queue_config import get_message_queue_config
from app.core.message_queue_publisher import publish_alert_to_mq
from app.core.node_identity import get_node_id
from app.core.object_storage import (
    build_alert_object_key,
    build_minio_object_key,
    upload_alert_image,
    upload_minio_image,
    upload_minio_video,
)
from app.core.public_media_config import PublicMediaConfig, get_public_media_config, build_public_media_url
from app.core.rabbitmq_publisher import format_alert_message


logger = logging.getLogger(__name__)
_LEASE_SECONDS = 300
_VIDEO_LEASE_SECONDS = 900
_FAST_ALERT_EVENT_TYPES = (
    "alert.created",
    "alert.media.ready",
    "alert.image.upload",
    "alert.review.completed",
)
_VIDEO_ALERT_EVENT_TYPES = ("alert.video.upload",)
_DELIVERY_TASK_MODELS = (AlertDeliveryTask, PeopleCrossingDeliveryTask)


def enqueue_alert_delivery(alert: Alert, *, delivery_mode: Optional[str] = None) -> Optional[AlertDeliveryTask]:
    if not get_message_queue_config().enabled:
        return None
    config = get_public_media_config()
    now = datetime.now()
    task, _ = AlertDeliveryTask.get_or_create(
        alert=alert,
        event_type="alert.created",
        defaults={
            "delivery_mode": delivery_mode or config.delivery_mode,
            "status": "pending",
            "attempts": 0,
            "next_attempt_at": now,
            "created_at": now,
            "updated_at": now,
        },
    )
    return task


def enqueue_alert_video_upload(alert_id: int) -> Optional[AlertDeliveryTask]:
    if not get_message_queue_config().enabled:
        return None
    alert = Alert.get_or_none(Alert.id == alert_id)
    if alert is None or not alert.alert_video:
        return None
    created_task = AlertDeliveryTask.get_or_none(
        (AlertDeliveryTask.alert == alert) & (AlertDeliveryTask.event_type == "alert.created")
    )
    delivery_mode = (
        created_task.delivery_mode
        if created_task is not None
        else get_public_media_config().delivery_mode
    )
    if delivery_mode != "minio":
        return None
    now = datetime.now()
    task, _ = AlertDeliveryTask.get_or_create(
        alert=alert,
        event_type="alert.video.upload",
        defaults={
            "delivery_mode": "minio",
            "status": "pending",
            "attempts": 0,
            "next_attempt_at": now,
            "created_at": now,
            "updated_at": now,
        },
    )
    return task


def enqueue_review_delivery(review: AlertReview) -> Optional[AlertDeliveryTask]:
    if not review.publish_to_mq or not get_message_queue_config().enabled:
        return None
    now = datetime.now()
    task, _ = AlertDeliveryTask.get_or_create(
        alert=review.alert, event_type='alert.review.completed',
        defaults={
            'delivery_mode': 'url', 'status': 'pending', 'attempts': 0,
            'next_attempt_at': now, 'created_at': now, 'updated_at': now,
        },
    )
    return task


def get_delivery_stats() -> Dict[str, int]:
    counts = {"pending": 0, "processing": 0, "retrying": 0, "failed": 0}
    for model in _DELIVERY_TASK_MODELS:
        query = (
            model.select(model.status, fn.COUNT(model.id).alias("count"))
            .where(model.status.in_(tuple(counts)))
            .group_by(model.status)
        )
        for row in query:
            counts[row.status] += int(row.count)
    return counts


def retry_failed_deliveries() -> int:
    now = datetime.now()
    return sum(
        model.update(
            status="pending",
            attempts=0,
            next_attempt_at=now,
            locked_at=None,
            last_error=None,
            updated_at=now,
            completed_at=None,
        )
        .where(model.status == "failed")
        .execute()
        for model in _DELIVERY_TASK_MODELS
    )


def has_unfinished_delivery_for_path(relative_path: Optional[str]) -> bool:
    if not relative_path:
        return False
    return (
        AlertDeliveryTask.select(AlertDeliveryTask.id)
        .join(Alert)
        .where(
            ((Alert.alert_image == relative_path) | (Alert.alert_video == relative_path))
            & AlertDeliveryTask.status.in_(("pending", "processing", "retrying"))
        )
        .exists()
    )


def _local_alert_image_path(alert: Alert) -> str:
    relative_path = str(alert.alert_image or "").replace("\\", "/").lstrip("/")
    if not relative_path:
        raise FileNotFoundError("告警没有可交付的标注图")
    base_path = os.path.abspath(FRAME_SAVE_PATH)
    full_path = os.path.abspath(os.path.join(base_path, relative_path))
    if not full_path.startswith(base_path + os.sep):
        raise ValueError("告警图片路径越界")
    if not os.path.isfile(full_path):
        raise FileNotFoundError(f"告警图片不存在: {relative_path}")
    return full_path


def _local_alert_video_path(alert: Alert) -> str:
    relative_path = str(alert.alert_video or "").replace("\\", "/").lstrip("/")
    if not relative_path:
        raise FileNotFoundError("告警没有可交付的视频")
    base_path = os.path.abspath(VIDEO_SAVE_PATH)
    full_path = os.path.abspath(os.path.join(base_path, relative_path))
    if not full_path.startswith(base_path + os.sep):
        raise ValueError("告警视频路径越界")
    if not os.path.isfile(full_path):
        raise FileNotFoundError(f"告警视频不存在: {relative_path}")
    return full_path


def _alert_occurred_at(alert: Alert) -> datetime:
    value = getattr(alert, "alert_time", None)
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace(" ", "T"))
        except ValueError:
            pass
    return datetime.now()


def _minio_media_object_key(
    alert: Alert,
    config: PublicMediaConfig,
    *,
    base_message: Optional[Dict[str, Any]] = None,
    extension: str,
) -> str:
    message = base_message if base_message is not None else format_alert_message(alert)
    return build_minio_object_key(
        config,
        node_id=get_node_id(),
        external_alert_id=message["external_alert_id"],
        occurred_at=_alert_occurred_at(alert),
        extension=extension,
    )


def encode_inline_image(config: PublicMediaConfig, image_source) -> Dict[str, Any]:
    with Image.open(image_source) as source:
        image = source.convert("RGB")
        image.thumbnail((config.inline_max_edge, config.inline_max_edge), Image.Resampling.LANCZOS)
        quality = config.inline_jpeg_quality
        while True:
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=quality, optimize=True)
            raw = output.getvalue()
            encoded = base64.b64encode(raw).decode("ascii")
            if len(encoded.encode("ascii")) <= config.inline_max_bytes:
                return {
                    "kind": "inline",
                    "content_type": "image/jpeg",
                    "encoding": "base64",
                    "size_bytes": len(raw),
                    "encoded_size_bytes": len(encoded),
                    "data": encoded,
                }
            if quality > 35:
                quality = max(35, quality - 10)
                continue
            width, height = image.size
            if max(width, height) <= 320:
                return {}
            image = image.resize(
                (max(1, int(width * 0.8)), max(1, int(height * 0.8))),
                Image.Resampling.LANCZOS,
            )


def _event_id(message: Dict[str, Any], event_type: str) -> str:
    return f"{message['external_alert_id']}:{event_type.replace('.', '-')}"


def _base_event(alert: Alert, *, event_type: str, delivery_mode: str) -> Dict[str, Any]:
    message = format_alert_message(alert)
    message.update({
        "event_id": _event_id(message, event_type),
        "event_type": event_type,
        "media_delivery_mode": delivery_mode,
    })
    return message


def _publish_or_raise(event: Dict[str, Any]) -> None:
    if not publish_alert_to_mq(event):
        raise RuntimeError("消息投递失败或已停用")


def _created_event(task: AlertDeliveryTask, alert: Alert, config: PublicMediaConfig) -> Dict[str, Any]:
    event = _base_event(alert, event_type="alert.created", delivery_mode=task.delivery_mode)
    if task.delivery_mode == "url":
        event["media"] = {
            "status": "ready" if event.get("alert_image_url") else "unavailable",
            "image": {"kind": "url", "url": event.get("alert_image_url")} if event.get("alert_image_url") else None,
        }
        return event

    # Local paths remain useful identifiers, but unreachable local URLs must not be advertised.
    event["alert_image_url"] = None
    event["alert_image_ori_url"] = None
    event["alert_video_url"] = None
    if task.delivery_mode == "inline":
        image = {}
        inline_error_code = "no_image"
        if alert.alert_image:
            try:
                image = encode_inline_image(config, _local_alert_image_path(alert))
                inline_error_code = "inline_too_large"
            except (OSError, ValueError) as exc:
                # Media failures must not suppress the alert itself. The local path may
                # exist in the record even when the write failed or the file is corrupt.
                inline_error_code = "inline_unreadable"
                logger.warning("内嵌告警图片不可读，降级为纯文字告警 alert=%s: %s", alert.id, exc)
        event["media"] = (
            {"status": "ready", "image": image}
            if image
            else {
                "status": "unavailable",
                "image": None,
                "error_code": inline_error_code,
            }
        )
    elif task.delivery_mode == "minio":
        image_meta = (
            {
                "kind": "object_key",
                "status": "uploading",
                "bucket": config.minio_bucket,
                "object_key": _minio_media_object_key(
                    alert, config, base_message=event, extension=".jpg"
                ),
                "content_type": "image/jpeg",
            }
            if alert.alert_image
            else None
        )
        video_meta = (
            {
                "kind": "object_key",
                "status": "uploading",
                "bucket": config.minio_bucket,
                "object_key": _minio_media_object_key(
                    alert, config, base_message=event, extension=".mp4"
                ),
                "content_type": "video/mp4",
            }
            if alert.alert_video
            else None
        )
        event["media"] = {
            "status": "uploading" if (image_meta or video_meta) else "unavailable",
            "storage": "minio",
            "bucket": config.minio_bucket,
            "image": image_meta,
            "video": video_meta,
        }
    else:
        event["media"] = (
            {"status": "pending", "image": None}
            if alert.alert_image
            else {"status": "unavailable", "image": None, "error_code": "no_image"}
        )
    return event


def _media_ready_event(task: AlertDeliveryTask, alert: Alert, config: PublicMediaConfig) -> Dict[str, Any]:
    local_path = _local_alert_image_path(alert)
    base_message = format_alert_message(alert)
    occurred_at = _alert_occurred_at(alert)
    object_key = build_alert_object_key(
        config,
        node_id=get_node_id(),
        external_alert_id=base_message["external_alert_id"],
        occurred_at=occurred_at,
    )
    uploaded = upload_alert_image(config, local_path=local_path, object_key=object_key)
    event = _base_event(alert, event_type="alert.media.ready", delivery_mode="object_storage")
    event["alert_image_url"] = uploaded.url
    event["alert_image_ori_url"] = None
    event["alert_video_url"] = None
    event["media"] = {
        "status": "ready",
        "image": {
            "kind": "url",
            "url": uploaded.url,
            "object_key": uploaded.object_key,
            "expires_at": uploaded.expires_at.isoformat(),
        },
    }
    return event


class DeliveryWorker:
    task_model: type[DeliveryTask]
    worker_name: str
    event_types: Optional[Tuple[str, ...]] = None
    lease_seconds: int = _LEASE_SECONDS

    def __init__(self, *, poll_interval_seconds: float = 1.0):
        self.poll_interval_seconds = poll_interval_seconds
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        try:
            self._recover_stale_tasks(force=True)
        finally:
            close_database_connection(db)
        self._thread = threading.Thread(target=self._run, name=self.worker_name, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _recover_stale_tasks(self, *, force: bool = False) -> None:
        model = self.task_model
        now = datetime.now()
        predicate = model.status == "processing"
        if self.event_types is not None:
            predicate &= model.event_type.in_(self.event_types)
        if not force:
            predicate &= (
                model.locked_at.is_null(True)
                | (model.locked_at < now - timedelta(seconds=self.lease_seconds))
            )
        (
            model.update(
                status="retrying", locked_at=None, next_attempt_at=now, updated_at=now
            )
            .where(predicate)
            .execute()
        )

    def _claim_next(self) -> Optional[DeliveryTask]:
        model = self.task_model
        now = datetime.now()
        with model._meta.database.atomic():
            predicate = (
                model.status.in_(("pending", "retrying"))
                & (model.next_attempt_at <= now)
            )
            if self.event_types is not None:
                predicate &= model.event_type.in_(self.event_types)
            task = (
                model.select()
                .where(predicate)
                .order_by(model.next_attempt_at, model.id)
                .first()
            )
            if task is None:
                return None
            updated = (
                model.update(status="processing", locked_at=now, updated_at=now)
                .where(
                    (model.id == task.id)
                    & model.status.in_(("pending", "retrying"))
                )
                .execute()
            )
            if not updated:
                return None
        return model.get_by_id(task.id)

    def _complete(self, task: DeliveryTask) -> None:
        now = datetime.now()
        task.status = "succeeded"
        task.locked_at = None
        task.last_error = None
        task.updated_at = now
        task.completed_at = now
        task.save()

    def _fail(self, task: DeliveryTask, exc: Exception, config: PublicMediaConfig) -> None:
        now = datetime.now()
        attempts = task.attempts + 1
        task.attempts = attempts
        task.locked_at = None
        task.last_error = str(exc)[:2000]
        task.updated_at = now
        if attempts >= config.async_max_attempts:
            task.status = "failed"
            task.completed_at = now
            logger.error("%s 异步投递最终失败 task=%s: %s", self.worker_name, task.id, exc)
        else:
            delay = min(
                config.async_max_backoff_seconds,
                config.async_initial_backoff_seconds * (2 ** (attempts - 1)),
            )
            task.status = "retrying"
            task.next_attempt_at = now + timedelta(seconds=delay)
            logger.warning("%s 异步投递待重试 task=%s attempt=%s: %s", self.worker_name, task.id, attempts, exc)
        task.save()

    def run_once(self) -> bool:
        self._recover_stale_tasks()
        task = self._claim_next()
        if task is None:
            return False
        try:
            self._process(task)
            self._complete(task)
        except Exception as exc:
            self._fail(task, exc, get_public_media_config())
        return True

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                if self.run_once():
                    continue
            except Exception as exc:  # pragma: no cover - defensive worker boundary
                logger.exception("%s 异步投递 worker 异常: %s", self.worker_name, exc)
            finally:
                close_database_connection(db)
            self._stop_event.wait(self.poll_interval_seconds)


class AlertDeliveryWorker(DeliveryWorker):
    task_model = AlertDeliveryTask
    worker_name = "alert-delivery"
    event_types = _FAST_ALERT_EVENT_TYPES

    def _process(self, task: AlertDeliveryTask) -> None:
        alert = Alert.get_by_id(task.alert_id)
        config = get_public_media_config()
        if task.event_type == "alert.created":
            event = _created_event(task, alert, config)
            _publish_or_raise(event)
            if task.delivery_mode == "object_storage" and alert.alert_image:
                now = datetime.now()
                AlertDeliveryTask.get_or_create(
                    alert=alert,
                    event_type="alert.media.ready",
                    defaults={
                        "delivery_mode": "object_storage",
                        "status": "pending",
                        "attempts": 0,
                        "next_attempt_at": now,
                        "created_at": now,
                        "updated_at": now,
                    },
                )
            elif task.delivery_mode == "minio" and alert.alert_image:
                now = datetime.now()
                AlertDeliveryTask.get_or_create(
                    alert=alert,
                    event_type="alert.image.upload",
                    defaults={
                        "delivery_mode": "minio",
                        "status": "pending",
                        "attempts": 0,
                        "next_attempt_at": now,
                        "created_at": now,
                        "updated_at": now,
                    },
                )
        elif task.event_type == "alert.media.ready":
            _publish_or_raise(_media_ready_event(task, alert, config))
        elif task.event_type == "alert.image.upload":
            local_path = _local_alert_image_path(alert)
            object_key = _minio_media_object_key(alert, config, extension=".jpg")
            upload_minio_image(config, local_path=local_path, object_key=object_key)
        elif task.event_type == "alert.video.upload":
            local_path = _local_alert_video_path(alert)
            object_key = _minio_media_object_key(alert, config, extension=".mp4")
            upload_minio_video(config, local_path=local_path, object_key=object_key)
        elif task.event_type == 'alert.review.completed':
            review = AlertReview.get(AlertReview.alert == alert)
            event = _base_event(alert, event_type=task.event_type, delivery_mode='url')
            event['review'] = {
                'status': review.status,
                'due_at': review.due_at.isoformat(),
                'started_at': review.started_at.isoformat() if review.started_at else None,
                'completed_at': review.completed_at.isoformat() if review.completed_at else None,
                'sample_count': review.sample_count,
                'detection_summary': review.detection_summary,
                'image_url': build_public_media_url('image', review.image, config=config),
                'image_ori_url': build_public_media_url('image', review.image_ori, config=config),
                'error': review.error,
            }
            _publish_or_raise(event)
        else:
            raise ValueError(f"不支持的投递事件类型: {task.event_type}")


class AlertVideoUploadWorker(AlertDeliveryWorker):
    worker_name = "alert-video-upload"
    event_types = _VIDEO_ALERT_EVENT_TYPES
    lease_seconds = _VIDEO_LEASE_SECONDS


alert_delivery_worker = AlertDeliveryWorker()
alert_video_upload_worker = AlertVideoUploadWorker()
