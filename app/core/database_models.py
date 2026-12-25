import json
import uuid

import peewee as pw

from app.config import (
    DB_BACKEND,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PATH,
    DB_PORT,
    DB_SSLMODE,
    DB_USER,
    DEFAULT_DECODE_HEIGHT,
    DEFAULT_DECODE_WIDTH,
)


class DatabaseConfig:
    """数据库配置类"""

    def __init__(
        self,
        db_backend: str = DB_BACKEND,
        db_path: str = DB_PATH,
        db_name: str = DB_NAME,
        db_user: str = DB_USER,
        db_password: str = DB_PASSWORD,
        db_host: str = DB_HOST,
        db_port: int = DB_PORT,
        db_sslmode: str = DB_SSLMODE,
    ):
        if db_backend == 'sqlite':
            self.database = pw.SqliteDatabase(
                db_path,
                check_same_thread=False,
                pragmas={
                    'foreign_keys': 1,
                    'journal_mode': 'wal',
                    'synchronous': 'normal',
                },
            )
        else:
            self.database = pw.PostgresqlDatabase(
                db_name,
                user=db_user,
                password=db_password,
                host=db_host,
                port=db_port,
                sslmode=db_sslmode,
                autorollback=True,
            )

    def get_database(self):
        return self.database


db_config = DatabaseConfig()
db = db_config.get_database()


def close_database_connection(database=None) -> bool:
    """Close the current thread's connection without opening a new one."""
    target = database if database is not None else db
    if target.is_closed():
        return False
    target.close()
    return True


def _new_portable_id():
    return str(uuid.uuid4())


class BaseModel(pw.Model):
    class Meta:
        database = db


class Algorithm(BaseModel):
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField(unique=True)
    description = pw.TextField(null=True)

    # === 脚本配置 ===
    script_path = pw.TextField()
    script_config = pw.TextField(default='{}')

    # === 扩展配置（执行配置等） ===
    ext_config_json = pw.TextField(default='{}')

    # === Hook配置 ===
    enabled_hooks = pw.TextField(null=True)

    created_at = pw.DateTimeField(null=True)
    updated_at = pw.DateTimeField(null=True)
    created_by = pw.CharField(default='admin')

    @property
    def config_dict(self):
        """获取解析后的脚本配置"""
        try:
            return json.loads(self.script_config) if self.script_config else {}
        except:
            return {}

    @property
    def ext_config(self):
        """获取解析后的扩展配置"""
        try:
            return json.loads(self.ext_config_json) if self.ext_config_json else {}
        except:
            return {}


class VideoSource(BaseModel):
    """视频源管理"""
    id = pw.AutoField()
    name = pw.CharField()
    enabled = pw.BooleanField(default=True)
    source_code = pw.CharField(max_length=255, unique=True)
    source_type = pw.CharField(max_length=32, default='rtsp')
    source_url = pw.TextField()
    source_config_json = pw.TextField(default='{}')
    source_decode_width = pw.IntegerField(default=DEFAULT_DECODE_WIDTH)
    source_decode_height = pw.IntegerField(default=DEFAULT_DECODE_HEIGHT)
    source_fps = pw.IntegerField(default=5)
    source_codec = pw.CharField(max_length=16, default='unknown')
    # NULL 表示继承系统 DECODE_KEYFRAMES_ONLY；否则按源覆盖。
    decode_keyframes_only = pw.BooleanField(null=True, default=None)
    status = pw.CharField(default='STOPPED')
    decoder_pid = pw.IntegerField(null=True)
    created_by = pw.CharField(default='admin')

    @property
    def source_config(self):
        from app.core.video_source_types import parse_source_config_json

        return parse_source_config_json(getattr(self, 'source_config_json', None))

    @property
    def effective_source_type(self):
        from app.core.video_source_types import get_effective_source_type

        return get_effective_source_type(self)

    @property
    def buffer_name(self):
        return self.analysis_buffer_name

    @property
    def analysis_buffer_name(self):
        return f'video_buffer.analysis.{self.source_code}'

    @property
    def recording_buffer_name(self):
        return f'video_buffer.recording.{self.source_code}'


# ==================== 外部 API 管理表 ====================

class ExternalApi(BaseModel):
    """外部算法 API 配置表"""
    id = pw.AutoField()
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField(unique=True)
    description = pw.TextField(null=True)
    endpoint_url = pw.TextField()
    method = pw.CharField(default='POST')
    headers_json = pw.TextField(default='{}')
    request_template_json = pw.TextField(default='{}')
    input_schema_json = pw.TextField(default='[]')
    output_schema_json = pw.TextField(default='[]')
    output_mapping_json = pw.TextField(default='{}')
    timeout_seconds = pw.IntegerField(default=30)
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField(null=True)
    updated_at = pw.DateTimeField(null=True)
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'external_apis'

    @property
    def headers(self):
        try:
            return json.loads(self.headers_json) if self.headers_json else {}
        except Exception:
            return {}

    @property
    def request_template(self):
        try:
            return json.loads(self.request_template_json) if self.request_template_json else {}
        except Exception:
            return {}

    @property
    def input_schema(self):
        try:
            return json.loads(self.input_schema_json) if self.input_schema_json else []
        except Exception:
            return []

    @property
    def output_schema(self):
        try:
            return json.loads(self.output_schema_json) if self.output_schema_json else []
        except Exception:
            return []

    @property
    def output_mapping(self):
        try:
            return json.loads(self.output_mapping_json) if self.output_mapping_json else {}
        except Exception:
            return {}


# ==================== 工作流配置表 ====================

class Workflow(BaseModel):
    """工作流配置表"""
    id = pw.AutoField()
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField()                    # 工作流名称
    description = pw.TextField(null=True)    # 描述
    workflow_data = pw.TextField(default='{}')  # 工作流数据（JSON）：包含节点和连线
    is_active = pw.BooleanField(default=False)  # 是否激活
    is_template = pw.BooleanField(default=False, index=True)  # 是否为编排模板
    source_template = pw.ForeignKeyField(
        'self',
        backref='derived_workflows',
        null=True,
        on_delete='RESTRICT',
    )  # 派生编排的来源模板
    video_source = pw.ForeignKeyField(
        VideoSource,
        backref='workflows',
        null=True,
        on_delete='SET NULL',
    )  # 从 workflow_data 同步的视频源，用于筛选和唯一约束
    config_version = pw.IntegerField(default=1)  # 配置版本号（每次修改递增，用于检测变更）
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'workflows'
        indexes = (
            (('source_template', 'video_source'), True),
        )

    @property
    def data_dict(self):
        """获取解析后的工作流数据"""
        try:
            if not self.workflow_data:
                return {}
            return json.loads(self.workflow_data)
        except Exception as e:
            import logging
            logging.error(f"解析工作流数据失败 (ID={self.id}): {e}, 原始数据: {self.workflow_data[:200]}")
            return {}


class PeopleCrossingEvent(BaseModel):
    event_id = pw.CharField(max_length=32, primary_key=True)
    workflow = pw.ForeignKeyField(Workflow, on_delete='CASCADE', backref='people_crossing_events')
    source_id = pw.IntegerField()
    node_id = pw.TextField()
    gate_id = pw.CharField(max_length=64)
    gate_name = pw.CharField(max_length=100)
    direction = pw.CharField(max_length=3, constraints=[pw.Check("direction IN ('in', 'out')")])
    occurred_at = pw.DoubleField()
    tracking_session_id = pw.CharField(max_length=32)
    track_id = pw.BigIntegerField()
    crop_path = pw.CharField(max_length=255, null=True)
    frame_path = pw.CharField(max_length=255, null=True)
    crop_bbox = pw.CharField(max_length=128, null=True)
    frame_overlay = pw.TextField(null=True)
    visitor_id = pw.CharField(max_length=32, null=True)
    dedup_status = pw.CharField(max_length=24, null=True)
    dedup_similarity = pw.DoubleField(null=True)
    dedup_model_contract = pw.CharField(max_length=128, null=True)
    pending_embedding = pw.BlobField(null=True)
    pending_embedding_contract = pw.CharField(max_length=128, null=True)

    class Meta:
        table_name = 'people_crossing_events'
        indexes = (
            (('workflow', 'node_id', 'occurred_at'), False),
            (('workflow', 'occurred_at'), False),
            (('occurred_at',), False),
            (('dedup_status', 'occurred_at'), False),
            (('visitor_id', 'occurred_at'), False),
        )


class PeopleCrossingHourly(BaseModel):
    workflow = pw.ForeignKeyField(Workflow, on_delete='CASCADE', backref='people_crossing_hourly')
    source_id = pw.IntegerField()
    node_id = pw.TextField()
    gate_id = pw.CharField(max_length=64)
    gate_name = pw.CharField(max_length=100)
    bucket_start = pw.BigIntegerField()
    in_count = pw.BigIntegerField(default=0)
    out_count = pw.BigIntegerField(default=0)
    updated_at = pw.DoubleField(default=0.0)

    class Meta:
        table_name = 'people_crossing_hourly'
        indexes = (
            (('workflow', 'source_id', 'node_id', 'gate_id', 'bucket_start'), True),
            (('workflow', 'node_id', 'bucket_start'), False),
            (('workflow', 'bucket_start'), False),
        )


class PeopleFlowVisitor(BaseModel):
    visitor_id = pw.CharField(max_length=32, primary_key=True)
    day_key = pw.CharField(max_length=10)
    day_start = pw.BigIntegerField()
    visitor_seq = pw.IntegerField()
    model_contract = pw.CharField(max_length=128)
    first_seen_at = pw.DoubleField()
    last_seen_at = pw.DoubleField()
    first_workflow_id = pw.IntegerField()
    first_source_id = pw.IntegerField()
    last_source_id = pw.IntegerField()
    first_event_id = pw.CharField(max_length=32, null=True)
    crossing_count = pw.IntegerField(default=0)
    in_count = pw.IntegerField(default=0)
    out_count = pw.IntegerField(default=0)

    class Meta:
        table_name = 'people_flow_visitors'
        indexes = (
            (('day_key', 'visitor_seq'), True),
            (('day_start',), False),
        )


class PeopleFlowVisitorEmbedding(BaseModel):
    visitor = pw.ForeignKeyField(
        PeopleFlowVisitor,
        field=PeopleFlowVisitor.visitor_id,
        on_delete='CASCADE',
        backref='embeddings',
    )
    day_start = pw.BigIntegerField()
    slot_index = pw.IntegerField()
    model_contract = pw.CharField(max_length=128)
    dimension = pw.IntegerField()
    embedding_fp16 = pw.BlobField()
    source_id = pw.IntegerField(null=True)
    updated_at = pw.DoubleField()

    class Meta:
        table_name = 'people_flow_visitor_embeddings'
        indexes = (
            (('visitor', 'slot_index'), True),
            (('day_start', 'model_contract'), False),
        )


class PeopleFlowVisitorWorkflowDaily(BaseModel):
    day_start = pw.BigIntegerField()
    workflow = pw.ForeignKeyField(Workflow, on_delete='CASCADE', backref='people_flow_visitor_days')
    visitor_id = pw.CharField(max_length=32)
    first_in_at = pw.DoubleField(null=True)
    first_in_bucket = pw.BigIntegerField(null=True)
    in_count = pw.IntegerField(default=0)
    out_count = pw.IntegerField(default=0)

    class Meta:
        table_name = 'people_flow_visitor_workflow_daily'
        indexes = (
            (('day_start', 'workflow', 'visitor_id'), True),
            (('workflow', 'day_start'), False),
        )


class WorkflowNode(BaseModel):
    """工作流节点配置"""
    id = pw.AutoField()
    workflow = pw.ForeignKeyField(Workflow, backref='nodes', on_delete='CASCADE')
    node_id = pw.CharField()                 # 节点ID（前端生成的UUID）
    node_type = pw.CharField()               # 节点类型：source, algorithm, output, condition
    node_data = pw.TextField(default='{}')  # 节点配置数据（JSON）
    position_x = pw.FloatField(default=0)    # X坐标
    position_y = pw.FloatField(default=0)    # Y坐标

    class Meta:
        table_name = 'workflow_nodes'
        indexes = (
            (('workflow', 'node_id'), True),
        )

    @property
    def data_dict(self):
        """获取解析后的节点数据"""
        try:
            return json.loads(self.node_data) if self.node_data else {}
        except:
            return {}


class WorkflowConnection(BaseModel):
    """工作流连线配置"""
    id = pw.AutoField()
    workflow = pw.ForeignKeyField(Workflow, backref='connections', on_delete='CASCADE')
    from_node_id = pw.CharField()            # 源节点ID
    to_node_id = pw.CharField()              # 目标节点ID
    from_port = pw.CharField(default='output')  # 输出端口：output, true, false
    to_port = pw.CharField(default='input')     # 输入端口：input
    condition = pw.CharField(null=True)      # 条件：detected, not_detected, null
    label = pw.CharField(null=True)          # 连线标签

    class Meta:
        table_name = 'workflow_connections'
        indexes = (
            (('workflow', 'from_node_id', 'to_node_id'), False),
        )


class Alert(BaseModel):
    id = pw.AutoField()
    video_source = pw.ForeignKeyField(VideoSource, backref='alerts', on_delete='CASCADE')
    workflow = pw.ForeignKeyField(Workflow, backref='alerts', on_delete='SET NULL', null=True)
    alert_time = pw.DateTimeField()
    alert_type = pw.CharField()
    alert_level = pw.CharField(default='info')  # 告警级别: info, warning, error, critical
    alert_message = pw.TextField(null=True)
    alert_image = pw.TextField(null=True)
    alert_image_ori = pw.TextField(null=True)
    alert_video = pw.TextField(null=True)

    # 检测序列相关字段
    detection_count = pw.IntegerField(default=1)
    window_stats = pw.TextField(null=True)
    detection_images = pw.TextField(null=True)
    created_by = pw.CharField(default='admin')

    class Meta:
        indexes = (
            (('alert_time',), False),
            (('created_by', 'alert_time'), False),
        )


class AlertReview(BaseModel):
    """One durable, one-shot follow-up inspection for an alert."""
    id = pw.AutoField()
    alert = pw.ForeignKeyField(Alert, backref='reviews', unique=True, on_delete='CASCADE')
    workflow = pw.ForeignKeyField(Workflow, null=True, on_delete='SET NULL')
    video_source = pw.ForeignKeyField(VideoSource, on_delete='CASCADE')
    node_id = pw.CharField()
    due_at = pw.DateTimeField(index=True)
    confirmation_seconds = pw.IntegerField(default=60)
    publish_to_mq = pw.BooleanField(default=True)
    status = pw.CharField(default='pending', index=True)
    started_at = pw.DateTimeField(null=True)
    confirmation_started_at = pw.DateTimeField(null=True)
    completed_at = pw.DateTimeField(null=True)
    sample_count = pw.IntegerField(default=0)
    last_frame_timestamp = pw.FloatField(null=True)
    image = pw.TextField(null=True)
    image_ori = pw.TextField(null=True)
    detection_summary = pw.TextField(null=True)
    error = pw.TextField(null=True)


class DeliveryTask(BaseModel):
    """Shared state for persistent delivery outboxes."""
    id = pw.AutoField()
    delivery_mode = pw.CharField(default='url')
    status = pw.CharField(default='pending')
    attempts = pw.IntegerField(default=0)
    next_attempt_at = pw.DateTimeField()
    locked_at = pw.DateTimeField(null=True)
    last_error = pw.TextField(null=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    completed_at = pw.DateTimeField(null=True)


class AlertDeliveryTask(DeliveryTask):
    alert = pw.ForeignKeyField(Alert, backref='delivery_tasks', on_delete='CASCADE')
    event_type = pw.CharField(default='alert.created')

    class Meta:
        table_name = 'alert_delivery_tasks'
        indexes = (
            (('alert', 'event_type'), True),
            (('status', 'next_attempt_at'), False),
        )


class PeopleCrossingDeliveryTask(DeliveryTask):
    crossing = pw.ForeignKeyField(PeopleCrossingEvent, on_delete='CASCADE', backref='delivery_tasks')
    event_type = pw.CharField()

    class Meta:
        table_name = 'people_crossing_delivery_tasks'
        indexes = (
            (('crossing', 'event_type'), True),
            (('status', 'next_attempt_at'), False),
        )


class AlertExportTask(BaseModel):
    """Asynchronous alert record export job."""

    id = pw.AutoField()
    created_by = pw.CharField(default='admin')
    status = pw.CharField(default='pending')
    filters_json = pw.TextField(default='{}')
    filter_summary = pw.TextField(null=True)
    total_count = pw.IntegerField(default=0)
    processed_count = pw.IntegerField(default=0)
    missing_image_count = pw.IntegerField(default=0)
    file_name = pw.TextField(null=True)
    file_path = pw.TextField(null=True)
    file_size = pw.IntegerField(null=True)
    error_message = pw.TextField(null=True)
    locked_at = pw.DateTimeField(null=True)
    created_at = pw.DateTimeField()
    started_at = pw.DateTimeField(null=True)
    finished_at = pw.DateTimeField(null=True)
    expires_at = pw.DateTimeField(null=True)

    class Meta:
        table_name = 'alert_export_tasks'
        indexes = (
            (('status', 'created_at'), False),
            (('created_by', 'status'), False),
        )


class WorkflowTestResult(BaseModel):
    """工作流测试结果（独立于 Alert，不参与告警统计）"""
    id = pw.AutoField()
    workflow = pw.ForeignKeyField(Workflow, backref='test_results', on_delete='SET NULL', null=True)
    video_source = pw.ForeignKeyField(VideoSource, backref='workflow_test_results', on_delete='SET NULL', null=True)
    test_time = pw.DateTimeField()
    media_type = pw.CharField(default='image')  # image | video
    success = pw.BooleanField(default=True)
    execution_time_ms = pw.IntegerField(default=0)

    # 复用 Alert 兼容字段，便于前端统一展示
    alert_type = pw.CharField(default='workflow_test')
    alert_level = pw.CharField(default='info')
    alert_message = pw.TextField(null=True)
    alert_image = pw.TextField(null=True)
    alert_image_ori = pw.TextField(null=True)
    alert_video = pw.TextField(null=True)
    detection_count = pw.IntegerField(default=0)
    window_stats = pw.TextField(null=True)
    detection_images = pw.TextField(null=True)

    # 保留完整测试结果（JSON字符串）
    result_json = pw.TextField(null=True)
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'workflow_test_results'
        indexes = (
            (('test_time',), False),
            (('workflow', 'test_time'), False),
            (('media_type', 'test_time'), False),
        )


# ==================== 脚本支持相关表 ====================

class ScriptVersion(BaseModel):
    """脚本版本管理"""
    algorithm = pw.ForeignKeyField(Algorithm, backref='script_versions', on_delete='CASCADE')
    version = pw.CharField()
    script_path = pw.TextField()
    file_hash = pw.CharField()
    content_hash = pw.CharField()
    changelog = pw.TextField(null=True)
    is_active = pw.BooleanField(default=False)
    created_at = pw.DateTimeField()
    created_by = pw.CharField(default='system')

    class Meta:
        indexes = (
            (('algorithm', 'version'), True),
        )


class Hook(BaseModel):
    """Hook定义"""
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField(unique=True)
    hook_point = pw.CharField()  # 'pre_detect', 'post_detect', 'pre_alert', 'pre_record', 'post_record'
    script_path = pw.TextField()  # Hook脚本路径
    entry_function = pw.CharField(default='execute')
    priority = pw.IntegerField(default=100)
    condition_json = pw.TextField(null=True)  # Hook触发条件（JSON）
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()

    @property
    def condition(self):
        """获取解析后的条件配置"""
        try:
            return json.loads(self.condition_json) if self.condition_json else {}
        except:
            return {}


class AlgorithmHook(BaseModel):
    """算法与Hook的关联表"""
    algorithm = pw.ForeignKeyField(Algorithm, backref='algorithm_hooks', on_delete='CASCADE')
    hook = pw.ForeignKeyField(Hook, backref='algorithm_hooks', on_delete='CASCADE')
    enabled = pw.BooleanField(default=True)
    hook_config = pw.TextField(null=True)  # Hook特定配置（JSON）

    class Meta:
        indexes = (
            (('algorithm', 'hook'), True),
        )

    @property
    def config(self):
        """获取解析后的Hook配置"""
        try:
            return json.loads(self.hook_config) if self.hook_config else {}
        except:
            return {}


class ScriptExecutionLog(BaseModel):
    """脚本执行日志"""
    algorithm = pw.ForeignKeyField(Algorithm, backref='execution_logs', on_delete='CASCADE')
    video_source = pw.ForeignKeyField(VideoSource, backref='script_execution_logs', on_delete='CASCADE')
    hook = pw.ForeignKeyField(Hook, backref='execution_logs', null=True, on_delete='SET NULL')
    script_path = pw.TextField()
    entry_function = pw.CharField()
    execution_time_ms = pw.IntegerField()
    success = pw.BooleanField()
    error_message = pw.TextField(null=True)
    memory_used_mb = pw.IntegerField(null=True)
    result_count = pw.IntegerField(default=0)
    frame_timestamp = pw.FloatField(null=True)
    executed_at = pw.DateTimeField()




# ==================== 模型管理相关表 ====================

class MLModel(BaseModel):
    """AI模型文件管理表"""
    id = pw.AutoField()
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField()                # 模型显示名称，如 "YOLOv8n Person"
    filename = pw.CharField()            # 实际文件名，如 "yolov8n.pt"
    file_path = pw.CharField()           # 完整路径
    file_size = pw.IntegerField()        # 文件大小（字节）
    artifact_sha256 = pw.CharField(max_length=64, null=True, index=True)
    model_type = pw.CharField()          # 类型：YOLO, ONNX, TensorRT等
    model_role = pw.CharField(null=True) # 模型角色：OCR detection/recognition 等
    framework = pw.CharField()           # 框架：ultralytics, pytorch, onnx等
    input_shape = pw.CharField(null=True)# 输入尺寸，如 "640x640"
    classes = pw.TextField(null=True)    # 支持的类别JSON，如 {"0": "person", "1": "car"}
    model_postprocess = pw.TextField(null=True)  # 模型级后处理配置JSON
    description = pw.TextField(null=True)# 描述
    version = pw.CharField(default='v1.0')# 版本号
    tags = pw.TextField(null=True)       # 标签JSON数组，如 ["person", "detection"]

    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    uploaded_by = pw.CharField(default='admin') # 上传者

    # 统计信息
    download_count = pw.IntegerField(default=0)
    usage_count = pw.IntegerField(default=0)    # 被多少个算法使用
    enabled = pw.BooleanField(default=True)

    class Meta:
        table_name = 'ml_models'  # 明确指定表名
        indexes = (
            (('name', 'version'), True),  # 名称+版本唯一
        )

    @property
    def classes_dict(self):
        """获取解析后的类别字典"""
        try:
            return json.loads(self.classes) if self.classes else {}
        except:
            return {}

    @property
    def tags_list(self):
        """获取解析后的标签列表"""
        try:
            return json.loads(self.tags) if self.tags else []
        except:
            return []

    @property
    def model_postprocess_dict(self):
        """获取解析后的模型级后处理配置"""
        try:
            return json.loads(self.model_postprocess) if self.model_postprocess else None
        except:
            return None

    def increment_usage(self):
        """增加使用计数"""
        self.usage_count += 1
        self.save()

    def decrement_usage(self):
        """减少使用计数"""
        if self.usage_count > 0:
            self.usage_count -= 1
            self.save()


# ==================== 人脸识别相关表 ====================

class FaceModelBundle(BaseModel):
    """Logical face model with platform-specific artifacts."""

    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField()
    version = pw.CharField(default='v1.0')
    contract_id = pw.CharField(max_length=128)
    embedding_dimension = pw.IntegerField(default=512)
    input_size = pw.CharField(default='112x112')
    preprocess_json = pw.TextField(default='{}')
    license_name = pw.CharField(null=True)
    license_url = pw.TextField(null=True)
    commercial_use_allowed = pw.BooleanField(default=False)
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'face_model_bundles'
        indexes = ((('name', 'version'), True),)

    @property
    def preprocess(self):
        try:
            return json.loads(self.preprocess_json) if self.preprocess_json else {}
        except Exception:
            return {}


class FaceModelArtifact(BaseModel):
    """One executable detector/embedder artifact for a model bundle."""

    bundle = pw.ForeignKeyField(FaceModelBundle, backref='artifacts', on_delete='CASCADE')
    role = pw.CharField(max_length=32)  # detection | embedding
    runtime = pw.CharField(max_length=32)  # onnxruntime | tensorrt | rknn
    architecture = pw.CharField(max_length=32, default='any')
    device = pw.CharField(max_length=32, default='any')
    filename = pw.CharField()
    file_path = pw.TextField()
    file_size = pw.IntegerField(default=0)
    artifact_sha256 = pw.CharField(max_length=64, index=True)
    metadata_json = pw.TextField(default='{}')
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()

    class Meta:
        table_name = 'face_model_artifacts'
        indexes = (
            (('bundle', 'role', 'runtime', 'architecture', 'device'), True),
        )

    @property
    def metadata(self):
        try:
            return json.loads(self.metadata_json) if self.metadata_json else {}
        except Exception:
            return {}


# ==================== 行人 ReID 模型相关表 ====================

class ReIdModelBundle(BaseModel):
    """Backend-neutral person ReID embedding contract."""

    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField()
    version = pw.CharField(default='v1.0')
    contract_id = pw.CharField(max_length=128, unique=True)
    target_type = pw.CharField(max_length=32, default='person')
    embedding_dimension = pw.IntegerField(default=512)
    input_size = pw.CharField(default='256x128')
    preprocess_json = pw.TextField(default='{}')
    distance_metric = pw.CharField(max_length=32, default='cosine')
    default_similarity_threshold = pw.FloatField(default=0.75)
    license_name = pw.CharField(null=True)
    license_url = pw.TextField(null=True)
    commercial_use_allowed = pw.BooleanField(default=False)
    description = pw.TextField(null=True)
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'reid_model_bundles'
        indexes = ((('name', 'version'), True),)

    @property
    def preprocess(self):
        try:
            return json.loads(self.preprocess_json) if self.preprocess_json else {}
        except Exception:
            return {}


class ReIdModelArtifact(BaseModel):
    """One platform-specific executable for a ReID contract."""

    bundle = pw.ForeignKeyField(ReIdModelBundle, backref='artifacts', on_delete='CASCADE')
    runtime = pw.CharField(max_length=32)
    architecture = pw.CharField(max_length=32, default='any')
    device = pw.CharField(max_length=32, default='any')
    filename = pw.CharField()
    file_path = pw.TextField()
    file_size = pw.IntegerField(default=0)
    artifact_sha256 = pw.CharField(max_length=64, index=True)
    metadata_json = pw.TextField(default='{}')
    validation_status = pw.CharField(max_length=32, default='unvalidated')
    validated_at = pw.DateTimeField(null=True)
    validation_runtime = pw.CharField(max_length=32, null=True)
    validation_error = pw.TextField(null=True)
    last_inference_ms = pw.FloatField(null=True)
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()

    class Meta:
        table_name = 'reid_model_artifacts'
        indexes = (
            (('bundle', 'runtime', 'architecture', 'device'), True),
        )

    @property
    def metadata(self):
        try:
            return json.loads(self.metadata_json) if self.metadata_json else {}
        except Exception:
            return {}


class ReIdModelImportJob(BaseModel):
    bundle = pw.ForeignKeyField(ReIdModelBundle, backref='import_jobs', on_delete='CASCADE')
    status = pw.CharField(default='pending')
    source_json = pw.TextField(default='{}')
    progress = pw.IntegerField(default=0)
    error_message = pw.TextField(null=True)
    artifact = pw.ForeignKeyField(
        ReIdModelArtifact, backref='import_job', null=True, on_delete='SET NULL'
    )
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'reid_model_import_jobs'

    @property
    def source(self):
        try:
            return json.loads(self.source_json) if self.source_json else {}
        except Exception:
            return {}


class FaceGallery(BaseModel):
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    name = pw.CharField()
    description = pw.TextField(null=True)
    model_bundle = pw.ForeignKeyField(
        FaceModelBundle,
        backref='galleries',
        null=True,
        on_delete='SET NULL',
    )
    gallery_version = pw.IntegerField(default=1)
    high_threshold = pw.FloatField(default=0.60)
    low_threshold = pw.FloatField(default=0.50)
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'face_galleries'
        indexes = ((('created_by', 'name'), True),)


class FacePerson(BaseModel):
    portable_id = pw.CharField(max_length=36, null=True, unique=True, default=_new_portable_id)
    person_code = pw.CharField(max_length=128)
    name = pw.CharField()
    metadata_json = pw.TextField(default='{}')
    enabled = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'face_persons'
        indexes = ((('created_by', 'person_code'), True),)

    @property
    def metadata(self):
        try:
            return json.loads(self.metadata_json) if self.metadata_json else {}
        except Exception:
            return {}


class FaceGalleryMembership(BaseModel):
    gallery = pw.ForeignKeyField(FaceGallery, backref='memberships', on_delete='CASCADE')
    person = pw.ForeignKeyField(FacePerson, backref='gallery_memberships', on_delete='CASCADE')
    created_at = pw.DateTimeField()

    class Meta:
        table_name = 'face_gallery_memberships'
        indexes = ((('gallery', 'person'), True),)


class FaceTemplate(BaseModel):
    person = pw.ForeignKeyField(FacePerson, backref='face_templates', on_delete='CASCADE')
    encrypted_image = pw.BlobField()
    encrypted_embedding = pw.BlobField(null=True)
    image_mime = pw.CharField(max_length=64, default='image/jpeg')
    image_sha256 = pw.CharField(max_length=64, index=True)
    quality_score = pw.FloatField(null=True)
    model_contract = pw.CharField(max_length=128, null=True)
    inference_backend = pw.CharField(max_length=32, null=True)
    created_at = pw.DateTimeField()
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'face_templates'
        indexes = ((('person', 'image_sha256', 'model_contract'), True),)


class FaceEvent(BaseModel):
    video_source = pw.ForeignKeyField(
        VideoSource, backref='face_events', null=True, on_delete='SET NULL'
    )
    workflow = pw.ForeignKeyField(
        Workflow, backref='face_events', null=True, on_delete='SET NULL'
    )
    gallery = pw.ForeignKeyField(
        FaceGallery, backref='events', null=True, on_delete='SET NULL'
    )
    person = pw.ForeignKeyField(
        FacePerson, backref='events', null=True, on_delete='SET NULL'
    )
    track_id = pw.CharField(max_length=128, null=True)
    identity_status = pw.CharField(max_length=32, index=True)
    person_code_snapshot = pw.CharField(max_length=128, null=True)
    person_name_snapshot = pw.CharField(null=True)
    similarity = pw.FloatField(null=True)
    threshold = pw.FloatField(null=True)
    quality_json = pw.TextField(default='{}')
    snapshot_path = pw.TextField(null=True)
    liveness_status = pw.CharField(max_length=32, default='not_checked')
    model_contract = pw.CharField(max_length=128, null=True)
    inference_backend = pw.CharField(max_length=32, null=True)
    occurred_at = pw.DateTimeField(index=True)
    expires_at = pw.DateTimeField(null=True, index=True)
    created_by = pw.CharField(default='system')

    class Meta:
        table_name = 'face_events'
        indexes = (
            (('video_source', 'occurred_at'), False),
            (('gallery', 'occurred_at'), False),
            (('person', 'occurred_at'), False),
        )

    @property
    def quality(self):
        try:
            return json.loads(self.quality_json) if self.quality_json else {}
        except Exception:
            return {}


class FaceImportJob(BaseModel):
    gallery = pw.ForeignKeyField(FaceGallery, backref='import_jobs', on_delete='CASCADE')
    status = pw.CharField(max_length=32, default='pending', index=True)
    encrypted_archive_path = pw.TextField()
    total_people = pw.IntegerField(default=0)
    total_images = pw.IntegerField(default=0)
    processed_people = pw.IntegerField(default=0)
    succeeded_people = pw.IntegerField(default=0)
    failed_people = pw.IntegerField(default=0)
    errors_json = pw.TextField(default='[]')
    locked_at = pw.DateTimeField(null=True, index=True)
    created_at = pw.DateTimeField()
    updated_at = pw.DateTimeField()
    completed_at = pw.DateTimeField(null=True)
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'face_import_jobs'
        indexes = ((('created_by', 'created_at'), False),)

    @property
    def errors(self):
        try:
            return json.loads(self.errors_json) if self.errors_json else []
        except Exception:
            return []


class User(BaseModel):
    """用户表"""
    id = pw.AutoField()
    username = pw.CharField(unique=True, max_length=50)
    password_hash = pw.CharField(max_length=255)
    role = pw.CharField(max_length=20, default='user')
    created_at = pw.DateTimeField()
    last_login = pw.DateTimeField(null=True)
    enabled = pw.BooleanField(default=True)
    must_change_password = pw.BooleanField(default=False)
    password_changed_at = pw.DateTimeField(null=True)
    token_version = pw.IntegerField(default=1)
    failed_login_attempts = pw.IntegerField(default=0)
    locked_until = pw.DateTimeField(null=True)

    class Meta:
        table_name = 'users'


class AuthCaptcha(BaseModel):
    """登录验证码挑战记录（单次使用、支持多 worker 共享）。"""

    id = pw.AutoField()
    captcha_id = pw.CharField(unique=True, max_length=64)
    answer_hash = pw.CharField(max_length=64)
    expires_at = pw.DateTimeField(index=True)
    created_at = pw.DateTimeField()

    class Meta:
        table_name = 'auth_captchas'


class AuthRateLimitEvent(BaseModel):
    """认证接口 IP 限流滑动窗口记录（支持多 worker 共享）。"""

    id = pw.AutoField()
    bucket = pw.CharField(max_length=32)
    client_ip = pw.CharField(max_length=64)
    created_at = pw.DateTimeField(index=True)

    class Meta:
        table_name = 'auth_rate_limit_events'
        indexes = (
            (('bucket', 'client_ip', 'created_at'), False),
        )


class AuditLog(BaseModel):
    """安全与管理操作审计日志表。"""

    id = pw.AutoField()
    created_at = pw.DateTimeField(index=True)
    actor_user_id = pw.IntegerField(null=True, index=True)
    actor_username = pw.CharField(max_length=100, default='anonymous', index=True)
    actor_role = pw.CharField(max_length=32, default='')
    action = pw.CharField(max_length=64, index=True)
    target_type = pw.CharField(max_length=64, default='')
    target_id = pw.CharField(max_length=128, default='')
    target_name = pw.CharField(max_length=255, default='')
    status = pw.CharField(max_length=16, default='success', index=True)
    client_ip = pw.CharField(max_length=64, default='')
    user_agent = pw.CharField(max_length=255, default='')
    details_json = pw.TextField(default='{}')

    class Meta:
        table_name = 'audit_logs'
        indexes = (
            (('action', 'created_at'), False),
            (('actor_username', 'created_at'), False),
            (('status', 'created_at'), False),
        )


class ApiKey(BaseModel):
    """用于系统级对外集成的 API Key（仅持久化摘要）。"""

    id = pw.AutoField()
    name = pw.CharField(unique=True, max_length=100)
    key_prefix = pw.CharField(max_length=24)
    key_hash = pw.CharField(unique=True, max_length=64)
    enabled = pw.BooleanField(default=True, index=True)
    created_at = pw.DateTimeField()
    last_used_at = pw.DateTimeField(null=True)
    created_by = pw.CharField(default='admin')

    class Meta:
        table_name = 'api_keys'


class SourceHealthLog(BaseModel):
    """视频源健康日志"""
    source = pw.ForeignKeyField(VideoSource, backref='health_logs', on_delete='CASCADE')
    event_type = pw.CharField()  # 事件类型：no_frame_warning, no_frame_critical, process_exit, low_fps, high_error_rate
    details = pw.TextField()  # 事件详情（JSON格式）
    severity = pw.CharField(default='info')  # 严重级别：info, warning, critical, error
    created_at = pw.DateTimeField()

    class Meta:
        table_name = 'source_health_logs'
        indexes = (
            (('source', 'created_at'), False),  # 用于查询某个源的历史
            (('event_type',), False),            # 用于按类型查询
            (('created_at',), False),            # 用于时间范围查询
        )


class SystemSetting(BaseModel):
    """系统设置表"""
    key = pw.CharField(unique=True, max_length=100)
    value = pw.TextField(default='')
    description = pw.TextField(null=True)
    updated_at = pw.DateTimeField(null=True)
    updated_by = pw.CharField(default='system')

    class Meta:
        table_name = 'system_settings'
