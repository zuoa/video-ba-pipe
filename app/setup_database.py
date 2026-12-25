from contextlib import contextmanager
import logging
import os
import time

import peewee as pw
from playhouse.migrate import SchemaMigrator, migrate

from app.core.database_models import (
    db, Algorithm, VideoSource, Alert, AlertReview, AlertDeliveryTask, AlertExportTask,
    ScriptVersion, Hook, AlgorithmHook, ScriptExecutionLog, MLModel,
    Workflow, WorkflowNode, WorkflowConnection, WorkflowTestResult, User, AuthCaptcha,
    AuthRateLimitEvent, AuditLog, ApiKey, SourceHealthLog,
    SystemSetting, ExternalApi, FaceModelBundle, FaceModelArtifact, FaceGallery,
    FacePerson, FaceGalleryMembership, FaceTemplate, FaceEvent, FaceImportJob,
    ReIdModelBundle, ReIdModelArtifact, ReIdModelImportJob,
    PeopleCrossingEvent, PeopleCrossingDeliveryTask, PeopleCrossingHourly,
    PeopleFlowVisitor, PeopleFlowVisitorEmbedding, PeopleFlowVisitorWorkflowDaily,
)


logger = logging.getLogger(__name__)

# Stable, application-specific PostgreSQL advisory-lock key ("VBPIPEDB").
# A session lock is used so every DDL/DML statement in the schema bootstrap is
# protected even if a helper opens a nested transaction.
_SCHEMA_LOCK_ID = 0x5642504950454442
_SCHEMA_LOCK_POLL_SECONDS = 0.25

_DATABASE_MODELS = (
    Algorithm,
    VideoSource,
    ExternalApi,
    Alert,
    AlertReview,
    AlertDeliveryTask,
    AlertExportTask,
    ScriptVersion,
    Hook,
    AlgorithmHook,
    ScriptExecutionLog,
    MLModel,
    FaceModelBundle,
    FaceModelArtifact,
    ReIdModelBundle,
    ReIdModelArtifact,
    ReIdModelImportJob,
    FaceGallery,
    FacePerson,
    FaceGalleryMembership,
    FaceTemplate,
    FaceImportJob,
    Workflow,
    PeopleCrossingEvent,
    PeopleCrossingDeliveryTask,
    PeopleCrossingHourly,
    PeopleFlowVisitor,
    PeopleFlowVisitorEmbedding,
    PeopleFlowVisitorWorkflowDaily,
    WorkflowNode,
    WorkflowConnection,
    WorkflowTestResult,
    User,
    AuthCaptcha,
    AuthRateLimitEvent,
    AuditLog,
    ApiKey,
    SourceHealthLog,
    SystemSetting,
    FaceEvent,
)


def _schema_lock_timeout_seconds() -> float:
    raw_value = os.getenv('DB_SCHEMA_LOCK_TIMEOUT_SECONDS', '120')
    try:
        return max(1.0, float(raw_value))
    except ValueError as exc:
        raise ValueError(
            'DB_SCHEMA_LOCK_TIMEOUT_SECONDS must be a number greater than zero'
        ) from exc


def _execute_boolean_query(sql: str, params: tuple) -> bool:
    cursor = db.execute_sql(sql, params)
    try:
        row = cursor.fetchone()
        return bool(row and row[0])
    finally:
        cursor.close()


@contextmanager
def _database_schema_lock():
    """Serialize PostgreSQL schema initialization across all processes."""
    if not isinstance(db, pw.PostgresqlDatabase):
        yield
        return

    timeout_seconds = _schema_lock_timeout_seconds()
    deadline = time.monotonic() + timeout_seconds
    acquired = False

    while not acquired:
        acquired = _execute_boolean_query(
            'SELECT pg_try_advisory_lock(%s)',
            (_SCHEMA_LOCK_ID,),
        )
        if acquired:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(
                'Timed out waiting for the PostgreSQL database schema lock '
                f'after {timeout_seconds:g} seconds'
            )
        time.sleep(_SCHEMA_LOCK_POLL_SECONDS)

    try:
        yield
    finally:
        try:
            unlocked = _execute_boolean_query(
                'SELECT pg_advisory_unlock(%s)',
                (_SCHEMA_LOCK_ID,),
            )
            if not unlocked:
                logger.error('PostgreSQL database schema lock was not held during release')
        except Exception:
            # Closing the connection below also releases a session advisory lock.
            logger.exception('Failed to explicitly release the database schema lock')


def ensure_default_admin_user():
    from datetime import datetime
    from app.core.password_security import hash_password

    User.get_or_create(
        username='admin',
        defaults={
            'password_hash': hash_password('admin123'),
            'role': 'admin',
            'created_at': datetime.now(),
            'must_change_password': True,
        }
    )


def setup_database():
    """Apply the complete schema bootstrap atomically and idempotently."""
    db.connect(reuse_if_open=True)
    try:
        with _database_schema_lock():
            # PostgreSQL supports transactional DDL. SQLite also keeps these
            # schema changes transactional, so a failure cannot leave half of
            # the expected tables behind.
            with db.atomic():
                _apply_schema_changes()
    finally:
        if not db.is_closed():
            db.close()

    logger.info('Database schema initialization completed successfully')
    print('数据库已使用 Peewee 模型初始化。')


def verify_database_schema():
    """Fail fast when a runtime process sees an incomplete database schema."""
    db.connect(reuse_if_open=True)
    try:
        missing_tables = [
            model._meta.table_name
            for model in _DATABASE_MODELS
            if not db.table_exists(model._meta.table_name)
        ]
        if missing_tables:
            raise RuntimeError(
                'Database schema is incomplete; missing tables: '
                f'{", ".join(sorted(missing_tables))}. '
                'Run `python3 -m app.setup_database` before starting services.'
            )

        missing_columns = []
        for model in _DATABASE_MODELS:
            table_name = model._meta.table_name
            actual_columns = {column.name for column in db.get_columns(table_name)}
            expected_columns = {
                field.column_name for field in model._meta.sorted_fields
            }
            for column_name in sorted(expected_columns - actual_columns):
                missing_columns.append(f'{table_name}.{column_name}')

        if missing_columns:
            raise RuntimeError(
                'Database schema is incomplete; missing columns: '
                f'{", ".join(missing_columns)}. '
                'Run `python3 -m app.setup_database` before starting services.'
            )
    finally:
        if not db.is_closed():
            db.close()


def _apply_schema_changes():
    # 旧库必须先补所有新增的索引列，再让 Peewee 创建模型索引。
    # PostgreSQL 会直接拒绝引用不存在列的 CREATE INDEX；SQLite 还可能把
    # 不存在的双引号列当成表达式，留下不可用的索引。
    if db.table_exists(Workflow._meta.table_name):
        _ensure_workflow_columns()
    if db.table_exists(AlertReview._meta.table_name):
        _ensure_alert_review_columns()
    if db.table_exists(Alert._meta.table_name):
        _ensure_text_column(Alert._meta.table_name, 'created_by', 'admin')
    _ensure_portability_columns(create_indexes=False)
    _ensure_people_crossing_event_columns()
    # 创建所有数据库表，按依赖顺序
    db.create_tables(_DATABASE_MODELS, safe=True)
    _ensure_user_columns()
    _ensure_ownership_columns()
    _ensure_video_source_columns()
    _ensure_model_columns()
    _ensure_reid_model_columns()
    _ensure_workflow_columns()
    _ensure_portability_columns()
    _normalize_existing_records()
    _ensure_workflow_indexes()
    _ensure_alert_indexes()
    _ensure_people_counting_schema()

    ensure_default_admin_user()


    # 使用 get_or_create 来安全地插入数据，如果已存在则不会重复创建
    # 这样脚本就可以重复运行而不会出错
    # phone_detection_2stage, _ = Algorithm.get_or_create(
    #     name="phone_detection_2stage",
    #     defaults={
    #         'plugin_module': 'target_detection',
    #         'model_json': json.dumps({"models": [
    #             {
    #                 "name": "yolov8-head",
    #                 "path": "/Users/yujian/Downloads/head.pt",
    #                 "class": 0,
    #                 "confidence": 0.6,
    #                 "label_name": "Head",
    #                 "label_color": "#FF0000",
    #                 "expand_width": 0.1,  # 扩展宽度比例
    #                 "expand_height": 0.1  # 扩展高度比例
    #             }, {
    #                 "name": "yolov8-phone",
    #                 "path": "/Users/yujian/Downloads/phone.pt",
    #                 "class": 0,
    #                 "confidence": 0.5,
    #                 "label_name": "Phone",
    #                 "label_color": "#0000FF",
    #                 "expand_width": 0.1,  # 扩展宽度比例
    #                 "expand_height": 0.1  # 扩展高度比例
    #             }
    #         ]}),
    #         'label_name': 'Phone',
    #         'label_color': '#FFFF00',
    #         'interval_seconds': 5
    #     }
    # )
    #
    # person_detection, _ = Algorithm.get_or_create(
    #     name="person_detection",
    #     defaults={
    #         'plugin_module': 'target_detection',
    #         'model_json': json.dumps({"models": [
    #             {
    #                 "name": "yolov8n",
    #                 "path": "/Users/yujian/Downloads/yolov8n.pt",
    #                 "class": 0,
    #                 "confidence": 0.5,
    #                 "label_name": "Person",
    #                 "label_color": "#00FF00",
    #                 "expand_width": 0.1,  # 扩展宽度比例
    #                 "expand_height": 0.1  # 扩展高度比例
    #             }
    #         ]}),
    #         'label_name': 'Person',
    #         'label_color': '#FFFF00',
    #         'interval_seconds': 5
    #     }
    # )
    # face_recognition, _ = Algorithm.get_or_create(
    #     name="face_recognition",
    #     defaults={
    #         'model_json': json.dumps({"models": [
    #             {
    #                 "name": "face_recognition_model_1",
    #                 "path": "/Users/yujian/Downloads/face_recognition_model_1.pt",
    #                 "threshold": 0.6
    #             }
    #         ]}),
    #         'interval_seconds': 5
    #     }
    # )

    # task, _ = Task.get_or_create(
    #     source_code="1201",
    #     defaults={
    #         'name': "大厅人流检测",
    #         'enabled': True,
    #         'buffer_name': "buffer_lobby_1201",
    #         "source_name": "电梯口",
    #         'source_url': "rtsp://admin:codvision120@192.168.201.120:554/Streaming/Channels/1",
    #     }
    # )
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=person_detection,
    #     defaults={
    #         "priority" :1
    #     }
    # )
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=phone_detection_2stage,
    #     defaults={
    #         "priority": 2
    #     }
    # )
    #
    # task, _ = Task.get_or_create(
    #     source_code="1211",
    #     defaults={
    #         'name': "大厅人流检测2",
    #         'buffer_name': "buffer_lobby_1211",
    #         "source_name": "研发门口",
    #         'enabled': True,
    #         'source_url': "rtsp://admin:codvision121@192.168.201.121:554/Streaming/Channels/1",
    #     }
    # )
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=person_detection,
    #     defaults={
    #         "priority" :1
    #     }
    # )
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=phone_detection_2stage,
    #     defaults={
    #         "priority": 1
    #     }
    # )
    #
    # task, _ = Task.get_or_create(
    #     source_code="1231",
    #     defaults={
    #         'name': "展厅门口人员检测",
    #         'buffer_name': "buffer_lobby_1231",
    #         "source_name": "展厅门口",
    #         'enabled': True,
    #         'source_url': "rtsp://admin:codvision123@192.168.201.123:554/Streaming/Channels/1",
    #     }
    # )
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=person_detection,
    #     defaults={
    #         "priority" :1
    #     }
    # )
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=phone_detection_2stage,
    #     defaults={
    #         "priority": 1
    #     }
    # )
    #
    # task, _ = Task.get_or_create(
    #     source_code="1251",
    #     defaults={
    #         'name': "大厅人流检测5",
    #         'source_code': "1251",
    #         'buffer_name': "buffer_lobby_1251",
    #         "source_name": "大厅摄像头5",
    #         'enabled': True,
    #         'source_url': "rtsp://admin:codvision125@192.168.201.125:554/Streaming/Channels/1",
    #         'algorithm': person_detection
    #     }
    # )
    #
    #
    # TaskAlgorithm.get_or_create(
    #     task=task,
    #     algorithm=person_detection,
    #     defaults={
    #         "priority" :1
    #     }
    # )

def _normalize_existing_records():
    Algorithm.update(created_by='admin').where(
        (Algorithm.created_by.is_null(True)) | (Algorithm.created_by == '')
    ).execute()
    VideoSource.update(created_by='admin').where(
        (VideoSource.created_by.is_null(True)) | (VideoSource.created_by == '')
    ).execute()
    Workflow.update(created_by='admin').where(
        (Workflow.created_by.is_null(True)) | (Workflow.created_by == '')
    ).execute()
    # video_source_id 是 workflow_data 的规范化索引字段，运行配置仍以 JSON 图为准。
    from app.core.workflow_runtime import extract_source_id_from_workflow_data
    existing_source_ids = {
        source.id for source in VideoSource.select(VideoSource.id)
    }
    for workflow in Workflow.select():
        source_id = None if workflow.is_template else extract_source_id_from_workflow_data(workflow.data_dict)
        # 视频源删除后，JSON 中可能仍保留旧 ID；不可把悬空引用重新写入外键列。
        if source_id not in existing_source_ids:
            source_id = None
        updates = {}
        if workflow.video_source_id != source_id:
            updates['video_source'] = source_id
        if workflow.is_template and workflow.is_active:
            updates['is_active'] = False
        if workflow.is_template and workflow.source_template_id is not None:
            updates['source_template'] = None
        if updates:
            Workflow.update(**updates).where(Workflow.id == workflow.id).execute()
    ExternalApi.update(created_by='admin').where(
        (ExternalApi.created_by.is_null(True)) | (ExternalApi.created_by == '')
    ).execute()
    MLModel.update(uploaded_by='admin').where(
        (MLModel.uploaded_by.is_null(True)) | (MLModel.uploaded_by == '')
    ).execute()
    WorkflowTestResult.update(created_by='admin').where(
        (WorkflowTestResult.created_by.is_null(True)) | (WorkflowTestResult.created_by == '')
    ).execute()

    alert_table = Alert._meta.table_name
    source_table = VideoSource._meta.table_name
    db.execute_sql(
        f"""
        UPDATE {alert_table}
        SET created_by = COALESCE(
            (
                SELECT {source_table}.created_by
                FROM {source_table}
                WHERE {source_table}.id = {alert_table}.video_source_id
            ),
            'admin'
        )
        WHERE created_by IS NULL OR created_by = '';
        """
    )

    workflow_test_table = WorkflowTestResult._meta.table_name
    workflow_table = Workflow._meta.table_name
    db.execute_sql(
        f"""
        UPDATE {workflow_test_table}
        SET created_by = COALESCE(
            (
                SELECT {workflow_table}.created_by
                FROM {workflow_table}
                WHERE {workflow_table}.id = {workflow_test_table}.workflow_id
            ),
            (
                SELECT {source_table}.created_by
                FROM {source_table}
                WHERE {source_table}.id = {workflow_test_table}.video_source_id
            ),
            'admin'
        )
        WHERE created_by IS NULL OR created_by = '';
        """
    )

def _column_exists(table_name: str, column_name: str) -> bool:
    return any(column.name == column_name for column in db.get_columns(table_name))


def _ensure_text_column(table_name: str, column_name: str, default_value: str):
    if _column_exists(table_name, column_name):
        return

    escaped_default = default_value.replace("'", "''")
    db.execute_sql(
        f"ALTER TABLE {table_name} "
        f"ADD COLUMN {column_name} VARCHAR(255) DEFAULT '{escaped_default}'"
    )


def _ensure_workflow_columns():
    table_name = Workflow._meta.table_name
    if not _column_exists(table_name, 'is_template'):
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN is_template BOOLEAN NOT NULL DEFAULT FALSE"
        )
    for column_name in ('source_template_id', 'video_source_id'):
        if not _column_exists(table_name, column_name):
            db.execute_sql(
                f"ALTER TABLE {table_name} ADD COLUMN {column_name} INTEGER NULL"
            )


def _ensure_reid_model_columns():
    bundle_table = ReIdModelBundle._meta.table_name
    if db.table_exists(bundle_table):
        if not _column_exists(bundle_table, 'description'):
            db.execute_sql(f'ALTER TABLE {bundle_table} ADD COLUMN description TEXT NULL')
    artifact_table = ReIdModelArtifact._meta.table_name
    if db.table_exists(artifact_table):
        if not _column_exists(artifact_table, 'validation_status'):
            db.execute_sql(
                f"ALTER TABLE {artifact_table} "
                "ADD COLUMN validation_status VARCHAR(32) NOT NULL DEFAULT 'unvalidated'"
            )
        if not _column_exists(artifact_table, 'validated_at'):
            migrator = SchemaMigrator.from_database(db)
            migrate(migrator.add_column(artifact_table, 'validated_at', pw.DateTimeField(null=True)))
        if not _column_exists(artifact_table, 'validation_runtime'):
            db.execute_sql(
                f'ALTER TABLE {artifact_table} ADD COLUMN validation_runtime VARCHAR(32) NULL'
            )
        if not _column_exists(artifact_table, 'validation_error'):
            db.execute_sql(f'ALTER TABLE {artifact_table} ADD COLUMN validation_error TEXT NULL')
        if not _column_exists(artifact_table, 'last_inference_ms'):
            db.execute_sql(f'ALTER TABLE {artifact_table} ADD COLUMN last_inference_ms REAL NULL')


def _ensure_alert_review_columns():
    table_name = AlertReview._meta.table_name
    if not _column_exists(table_name, 'publish_to_mq'):
        db.execute_sql(
            f'ALTER TABLE {table_name} ADD COLUMN publish_to_mq BOOLEAN NOT NULL DEFAULT TRUE'
        )
    if not _column_exists(table_name, 'confirmation_started_at'):
        migrator = SchemaMigrator.from_database(db)
        migrate(migrator.add_column(table_name, 'confirmation_started_at', pw.DateTimeField(null=True)))
    if not _column_exists(table_name, 'detection_summary'):
        db.execute_sql(
            f'ALTER TABLE {table_name} ADD COLUMN detection_summary TEXT NULL'
        )


def _ensure_workflow_indexes():
    table_name = Workflow._meta.table_name
    indexes = db.get_indexes(table_name)
    if not any(tuple(index.columns) == ('is_template',) for index in indexes):
        db.execute_sql(
            f"CREATE INDEX IF NOT EXISTS {table_name}_is_template "
            f"ON {table_name} (is_template)"
        )
    if not any(
        index.unique
        and tuple(index.columns) == ('source_template_id', 'video_source_id')
        for index in indexes
    ):
        db.execute_sql(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_template_source_unique "
            f"ON {table_name} (source_template_id, video_source_id)"
        )


def _ensure_people_crossing_event_columns():
    event_table = PeopleCrossingEvent._meta.table_name
    if not db.table_exists(event_table):
        return
    _ensure_nullable_text_column(event_table, 'crop_path', 255)
    _ensure_nullable_text_column(event_table, 'frame_path', 255)
    _ensure_nullable_text_column(event_table, 'crop_bbox', 128)
    if not _column_exists(event_table, 'frame_overlay'):
        db.execute_sql(f'ALTER TABLE {event_table} ADD COLUMN frame_overlay TEXT NULL')
    _ensure_nullable_text_column(event_table, 'visitor_id', 32)
    _ensure_nullable_text_column(event_table, 'dedup_status', 24)
    _ensure_nullable_float_column(event_table, 'dedup_similarity')
    _ensure_nullable_text_column(event_table, 'dedup_model_contract', 128)
    _ensure_nullable_blob_column(event_table, 'pending_embedding')
    _ensure_nullable_text_column(event_table, 'pending_embedding_contract', 128)


def _ensure_alert_indexes():
    alert_table = Alert._meta.table_name
    if not db.table_exists(alert_table):
        return
    if not _has_columns_index(alert_table, ('alert_time',)):
        db.execute_sql(
            f"CREATE INDEX IF NOT EXISTS {alert_table}_alert_time "
            f"ON {alert_table} (alert_time)"
        )
    if _column_exists(alert_table, 'created_by') and not _has_columns_index(
        alert_table, ('created_by', 'alert_time')
    ):
        db.execute_sql(
            f"CREATE INDEX IF NOT EXISTS {alert_table}_created_by_alert_time "
            f"ON {alert_table} (created_by, alert_time)"
        )


def _ensure_people_counting_schema():
    event_table = PeopleCrossingEvent._meta.table_name
    if db.table_exists(event_table):
        indexes = db.get_indexes(event_table)
        if not any(tuple(index.columns) == ('occurred_at',) for index in indexes):
            db.execute_sql(
                f"CREATE INDEX IF NOT EXISTS {event_table}_occurred_at "
                f"ON {event_table} (occurred_at)"
            )
        if not any(tuple(index.columns) == ('workflow_id', 'occurred_at') for index in indexes):
            db.execute_sql(
                f"CREATE INDEX IF NOT EXISTS {event_table}_workflow_id_occurred_at "
                f"ON {event_table} (workflow_id, occurred_at)"
            )
        if not any(tuple(index.columns) == ('dedup_status', 'occurred_at') for index in indexes):
            db.execute_sql(
                f"CREATE INDEX IF NOT EXISTS {event_table}_dedup_status_occurred_at "
                f"ON {event_table} (dedup_status, occurred_at)"
            )
        if not any(tuple(index.columns) == ('visitor_id', 'occurred_at') for index in indexes):
            db.execute_sql(
                f"CREATE INDEX IF NOT EXISTS {event_table}_visitor_id_occurred_at "
                f"ON {event_table} (visitor_id, occurred_at)"
            )
    hourly_table = PeopleCrossingHourly._meta.table_name
    if db.table_exists(hourly_table):
        indexes = db.get_indexes(hourly_table)
        if not any(tuple(index.columns) == ('workflow_id', 'bucket_start') for index in indexes):
            db.execute_sql(
                f"CREATE INDEX IF NOT EXISTS {hourly_table}_workflow_id_bucket_start "
                f"ON {hourly_table} (workflow_id, bucket_start)"
            )
        if (db.table_exists(event_table) and PeopleCrossingHourly.select().limit(1).count() == 0
                and PeopleCrossingEvent.select().limit(1).count() > 0):
            from app.core.people_counting import backfill_hourly_crossings
            backfill_hourly_crossings()


def _ensure_user_columns():
    table_name = User._meta.table_name
    if not db.table_exists(table_name):
        return

    added_must_change = not _column_exists(table_name, 'must_change_password')
    if added_must_change:
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE"
        )
        from app.core.password_security import LEGACY_DEFAULT_ADMIN_HASH

        placeholder = '?' if isinstance(db, pw.SqliteDatabase) else '%s'
        db.execute_sql(
            f"UPDATE {table_name} "
            f"SET must_change_password = TRUE "
            f"WHERE last_login IS NULL "
            f"OR (username = 'admin' AND password_hash = {placeholder})",
            (LEGACY_DEFAULT_ADMIN_HASH,),
        )

    if not _column_exists(table_name, 'password_changed_at'):
        migrator = SchemaMigrator.from_database(db)
        migrate(migrator.add_column(table_name, 'password_changed_at', pw.DateTimeField(null=True)))

    if not _column_exists(table_name, 'token_version'):
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"
        )

    if not _column_exists(table_name, 'failed_login_attempts'):
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN failed_login_attempts INTEGER NOT NULL DEFAULT 0"
        )

    if not _column_exists(table_name, 'locked_until'):
        migrator = SchemaMigrator.from_database(db)
        migrate(migrator.add_column(table_name, 'locked_until', pw.DateTimeField(null=True)))


def _ensure_ownership_columns():
    # 历史库缺少这些列时，先补齐再做归一化，避免 worker 在 setup_database() 直接退出。
    for table_name, column_name, default_value in (
        (Algorithm._meta.table_name, 'created_by', 'admin'),
        (VideoSource._meta.table_name, 'created_by', 'admin'),
        (ExternalApi._meta.table_name, 'created_by', 'admin'),
        (Workflow._meta.table_name, 'created_by', 'admin'),
        (Alert._meta.table_name, 'created_by', 'admin'),
        (WorkflowTestResult._meta.table_name, 'created_by', 'admin'),
        (ScriptVersion._meta.table_name, 'created_by', 'system'),
        (MLModel._meta.table_name, 'uploaded_by', 'admin'),
    ):
        _ensure_text_column(table_name, column_name, default_value)


def _ensure_video_source_columns():
    table_name = VideoSource._meta.table_name
    _ensure_text_column(
        table_name,
        'source_codec',
        'unknown',
    )
    if not _column_exists(table_name, 'decode_keyframes_only'):
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN decode_keyframes_only BOOLEAN NULL"
        )
    added_source_type = not _column_exists(table_name, 'source_type')
    if added_source_type:
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN source_type VARCHAR(32) DEFAULT 'rtsp'"
        )
    if not _column_exists(table_name, 'source_config_json'):
        db.execute_sql(
            f"ALTER TABLE {table_name} "
            "ADD COLUMN source_config_json TEXT DEFAULT '{}'"
        )

    if added_source_type:
        from app.core.video_source_types import infer_video_source_type

        rows = db.execute_sql(
            f"SELECT id, source_url FROM {table_name}"
        ).fetchall()
        for source_id, source_url in rows:
            inferred = infer_video_source_type(source_url)
            if inferred != 'rtsp':
                db.execute_sql(
                    f"UPDATE {table_name} SET source_type = ? WHERE id = ?"
                    if isinstance(db, pw.SqliteDatabase)
                    else f"UPDATE {table_name} SET source_type = %s WHERE id = %s",
                    (inferred, source_id),
                )


def _ensure_model_columns():
    _ensure_text_column(
        MLModel._meta.table_name,
        'model_role',
        '',
    )


def _ensure_nullable_text_column(table_name: str, column_name: str, max_length: int):
    if _column_exists(table_name, column_name):
        return
    db.execute_sql(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} VARCHAR({max_length}) NULL"
    )


def _ensure_nullable_float_column(table_name: str, column_name: str):
    if _column_exists(table_name, column_name):
        return
    col_type = 'DOUBLE PRECISION' if isinstance(db, pw.PostgresqlDatabase) else 'REAL'
    db.execute_sql(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {col_type} NULL"
    )


def _ensure_nullable_blob_column(table_name: str, column_name: str):
    if _column_exists(table_name, column_name):
        return
    col_type = 'BYTEA' if isinstance(db, pw.PostgresqlDatabase) else 'BLOB'
    db.execute_sql(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {col_type} NULL"
    )


def _has_columns_index(
    table_name: str,
    columns: tuple[str, ...],
    *,
    unique: bool | None = None,
) -> bool:
    for index in db.get_indexes(table_name):
        if tuple(index.columns) != columns:
            continue
        if unique is None or bool(index.unique) == unique:
            return True
    return False


def _ensure_portability_columns(*, create_indexes: bool = True):
    resources = (Algorithm, ExternalApi, Workflow, Hook, MLModel)
    for model in resources:
        table_name = model._meta.table_name
        if not db.table_exists(table_name):
            continue
        _ensure_nullable_text_column(table_name, 'portable_id', 36)
        if (
            create_indexes
            and not _has_columns_index(table_name, ('portable_id',), unique=True)
        ):
            db.execute_sql(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {table_name}_portable_id_unique "
                f"ON {table_name} (portable_id)"
            )

    model_table = MLModel._meta.table_name
    if not db.table_exists(model_table):
        return
    _ensure_nullable_text_column(model_table, 'artifact_sha256', 64)
    if (
        create_indexes
        and not _has_columns_index(model_table, ('artifact_sha256',))
    ):
        db.execute_sql(
            f"CREATE INDEX IF NOT EXISTS {model_table}_artifact_sha256 "
            f"ON {model_table} (artifact_sha256)"
        )


if __name__ == "__main__":
    setup_database()
