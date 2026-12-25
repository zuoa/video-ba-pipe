import { getDateLocale, tr, trf } from '@/i18n/tr';
import { useState } from 'react';
import { Space, Table, Tag, Typography, message } from 'antd';
import Button from '@/components/common/AppButton';
import {
  ApiOutlined,
  CopyOutlined,
  DownloadOutlined,
  FileMarkdownOutlined,
  FileTextOutlined,
  KeyOutlined,
} from '@ant-design/icons';
import { PageHeader } from '@/components/common';
import { downloadOpenApiGuide, downloadOpenApiSpec } from '@/services/api';
import { copyToClipboard } from '@/utils/clipboard';
import './index.css';

const { Paragraph, Text } = Typography;

const BASE_URL_PLACEHOLDER = getDateLocale() === 'en-US'
  ? 'http://<server-host>:5002/openapi/v1'
  : 'http://<服务器地址>:5002/openapi/v1';
const API_KEY_PLACEHOLDER = 'vbp_xxxxxxxxxxxxxxxx';

const METHOD_COLORS: Record<string, string> = {
  GET: 'green',
  POST: 'blue',
  PUT: 'purple',
  PATCH: 'orange',
};

interface ParamRow {
  name: string;
  type: string;
  required?: boolean;
  defaultValue?: string;
  description: string;
}

interface EndpointDoc {
  id: string;
  method: 'GET' | 'POST' | 'PUT' | 'PATCH';
  path: string;
  summary: string;
  description?: string;
  bodyParams?: ParamRow[];
  queryParams?: ParamRow[];
  curl: string;
  responseNote?: string;
  response: string;
}

const ERROR_CODE_ROWS = [
  { status: 400, code: 'invalid_request', description: tr("请求体不是合法 JSON 对象") },
  { status: 400, code: 'missing_required_field', description: tr("缺少必填字段") },
  { status: 400, code: 'invalid_field', description: tr("字段取值不合法") },
  { status: 400, code: 'unknown_field', description: tr("包含未定义的字段") },
  { status: 400, code: 'field_not_allowed', description: tr("字段不允许通过该接口修改") },
  { status: 400, code: 'invalid_workflow_template', description: tr("模板配置校验未通过") },
  { status: 400, code: 'workflow_template_not_deactivatable', description: tr("模板编排不能去激活") },
  { status: 400, code: 'workflow_template_not_configurable', description: tr("运行配置接口不能修改模板") },
  { status: 400, code: 'invalid_workflow_structure', description: tr("编排结构无效或插入点没有下游连接") },
  { status: 401, code: 'api_key_required', description: tr("缺少 X-API-Key 请求头") },
  { status: 401, code: 'invalid_api_key', description: tr("API Key 无效或已禁用") },
  { status: 404, code: 'video_source_not_found', description: tr("视频源不存在") },
  { status: 404, code: 'workflow_template_not_found', description: tr("编排模板不存在") },
  { status: 404, code: 'workflow_not_found', description: tr("编排不存在") },
  { status: 409, code: 'source_code_exists', description: tr("视频源编码已存在") },
  { status: 409, code: 'version_conflict', description: tr("配置版本发生变化，需重新查询") },
  { status: 409, code: 'entry_component_conflict', description: tr("同类入口组件位于分支、存在多个实例或未位于视频源入口主链") },
];

const ENDPOINTS: EndpointDoc[] = [
  {
    id: 'create-video-source',
    method: 'POST',
    path: '/video-sources',
    summary: tr("添加视频源"),
    bodyParams: [
      { name: 'source_code', type: 'string', required: true, description: tr("视频源唯一编码,仅允许字母、数字、. _ ~ -,最长 255") },
      { name: 'name', type: 'string', required: true, description: tr("视频源名称") },
      { name: 'source_url', type: 'string', required: true, description: tr("流地址(RTSP / HTTP-FLV / HLS / 本地文件)") },
      { name: 'enabled', type: 'boolean', defaultValue: 'true', description: tr("是否启用") },
      { name: 'source_decode_width', type: 'integer', defaultValue: '640', description: tr("解码宽度") },
      { name: 'source_decode_height', type: 'integer', defaultValue: '360', description: tr("解码高度") },
      { name: 'source_fps', type: 'integer', defaultValue: '5', description: tr("解码帧率") },
      { name: 'source_codec', type: 'string', defaultValue: 'unknown', description: tr("编码格式:unknown / h264 / h265") },
      { name: 'decode_keyframes_only', type: 'boolean | null', defaultValue: 'null', description: tr("仅解码关键帧；null 继承系统设置（默认关闭）") },
    ],
    curl: `curl -X POST ${BASE_URL_PLACEHOLDER}/video-sources \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "source_code": "cam-gate-01",
    "name": "${getDateLocale() === 'en-US' ? 'East Gate Camera' : '东门相机'}",
    "source_url": "rtsp://admin:password@192.168.1.100:554/Streaming/Channels/101",
    "source_decode_width": 640,
    "source_decode_height": 360,
    "source_fps": 5
  }'`,
    responseNote: tr("201 创建成功;source_code 已存在时返回 409"),
    response: tr("{\n  \"success\": true,\n  \"data\": {\n    \"id\": 12,\n    \"name\": \"东门相机\",\n    \"enabled\": true,\n    \"source_code\": \"cam-gate-01\",\n    \"source_url\": \"rtsp://admin:password@192.168.1.100:554/Streaming/Channels/101\",\n    \"source_decode_width\": 640,\n    \"source_decode_height\": 360,\n    \"source_fps\": 5,\n    \"source_codec\": \"unknown\",\n    \"decode_keyframes_only\": null,\n    \"status\": \"STOPPED\"\n  }\n}"),
  },
  {
    id: 'update-video-source',
    method: 'PATCH',
    path: '/video-sources/{source_code}',
    summary: tr("编辑视频源"),
    description: tr("仅允许修改下列字段;source_code 与 source_url 不可通过本接口修改。"),
    bodyParams: [
      { name: 'name', type: 'string', description: tr("视频源名称") },
      { name: 'enabled', type: 'boolean', description: tr("是否启用") },
      { name: 'source_decode_width', type: 'integer', description: tr("解码宽度") },
      { name: 'source_decode_height', type: 'integer', description: tr("解码高度") },
      { name: 'source_fps', type: 'integer', description: tr("目标帧率") },
      { name: 'source_codec', type: 'string', description: tr("编码格式:unknown / h264 / h265") },
      { name: 'decode_keyframes_only', type: 'boolean | null', description: tr("仅解码关键帧；null 继承系统设置") },
    ],
    curl: `curl -X PATCH ${BASE_URL_PLACEHOLDER}/video-sources/cam-gate-01 \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{ "name": "${getDateLocale() === 'en-US' ? 'East Gate Camera (HD)' : '东门相机(高清)'}", "source_fps": 15 }'`,
    responseNote: tr("200 更新成功,返回更新后的视频源对象(结构同「添加视频源」)"),
    response: tr("{\n  \"success\": true,\n  \"data\": {\n    \"id\": 12,\n    \"name\": \"东门相机(高清)\",\n    \"enabled\": true,\n    \"source_code\": \"cam-gate-01\",\n    \"source_fps\": 15,\n    \"status\": \"STOPPED\"\n  }\n}"),
  },
  {
    id: 'update-source-url',
    method: 'PUT',
    path: '/video-sources/{source_code}/source-url',
    summary: tr("更新视频源地址"),
    description: tr("可立即重启切换，也可让当前流继续运行，失效后再启用新地址。"),
    bodyParams: [
      { name: 'source_url', type: 'string', required: true, description: tr("新的流地址") },
      { name: 'switch_stream_immediately', type: 'boolean', required: false, description: tr("是否立即切换，默认 false；false 表示当前流失效后切换") },
    ],
    curl: `curl -X PUT ${BASE_URL_PLACEHOLDER}/video-sources/cam-gate-01/source-url \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{ "source_url": "rtsp://admin:password@192.168.1.101:554/Streaming/Channels/101", "switch_stream_immediately": false }'`,
    responseNote: tr("200 地址未变化或源未运行；202 已安排立即重载或失效后切换"),
    response: `{
  "success": true,
  "data": {
    "source_code": "cam-gate-01",
    "source_url": "rtsp://admin:password@192.168.1.101:554/Streaming/Channels/101",
    "changed": true,
    "switch_stream_immediately": false,
    "stream_switch": "deferred",
    "reload_scheduled": false,
    "switch_deferred": true
  }
}`,
  },
  {
    id: 'list-workflow-templates',
    method: 'GET',
    path: '/workflow-templates',
    summary: tr("查询全部编排模板"),
    description: tr("返回项中的 id 即为激活接口所需的 template_workflow_id。"),
    curl: `curl -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  ${BASE_URL_PLACEHOLDER}/workflow-templates`,
    responseNote: tr("200 模板列表"),
    response: tr("{\n  \"success\": true,\n  \"data\": {\n    \"items\": [\n      {\n        \"id\": 3,\n        \"name\": \"人员检测模板\",\n        \"description\": \"标准人员检测编排\",\n        \"workflow_data\": { \"nodes\": [], \"connections\": [] },\n        \"is_active\": false,\n        \"is_template\": true,\n        \"config_version\": 1,\n        \"created_at\": \"2026-01-01T10:00:00\",\n        \"updated_at\": \"2026-01-02T10:00:00\"\n      }\n    ],\n    \"total\": 1\n  }\n}"),
  },
  {
    id: 'activate-workflow',
    method: 'POST',
    path: '/workflow-activations',
    summary: tr("激活编排(按模板复制)"),
    description: tr("按「视频源 + 模板」复制生成派生编排并激活。相同视频源和模板的重复请求会复用并激活已有派生编排(幂等)。"),
    bodyParams: [
      { name: 'source_code', type: 'string', required: true, description: tr("视频源编码") },
      { name: 'template_workflow_id', type: 'integer', required: true, description: tr("编排模板 ID(由「查询编排模板」获取)") },
    ],
    curl: `curl -X POST ${BASE_URL_PLACEHOLDER}/workflow-activations \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{ "source_code": "cam-gate-01", "template_workflow_id": 3 }'`,
    responseNote: tr("201 派生编排已创建并激活;200 已有派生编排被复用并激活"),
    response: `{
  "success": true,
  "data": {
    "workflow_id": 25,
    "template_workflow_id": 3,
    "source_code": "cam-gate-01",
    "created": true,
    "is_active": true
  }
}`,
  },
  {
    id: 'list-workflows',
    method: 'GET',
    path: '/workflows',
    summary: tr("查询派生编排"),
    queryParams: [
      { name: 'source_code', type: 'string', description: tr("按视频源编码过滤;不传时返回全部非模板编排") },
    ],
    curl: `curl -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  "${BASE_URL_PLACEHOLDER}/workflows?source_code=cam-gate-01"`,
    responseNote: tr("200 编排列表,结构同「查询编排模板」"),
    response: tr("{\n  \"success\": true,\n  \"data\": {\n    \"items\": [\n      {\n        \"id\": 25,\n        \"name\": \"东门相机-人员检测模板\",\n        \"is_active\": true,\n        \"is_template\": false,\n        \"source_template_id\": 3,\n        \"source_template_name\": \"人员检测模板\",\n        \"video_source_id\": 12,\n        \"source_code\": \"cam-gate-01\",\n        \"config_version\": 1,\n        \"created_at\": \"2026-01-01T10:00:00\",\n        \"updated_at\": \"2026-01-02T10:00:00\"\n      }\n    ],\n    \"total\": 1\n  }\n}"),
  },
  {
    id: 'deactivate-workflow',
    method: 'POST',
    path: '/workflows/{workflow_id}/deactivate',
    summary: tr("去激活编排"),
    description: tr("模板编排不能去激活,将返回 400 workflow_template_not_deactivatable。"),
    curl: `curl -X POST ${BASE_URL_PLACEHOLDER}/workflows/25/deactivate \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}"`,
    responseNote: tr("200 编排已处于未激活状态"),
    response: `{
  "success": true,
  "data": { "workflow_id": 25, "is_active": false }
}`,
  },
  {
    id: 'get-workflow-configuration',
    method: 'GET',
    path: '/workflows/{workflow_id}/configuration',
    summary: tr("查询运行编排配置"),
    description: tr("返回当前运行编排的配置版本号、时间启动区间与热区绘制入口状态（configured / missing / conflict），以及可供批量修改的公共参数节点列表。模板编排不支持此接口。"),
    curl: `curl -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  ${BASE_URL_PLACEHOLDER}/workflows/25/configuration`,
    responseNote: tr("200 返回入口配置状态与公共参数节点 ID；未显式配置的公共参数返回 null"),
    response: `{
  "success": true,
  "data": {
    "workflow_id": 25,
    "config_version": 3,
    "is_active": true,
    "time_schedule": {
      "status": "missing",
      "node_id": null,
      "weekly_schedule": null
    },
    "roi_draw": {
      "status": "missing",
      "node_id": null,
      "roi_regions": null
    },
    "common_parameters": [
      {
        "node_id": "algorithm-001",
        "node_type": "algorithm",
        "name": "${getDateLocale() === 'en-US' ? 'Person Detection' : '人员检测'}",
        "allowed_fields": ["confidence", "interval_seconds"],
        "config": { "confidence": 0.5, "interval_seconds": 1 }
      }
    ]
  }
}`,
  },
  {
    id: 'configure-workflow-time-schedule',
    method: 'PUT',
    path: '/workflows/{workflow_id}/configuration/time-schedule',
    summary: tr("设置每周启用时段"),
    description: tr("按星期 1–7 配置编排生效时间，无需提供 node_id；编排缺少入口时间节点时自动按「视频源 → 时间启动区间 → 热区绘制 → 原下游」补建。按服务器本地时区判断，起止分钟均包含在内，跨日时段需拆成两天，全周至少一个时段。dry_run 默认为 true，预检无误后改为 false 正式提交。"),
    bodyParams: [
      { name: 'expected_version', type: 'integer', required: true, description: tr("查询配置接口返回的 config_version（乐观锁版本）") },
      { name: 'weekly_schedule', type: 'object', required: true, description: tr("ISO 星期 \"1\"–\"7\" 全部必填，每天为 [{\"start\":\"HH:MM\",\"end\":\"HH:MM\"}] 数组或空数组；全天使用 00:00–23:59") },
      { name: 'dry_run', type: 'boolean', defaultValue: 'true', description: tr("true 仅预检不落库；false 正式保存并由 Worker 异步重载已激活编排") },
    ],
    curl: `curl -X PUT ${BASE_URL_PLACEHOLDER}/workflows/25/configuration/time-schedule \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "expected_version": 3,
    "dry_run": true,
    "weekly_schedule": {
      "1": [{ "start": "08:00", "end": "18:00" }],
      "2": [{ "start": "08:00", "end": "18:00" }],
      "3": [{ "start": "08:00", "end": "18:00" }],
      "4": [{ "start": "08:00", "end": "18:00" }],
      "5": [{ "start": "08:00", "end": "18:00" }],
      "6": [],
      "7": []
    }
  }'`,
    responseNote: tr("200 预检通过或配置已保存；结构冲突或版本冲突返回 409"),
    response: `{
  "success": true,
  "data": {
    "workflow_id": 25,
    "config_version": 3,
    "dry_run": true,
    "is_active": true,
    "change": {
      "action": "created",
      "node_type": "time_schedule",
      "node_id": "time_schedule-a1b2c3",
      "fields": ["weekly_schedule"],
      "connections": []
    },
    "configuration": {
      "1": [{ "start": "08:00", "end": "18:00" }],
      "2": [{ "start": "08:00", "end": "18:00" }],
      "3": [{ "start": "08:00", "end": "18:00" }],
      "4": [{ "start": "08:00", "end": "18:00" }],
      "5": [{ "start": "08:00", "end": "18:00" }],
      "6": [],
      "7": []
    },
    "message": "${getDateLocale() === 'en-US' ? 'Dry run passed' : '预检通过'}"
  }
}`,
  },
  {
    id: 'configure-workflow-roi',
    method: 'PUT',
    path: '/workflows/{workflow_id}/configuration/roi',
    summary: tr("设置 ROI 区域"),
    description: tr("整体替换入口热区绘制区域，无需提供 node_id；缺失时自动补建。顶点为相对原始画面的归一化坐标 [0, 1]，至少三个不同顶点且面积非零。传空数组 [] 清除已有区域但不删除组件；组件不存在时无操作且版本不变。"),
    bodyParams: [
      { name: 'expected_version', type: 'integer', required: true, description: tr("查询配置接口返回的 config_version（乐观锁版本）") },
      { name: 'roi_regions', type: 'array', required: true, description: tr("区域列表，每项含 name、mode（pre_mask / crop_infer / post_filter）、polygon 及可选 anchor（九个目标框判定点之一）") },
      { name: 'dry_run', type: 'boolean', defaultValue: 'true', description: tr("true 仅预检不落库；false 正式保存并由 Worker 异步重载已激活编排") },
    ],
    curl: `curl -X PUT ${BASE_URL_PLACEHOLDER}/workflows/25/configuration/roi \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "expected_version": 4,
    "dry_run": true,
    "roi_regions": [
      {
        "name": "${getDateLocale() === 'en-US' ? 'Entrance Zone' : '入口检测区'}",
        "mode": "post_filter",
        "anchor": "bottom_center",
        "polygon": [
          { "x": 0.1, "y": 0.2 },
          { "x": 0.9, "y": 0.2 },
          { "x": 0.9, "y": 0.8 },
          { "x": 0.1, "y": 0.8 }
        ]
      }
    ]
  }'`,
    responseNote: tr("200 预检通过或配置已保存；结构冲突或版本冲突返回 409"),
    response: `{
  "success": true,
  "data": {
    "workflow_id": 25,
    "config_version": 4,
    "dry_run": true,
    "is_active": true,
    "change": {
      "action": "created",
      "node_type": "roi_draw",
      "node_id": "roi_draw-d4e5f6",
      "fields": ["roi_regions"],
      "connections": []
    },
    "configuration": [
      {
        "name": "${getDateLocale() === 'en-US' ? 'Entrance Zone' : '入口检测区'}",
        "mode": "post_filter",
        "anchor": "bottom_center",
        "polygon": [
          { "x": 0.1, "y": 0.2 },
          { "x": 0.9, "y": 0.2 },
          { "x": 0.9, "y": 0.8 },
          { "x": 0.1, "y": 0.8 }
        ]
      }
    ],
    "message": "${getDateLocale() === 'en-US' ? 'Dry run passed' : '预检通过'}"
  }
}`,
  },
  {
    id: 'batch-configure-workflows',
    method: 'POST',
    path: '/workflows/batch-config',
    summary: tr("批量修改公共参数"),
    description: tr("原子批量修改多个运行编排的已有节点参数：algorithm 支持 confidence（0–1）、interval_seconds（0–60）；alert 支持 trigger_condition、suppression；time_schedule 支持 weekly_schedule。仅修改已有组件，不自动补建节点；任一目标校验失败或版本冲突则整批不写入。"),
    bodyParams: [
      { name: 'workflow_ids', type: 'integer[]', required: true, description: tr("要配置的运行编排 ID 列表（不可重复，不含模板）") },
      { name: 'expected_versions', type: 'object', required: true, description: tr("以 workflow_id 字符串为键的版本号映射，须与 workflow_ids 一一对应") },
      { name: 'targets', type: 'array', required: true, description: tr("目标列表，每项含 workflow_ids、node_id（从配置查询接口获取）、node_type（algorithm / alert / time_schedule）与 changes") },
      { name: 'dry_run', type: 'boolean', defaultValue: 'true', description: tr("true 仅预检不落库；false 原子提交并递增各编排版本") },
    ],
    curl: `curl -X POST ${BASE_URL_PLACEHOLDER}/workflows/batch-config \\
  -H "X-API-Key: ${API_KEY_PLACEHOLDER}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "workflow_ids": [25, 26],
    "expected_versions": { "25": 4, "26": 2 },
    "dry_run": true,
    "targets": [
      {
        "workflow_ids": [25],
        "node_id": "algorithm-001",
        "node_type": "algorithm",
        "changes": { "confidence": 0.7, "interval_seconds": 2 }
      },
      {
        "workflow_ids": [26],
        "node_id": "algorithm-009",
        "node_type": "algorithm",
        "changes": { "confidence": 0.7, "interval_seconds": 2 }
      }
    ]
  }'`,
    responseNote: tr("200 返回预检摘要或提交结果及最新 config_versions；任一失败整批不写入"),
    response: `{
  "success": true,
  "data": {
    "dry_run": true,
    "summary": {
      "workflow_count": 2,
      "active_count": 2,
      "node_change_count": 2
    },
    "changes": [
      {
        "workflow_id": 25,
        "workflow_name": "${getDateLocale() === 'en-US' ? 'East Gate Camera-Person Detection Template' : '东门相机-人员检测模板'}",
        "node_id": "algorithm-001",
        "node_name": "${getDateLocale() === 'en-US' ? 'Person Detection' : '人员检测'}",
        "node_type": "algorithm",
        "fields": ["confidence", "interval_seconds"],
        "is_active": true
      }
    ],
    "config_versions": { "25": 4, "26": 2 },
    "message": "${getDateLocale() === 'en-US' ? 'Dry run passed' : '预检通过'}"
  }
}`,
  },
];

const paramColumns = [
  {
    title: tr("字段"),
    dataIndex: 'name',
    width: 220,
    render: (value: string, record: ParamRow) => (
      <Space size={6}>
        <Text code>{value}</Text>
        {record.required ? <Tag color="red">{tr("必填")}</Tag> : null}
      </Space>
    ),
  },
  { title: tr("类型"), dataIndex: 'type', width: 100 },
  {
    title: tr("默认值"),
    dataIndex: 'defaultValue',
    width: 110,
    render: (value?: string) => value ?? '—',
  },
  { title: tr("说明"), dataIndex: 'description' },
];

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export default function ApiDocsPage() {
  const [downloading, setDownloading] = useState<'spec' | 'guide' | null>(null);

  const handleDownload = async (kind: 'spec' | 'guide') => {
    setDownloading(kind);
    try {
      if (kind === 'spec') {
        const blob = await downloadOpenApiSpec();
        saveBlob(blob, 'video-ba-pipe-openapi.yaml');
      } else {
        const blob = await downloadOpenApiGuide();
        saveBlob(blob, 'video-ba-pipe-api-usage.md');
      }
    } catch (error: any) {
      message.error(trf("下载失败: __VAR0__", [error?.message || tr("未知错误")]));
    } finally {
      setDownloading(null);
    }
  };

  const handleCopy = async (text: string) => {
    const ok = await copyToClipboard(text);
    if (ok) {
      message.success(tr("已复制"));
    } else {
      message.error(tr("复制失败,请手动选择复制"));
    }
  };

  return (
    <div className="api-docs-page">
      <PageHeader
        icon={<ApiOutlined />}
        eyebrow="OPEN INTERFACE"
        title={tr("API 使用说明")}
        subtitle={tr("通过 X-API-Key 访问 /openapi/v1 开放接口,实现视频源与算法编排的自动化集成")}
        count={ENDPOINTS.length}
        countLabel={tr("个接口")}
        extra={(
          <>
            <Button
              icon={<FileTextOutlined />}
              size="large"
              loading={downloading === 'spec'}
              onClick={() => void handleDownload('spec')}
            >
              {tr("下载 OpenAPI 规范")}
            </Button>
            <Button
              type="primary"
              icon={<FileMarkdownOutlined />}
              size="large"
              className="app-primary-button"
              loading={downloading === 'guide'}
              onClick={() => void handleDownload('guide')}
            >
              {tr("下载使用说明")}
            </Button>
          </>
        )}
      />

      <section className="api-docs-card" id="quick-start">
        <h3 className="api-docs-card__title">{tr("快速开始")}</h3>
        <div className="api-docs-grid">
          <div>
            <div className="api-docs-field-label">Base URL</div>
            <Paragraph copyable={{ text: BASE_URL_PLACEHOLDER }} className="api-docs-paragraph">
              <Text code>{BASE_URL_PLACEHOLDER}</Text>
            </Paragraph>
          </div>
          <div>
            <div className="api-docs-field-label">{tr("认证请求头")}</div>
            <Paragraph copyable={{ text: `X-API-Key: ${API_KEY_PLACEHOLDER}` }} className="api-docs-paragraph">
              <Text code>X-API-Key: {API_KEY_PLACEHOLDER}</Text>
            </Paragraph>
          </div>
        </div>
        <div className="api-docs-tip">
          <KeyOutlined />
          <span>
            {tr("API Key 由管理员在「系统设置 → API Key」中生成,完整 Key 仅在生成时展示一次;OpenAPI 规范文件可导入 Postman / Apifox / Swagger Editor 直接调试。")}
          </span>
        </div>
      </section>

      <section className="api-docs-card" id="conventions">
        <h3 className="api-docs-card__title">{tr("通用约定")}</h3>
        <p className="api-docs-text">
          {tr("请求体统一使用")} <Text code>application/json</Text>{tr("。成功响应为")}
          <Text code>{'{ "success": true, "data": ... }'}</Text>{tr(";失败响应为")}
          <Text code>{'{ "success": false, "code": "...", "message": "..." }'}</Text>。
        </p>
        <Table
          rowKey="code"
          size="small"
          pagination={false}
          scroll={{ x: 'max-content' }}
          dataSource={ERROR_CODE_ROWS}
          columns={[
            { title: tr("HTTP 状态码"), dataIndex: 'status', width: 120 },
            {
              title: 'code',
              dataIndex: 'code',
              width: 280,
              render: (value: string) => <Text code>{value}</Text>,
            },
            { title: tr("说明"), dataIndex: 'description' },
          ]}
        />
      </section>

      <section className="api-docs-card" id="flow">
        <h3 className="api-docs-card__title">{tr("典型集成流程")}</h3>
        <div className="api-docs-flow">
          <span className="api-docs-flow__step">{tr("添加视频源")}</span>
          <span className="api-docs-flow__arrow">→</span>
          <span className="api-docs-flow__step">{tr("查询编排模板")}</span>
          <span className="api-docs-flow__arrow">→</span>
          <span className="api-docs-flow__step">{tr("按模板激活编排")}</span>
          <span className="api-docs-flow__arrow">→</span>
          <span className="api-docs-flow__step">{tr("按需配置生效时间 / ROI / 公共参数")}</span>
          <span className="api-docs-flow__arrow">→</span>
          <span className="api-docs-flow__step">{tr("按需更新流地址 / 去激活编排")}</span>
        </div>
      </section>

      {ENDPOINTS.map((endpoint, index) => (
        <section className="api-docs-card" key={endpoint.id} id={endpoint.id}>
          <div className="api-docs-endpoint__header">
            <Tag color={METHOD_COLORS[endpoint.method]} className="api-docs-method-tag">
              {endpoint.method}
            </Tag>
            <Text code className="api-docs-endpoint__path">{endpoint.path}</Text>
            <span className="api-docs-endpoint__summary">
              {index + 1}. {endpoint.summary}
            </span>
          </div>
          {endpoint.description ? (
            <p className="api-docs-text">{endpoint.description}</p>
          ) : null}

          {endpoint.queryParams ? (
            <>
              <div className="api-docs-field-label">{tr("查询参数")}</div>
              <Table
                rowKey="name"
                size="small"
                pagination={false}
                scroll={{ x: 'max-content' }}
                dataSource={endpoint.queryParams}
                columns={paramColumns}
              />
            </>
          ) : null}

          {endpoint.bodyParams ? (
            <>
              <div className="api-docs-field-label">{tr("请求体")}</div>
              <Table
                rowKey="name"
                size="small"
                pagination={false}
                scroll={{ x: 'max-content' }}
                dataSource={endpoint.bodyParams}
                columns={paramColumns}
              />
            </>
          ) : null}

          <div className="api-docs-field-label">
            {tr("请求示例")}
            <Button
              size="small"
              type="text"
              icon={<CopyOutlined />}
              onClick={() => void handleCopy(endpoint.curl)}
            >
              {tr("复制")}
            </Button>
          </div>
          <pre className="api-docs-code">{endpoint.curl}</pre>

          <div className="api-docs-field-label">
            {tr("响应示例")}
            {endpoint.responseNote ? (
              <span className="api-docs-response-note">{endpoint.responseNote}</span>
            ) : null}
          </div>
          <pre className="api-docs-code">{endpoint.response}</pre>
        </section>
      ))}

      <div className="api-docs-footer">
        <DownloadOutlined />
        <span>{tr("完整字段定义与校验规则请以 OpenAPI 规范文件为准,可在页面右上角下载。")}</span>
      </div>
    </div>
  );
}
