"""S3-compatible object storage adapter for outbound alert media."""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, BinaryIO, Dict, Optional

try:
    import boto3
    from boto3.s3.transfer import TransferConfig
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import ClientError
except ImportError:  # pragma: no cover - optional in lightweight tests
    boto3 = None
    TransferConfig = None
    BotoConfig = None
    ClientError = Exception

from app.core.public_media_config import PublicMediaConfig

_VIDEO_MULTIPART_THRESHOLD = 8 * 1024 * 1024
_VIDEO_MULTIPART_CHUNKSIZE = 8 * 1024 * 1024


@dataclass(frozen=True)
class UploadedObject:
    object_key: str
    url: str
    expires_at: datetime


def _client(config: PublicMediaConfig):
    if boto3 is None:
        raise RuntimeError("boto3 未安装，无法使用对象存储")
    addressing_style = "path" if config.object_storage_force_path_style else "auto"
    return boto3.client(
        "s3",
        endpoint_url=config.object_storage_endpoint_url,
        region_name=config.object_storage_region or None,
        aws_access_key_id=config.object_storage_access_key_id,
        aws_secret_access_key=config.object_storage_secret_access_key,
        verify=config.object_storage_verify_ssl,
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": addressing_style}),
    )


def _minio_client(config: PublicMediaConfig):
    if boto3 is None:
        raise RuntimeError("boto3 未安装，无法使用 MinIO 对象存储")
    addressing_style = "path" if config.minio_force_path_style else "auto"
    timeout_seconds = max(10, int(config.minio_upload_timeout_seconds or 120))
    return boto3.client(
        "s3",
        endpoint_url=config.minio_endpoint_url,
        region_name=config.minio_region or "us-east-1",
        aws_access_key_id=config.minio_access_key_id,
        aws_secret_access_key=config.minio_secret_access_key,
        verify=config.minio_verify_ssl,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": addressing_style},
            connect_timeout=min(15, timeout_seconds),
            read_timeout=timeout_seconds,
        ),
    )


def build_alert_media_object_key(
    key_prefix: str,
    *,
    node_id: str,
    external_alert_id: str,
    occurred_at: datetime,
    extension: str = ".jpg",
) -> str:
    prefix = str(key_prefix or "").strip("/")
    clean_node_id = "".join(c if c.isalnum() or c in "-_" else "-" for c in node_id)
    clean_alert_id = "".join(c if c.isalnum() or c in "-_" else "-" for c in external_alert_id)
    clean_ext = extension if extension.startswith(".") else f".{extension}"
    dated = occurred_at.strftime("%Y/%m/%d")
    tail = f"{clean_node_id}/{dated}/{clean_alert_id}{clean_ext}"
    return f"{prefix}/{tail}" if prefix else tail


def build_alert_object_key(
    config: PublicMediaConfig,
    *,
    node_id: str,
    external_alert_id: str,
    occurred_at: datetime,
) -> str:
    return build_alert_media_object_key(
        config.object_storage_key_prefix,
        node_id=node_id,
        external_alert_id=external_alert_id,
        occurred_at=occurred_at,
        extension=".jpg",
    )


def build_minio_object_key(
    config: PublicMediaConfig,
    *,
    node_id: str,
    external_alert_id: str,
    occurred_at: datetime,
    extension: str = ".jpg",
) -> str:
    return build_alert_media_object_key(
        config.minio_key_prefix,
        node_id=node_id,
        external_alert_id=external_alert_id,
        occurred_at=occurred_at,
        extension=extension,
    )


def upload_alert_image(
    config: PublicMediaConfig,
    *,
    local_path: str,
    object_key: str,
) -> UploadedObject:
    with open(local_path, "rb") as image_file:
        return upload_jpeg(config, image_file, object_key=object_key)


def upload_jpeg(config: PublicMediaConfig, image_file: BinaryIO, *, object_key: str) -> UploadedObject:
    client = _client(config)
    client.upload_fileobj(
        image_file,
        config.object_storage_bucket,
        object_key,
        ExtraArgs={"ContentType": "image/jpeg"},
    )
    ttl_seconds = config.object_storage_presigned_url_ttl_hours * 3600
    url = client.generate_presigned_url(
        "get_object",
        Params={"Bucket": config.object_storage_bucket, "Key": object_key},
        ExpiresIn=ttl_seconds,
    )
    return UploadedObject(
        object_key=object_key,
        url=url,
        expires_at=datetime.now() + timedelta(seconds=ttl_seconds),
    )


def upload_minio_jpeg(config: PublicMediaConfig, image_file: BinaryIO, *, object_key: str) -> str:
    client = _minio_client(config)
    client.upload_fileobj(
        image_file,
        config.minio_bucket,
        object_key,
        ExtraArgs={"ContentType": "image/jpeg"},
    )
    return object_key


def upload_minio_image(
    config: PublicMediaConfig,
    *,
    local_path: str,
    object_key: str,
) -> str:
    with open(local_path, "rb") as image_file:
        return upload_minio_jpeg(config, image_file, object_key=object_key)


def upload_minio_video(
    config: PublicMediaConfig,
    *,
    local_path: str,
    object_key: str,
) -> str:
    client = _minio_client(config)
    upload_kwargs: Dict[str, Any] = {
        "ExtraArgs": {"ContentType": "video/mp4"},
    }
    if TransferConfig is not None:
        upload_kwargs["Config"] = TransferConfig(
            multipart_threshold=_VIDEO_MULTIPART_THRESHOLD,
            multipart_chunksize=_VIDEO_MULTIPART_CHUNKSIZE,
            max_concurrency=2,
        )
    client.upload_file(
        local_path,
        config.minio_bucket,
        object_key,
        **upload_kwargs,
    )
    return object_key


def _is_access_denied_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    error = response.get("Error") or {}
    code = str(error.get("Code") or "").strip().lower()
    http_status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return http_status == 403 or code in {"accessdenied", "403", "forbidden"}


def test_minio_storage(config: PublicMediaConfig) -> Dict[str, Any]:
    client = _minio_client(config)
    prefix = config.minio_key_prefix.strip("/")
    object_key = "/".join(
        part for part in (prefix, ".connection-test", f"{uuid.uuid4().hex}.txt") if part
    )
    payload = b"video-ba-pipe minio connection test"
    client.upload_fileobj(
        io.BytesIO(payload),
        config.minio_bucket,
        object_key,
        ExtraArgs={"ContentType": "text/plain"},
    )
    cleanup_deleted = False
    try:
        client.delete_object(Bucket=config.minio_bucket, Key=object_key)
        cleanup_deleted = True
    except ClientError as exc:
        if not _is_access_denied_error(exc):
            raise
    except Exception:
        cleanup_deleted = False
    return {
        "object_key": object_key,
        "bucket": config.minio_bucket,
        "writable": True,
        "cleanup_deleted": cleanup_deleted,
        "message": (
            "MinIO 写入与清理测试均通过"
            if cleanup_deleted
            else "MinIO 写入测试通过（当前为只写凭证，跳过测试文件删除）"
        ),
    }


def test_object_storage(config: PublicMediaConfig) -> UploadedObject:
    client = _client(config)
    prefix = config.object_storage_key_prefix.strip("/")
    object_key = "/".join(
        part for part in (prefix, ".connection-test", f"{uuid.uuid4().hex}.txt") if part
    )
    payload = b"video-ba-pipe object storage connection test"
    try:
        client.upload_fileobj(
            io.BytesIO(payload),
            config.object_storage_bucket,
            object_key,
            ExtraArgs={"ContentType": "text/plain"},
        )
        client.head_object(Bucket=config.object_storage_bucket, Key=object_key)
        ttl_seconds = min(config.object_storage_presigned_url_ttl_hours * 3600, 3600)
        url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": config.object_storage_bucket, "Key": object_key},
            ExpiresIn=ttl_seconds,
        )
        return UploadedObject(
            object_key=object_key,
            url=url,
            expires_at=datetime.now() + timedelta(seconds=ttl_seconds),
        )
    finally:
        try:
            client.delete_object(Bucket=config.object_storage_bucket, Key=object_key)
        except Exception:
            pass
