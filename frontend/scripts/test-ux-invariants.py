#!/usr/bin/env python3
"""Automated UX Invariant & E2E Flow Regression Suite for Video BA Pipe Frontend.

Runs against the compiled frontend/dist bundle with deterministic mocked APIs
to verify UX invariants, cross-page context continuity, accessibility floor,
and responsive layout integrity.
"""
import functools
import http.server
import json
import re
import socketserver
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

DIST_DIR = Path(__file__).resolve().parents[1] / "dist"

MOCK_FRAME_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' width='640' height='360' viewBox='0 0 640 360'>"
    "<rect width='640' height='360' fill='#102433'/>"
    "<rect x='190' y='88' width='156' height='196' fill='rgba(181,71,67,0.16)' stroke='#e06c65' stroke-width='2.5'/>"
    "<text x='20' y='34' fill='#62d4bb' font-family='monospace' font-size='14'>CAM-01 · 1080P</text>"
    "</svg>"
)

MOCK_VIDEO_SOURCES = [
    {
        "id": 1,
        "name": "北门入口主通道",
        "source_code": "cam_north_gate_01",
        "buffer_name": "shm_cam_north_gate_01",
        "source_url": "rtsp://admin:secretpass@10.0.12.101:554/h264/ch1/main/av_stream",
        "source_type": "rtsp",
        "source_decode_width": 1920,
        "source_decode_height": 1080,
        "source_fps": 15,
        "status": "RUNNING",
        "enabled": True,
        "webrtc_preview_supported": True,
        "license_runtime_allowed": True,
    },
    {
        "id": 3,
        "name": "危化品仓库东侧走廊",
        "source_code": "cam_warehouse_east_03",
        "buffer_name": "shm_cam_warehouse_east_03",
        "source_url": "rtsp://10.0.12.103:554/h264/ch1/main/av_stream",
        "source_type": "rtsp",
        "source_decode_width": 1280,
        "source_decode_height": 720,
        "source_fps": 10,
        "status": "ERROR",
        "enabled": True,
        "webrtc_preview_supported": True,
        "license_runtime_allowed": True,
    },
    {
        "id": 4,
        "name": "西门出入口缓冲通道",
        "source_code": "cam_west_gate_04",
        "buffer_name": "shm_cam_west_gate_04",
        "source_url": "rtsp://10.0.12.104:554/h264/ch1/main/av_stream",
        "source_type": "rtsp",
        "source_decode_width": 1920,
        "source_decode_height": 1080,
        "source_fps": 15,
        "status": "DRAINING",
        "enabled": True,
        "webrtc_preview_supported": True,
        "license_runtime_allowed": True,
    },
    {
        "id": 5,
        "name": "南侧装卸月台备用通道",
        "source_code": "cam_dock_south_05",
        "buffer_name": "shm_cam_dock_south_05",
        "source_url": "rtsp://10.0.12.105:554/h264/ch1/main/av_stream",
        "source_type": "rtsp",
        "source_decode_width": 1920,
        "source_decode_height": 1080,
        "source_fps": 10,
        "status": "STOPPED",
        "enabled": False,
        "webrtc_preview_supported": True,
        "license_runtime_allowed": True,
    },
]

MOCK_WORKFLOWS = [
    {
        "id": 101,
        "name": "安全帽与反光衣标准模板",
        "description": "检测未佩戴安全帽及反光衣",
        "is_template": True,
        "is_active": False,
        "config_version": 1,
        "updated_at": "2026-12-23T14:20:00Z",
        "data_json": json.dumps({"nodes": [], "edges": []}),
        "workflow_data": {"nodes": [], "connections": []},
    },
    {
        "id": 201,
        "name": "北门入口 · 人员入侵与安全帽",
        "description": "实时合规检测编排",
        "is_template": False,
        "is_active": True,
        "config_version": 1,
        "source_template_id": 101,
        "source_template_name": "安全帽与反光衣标准模板",
        "updated_at": "2026-12-24T08:15:00Z",
        "data_json": json.dumps({"nodes": [{"id": "s1", "type": "source", "data": {"dataId": 1}}], "edges": []}),
        "workflow_data": {
            "nodes": [
                {"id": "s1", "type": "source", "name": "北门视频源", "data": {"dataId": 1}},
                {
                    "id": "alg1",
                    "type": "algorithm",
                    "name": "安全帽检测",
                    "dataId": 1,
                    "config": {"confidence": 0.5, "interval_seconds": 1},
                },
                {
                    "id": "ts1",
                    "type": "time_schedule",
                    "name": "工作时段计划",
                    "data": {},
                },
            ],
            "connections": [],
        },
    },
]

MOCK_ALERTS = [
    {
        "id": 9001,
        "task_id": 1,
        "workflow_id": 201,
        "workflow_name": "北门入口 · 人员入侵与安全帽",
        "alert_type": "critical",
        "alert_message": "北门入口主通道检测到 2 名人员未佩戴安全帽",
        "alert_time": "2026-12-24T13:18:22+08:00",
        "detection_count": 6,
        "alert_image": "mock_9001.svg",
        "alert_image_url": "/api/image/frames/mock_9001.svg",
        "alert_video": "mock_9001.mp4",
    },
    {
        "id": 9002,
        "task_id": 3,
        "workflow_id": 201,
        "workflow_name": "北门入口 · 人员入侵与安全帽",
        "alert_type": "detection",
        "alert_message": "东侧走廊电子围栏区域出现人员停留",
        "alert_time": "2026-12-24T12:18:22+08:00",
        "detection_count": 4,
        "alert_image": "mock_9002.svg",
        "alert_image_url": "/api/image/frames/mock_9002.svg",
    },
]


class SPAHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        rel = parsed.path.lstrip("/")
        candidate = DIST_DIR / rel
        if rel and candidate.exists() and candidate.is_file():
            return super().do_GET()
        self.path = "/index.html"
        return super().do_GET()

    def log_message(self, format, *args):
        pass


def start_server():
    handler = functools.partial(SPAHandler, directory=str(DIST_DIR))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def run_suite():
    if not (DIST_DIR / "index.html").exists():
        print(f"ERROR: {DIST_DIR / 'index.html'} not found. Run `npm run build` first.")
        sys.exit(1)

    httpd, port = start_server()
    base_url = f"http://127.0.0.1:{port}"
    put_requests = []
    post_requests = []
    console_errors = []
    console_warnings = []
    failures = []

    def check(name, condition, detail=""):
        if condition:
            print(f"  [PASS] {name}")
        else:
            msg = f"  [FAIL] {name}" + (f" — {detail}" if detail else "")
            print(msg)
            failures.append(msg)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            headless=True,
        )
        context = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda err: console_errors.append(f"pageerror: {err}"))
        def on_console(msg):
            if msg.type == "error":
                console_errors.append(f"console.error: {msg.text}")
            elif msg.type == "warning":
                console_warnings.append(f"console.warning: {msg.text}")

        page.on("console", on_console)

        sources_state = [dict(s) for s in MOCK_VIDEO_SOURCES]
        api_keys_state = []
        script_validate_calls = {"count": 0}
        now_ts = int(time.time())
        day_start_ts = now_ts - (now_ts % 86400)
        mock_flow_events = [
            {
                "event_id": f"evt-{idx:03d}",
                "workflow_id": 201,
                "source_id": 1,
                "node_id": "gate-1",
                "gate_id": "g-north",
                "gate_name": "北门主闸机",
                "direction": "in" if idx % 3 != 0 else "out",
                "occurred_at": day_start_ts + 3600 * 9 + idx * 60,
                "track_id": 100 + idx,
                "has_crop": idx != 0,
                "has_frame": False,
                "visitor_id": f"vis-{idx:03d}",
                "visitor_seq": idx + 1,
                "dedup_status": "matched",
                "dedup_similarity": 0.91,
                "visit_seq": 1 if idx < 30 else 2,
                "visitor_in_count": 1,
            }
            for idx in range(36)
        ]

        def handle_whep(route):
            route.fulfill(
                status=200,
                content_type="application/sdp",
                body="invalid-sdp-payload-for-long-mobile-error-wrapping-verification",
            )

        page.route("**/whep", handle_whep)

        def handle_api(route):
            parsed = urllib.parse.urlparse(route.request.url)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            method = route.request.method

            if path.startswith("/api/image/frames/"):
                route.fulfill(status=200, content_type="image/svg+xml", body=MOCK_FRAME_SVG)
                return

            if path in ("/api/auth/me", "/api/auth/current"):
                body = {"success": True, "user": {"id": 1, "username": "admin", "role": "admin"}}
            elif path == "/api/license/status":
                body = {"tier": "licensed", "license_status": "valid", "limits": {"video_sources": 32, "algorithms": 64}}
            elif path == "/api/system/info":
                body = {"version": "2.4.0", "company_name": "码全科技", "node_id": "node-01", "hostname": "edge-01"}
            elif path == "/api/source-import/providers":
                body = {"providers": [{"type": "hikvision_nvr", "label": "海康 NVR", "description": "海康威视 NVR/IPC 设备"}]}
            elif path.startswith("/api/preview/ensure/") and method == "POST":
                body = {"success": True, "path": "cam_north_gate_01"}
            elif path.startswith("/api/video-sources/") and path.endswith("/health"):
                body = {
                    "source_id": 1,
                    "name": "北门入口主通道",
                    "status": "RUNNING",
                    "enabled": True,
                    "is_healthy": True,
                    "health_state": "healthy",
                    "time_since_last_frame": 0.8,
                    "frame_count": 1200,
                    "consecutive_errors": 0,
                    "probed_at": 1766550000,
                }
            elif path.startswith("/api/image/detection_snapshots/") or path.startswith("/api/image/snapshots/"):
                route.fulfill(status=200, content_type="image/svg+xml", body=MOCK_FRAME_SVG)
                return
            elif path == "/api/scripts/templates":
                body = {
                    "success": True,
                    "templates": [
                        {
                            "name": "YOLO 安全帽检测模板",
                            "path": "detectors/adaptive_yolo_helmet_detector.py",
                            "content": "def process(frame):\n    return []\n",
                        },
                        {
                            "name": "客流密度后处理模板",
                            "path": "postprocessors/crowd_density_aggregator.py",
                            "content": "def postprocess(detections):\n    return detections\n",
                        },
                    ],
                }
            elif path == "/api/scripts/validate" and method == "POST":
                script_validate_calls["count"] += 1
                if script_validate_calls["count"] == 1:
                    body = {
                        "success": True,
                        "validation": {
                            "syntax_valid": True,
                            "has_process": True,
                            "has_init": True,
                            "has_cleanup": False,
                            "has_metadata": True,
                            "is_valid": True,
                        },
                    }
                else:
                    body = {
                        "success": True,
                        "validation": {
                            "syntax_valid": False,
                            "syntax_error": {
                                "line": 12,
                                "message": "SyntaxError: invalid syntax",
                            },
                            "has_process": False,
                            "has_init": False,
                            "has_cleanup": False,
                            "has_metadata": True,
                            "is_valid": False,
                        },
                    }
            elif path.startswith("/api/scripts/") and path.endswith(".py") and method == "GET":
                script_name = path.split("/api/scripts/", 1)[1]
                body = {
                    "success": True,
                    "script": {
                        "name": script_name,
                        "path": script_name,
                        "content": "SCRIPT_METADATA = {'name': 'demo'}\n\ndef process(frame):\n    return []\n",
                    },
                }
            elif path == "/api/models/types":
                body = {"types": ["YOLO"]}
            elif path == "/api/models/frameworks":
                body = {"frameworks": ["PyTorch"]}
            elif path == "/api/models/1/quick-setup":
                body = {
                    "eligible": True,
                    "script": {"name": "通用 YOLO 脚本", "path": "templates/adaptive_yolo_detector.py", "version": "1.0"},
                    "defaults": {"algorithm_name": "head 检测算法", "template_name": "head 告警模板"},
                    "existing": {},
                }
            elif path == "/api/system/api-keys" and method == "GET":
                body = {"success": True, "keys": api_keys_state}
            elif path == "/api/system/api-keys" and method == "POST":
                payload = json.loads(route.request.post_data or "{}")
                created_key = {
                    "id": 9,
                    "name": payload.get("name") or "测试集成密钥",
                    "key_prefix": "vbp_test",
                    "key": "vbp_test_secret_token_value_123456",
                    "enabled": True,
                    "created_at": "2026-12-25T08:00:00Z",
                }
                api_keys_state.append(created_key)
                body = {"success": True, "key": created_key, "message": "API Key 已生成"}
            elif path == "/api/video-sources/files" and method == "GET":
                body = {
                    "success": True,
                    "data": [
                        {
                            "filename": "demo_gate.mp4",
                            "path": "/data/videos/demo_gate.mp4",
                            "size": 2097152,
                        }
                    ],
                }
            elif path == "/api/video-sources/local-devices" and method == "GET":
                body = {
                    "success": True,
                    "devices": [
                        {
                            "path": "/dev/video0",
                            "real_path": "/dev/video0",
                            "by_path": "/dev/v4l/by-path/platform-hdmirx-video-index0",
                            "driver": "rkcif",
                            "card": "HDMI-IN Capture",
                            "interface_type": "HDMI-IN",
                            "is_mplane": True,
                            "width": 1920,
                            "height": 1080,
                            "fps": 30,
                            "supported_pixel_formats": ["nv12", "yuyv"],
                            "dv_timings_supported": True,
                            "signal_locked": True,
                        }
                    ],
                }
            elif path == "/api/stream/detect" and method == "POST":
                payload = json.loads(route.request.post_data or "{}")
                if "oversize" in (payload.get("url") or ""):
                    body = {
                        "success": True,
                        "width": 4096,
                        "height": 2304,
                        "fps": 25,
                        "signal_locked": True,
                    }
                else:
                    body = {
                        "success": True,
                        "width": 1280,
                        "height": 720,
                        "fps": 25,
                        "signal_locked": True,
                    }
                if payload.get("source_type") == "v4l2":
                    body["interface_type"] = "HDMI-IN"
            elif path == "/api/video-sources" and method == "POST":
                payload = json.loads(route.request.post_data or "{}")
                post_requests.append(payload)
                body = {"id": 99, "message": "视频源创建成功"}
            elif path == "/api/video-sources":
                body = sources_state
            elif path.startswith("/api/video-sources/") and method == "PUT":
                sid = int(path.split("/")[-1])
                payload = json.loads(route.request.post_data or "{}")
                put_requests.append((sid, payload))
                for s in sources_state:
                    if s["id"] == sid:
                        if "enabled" in payload:
                            s["enabled"] = payload["enabled"]
                        if "name" in payload:
                            s["name"] = payload["name"]
                body = {"message": "视频源更新成功"}
            elif path == "/api/preview/config":
                body = {"webrtc_enabled": True}
            elif path == "/api/workflows":
                body = MOCK_WORKFLOWS
            elif path.startswith("/api/workflows/capture_frame/"):
                svg_data_uri = "data:image/svg+xml;utf8," + urllib.parse.quote(MOCK_FRAME_SVG)
                body = {"success": True, "image": svg_data_uri, "resolution": "640x360"}
            elif path.startswith("/api/workflows/") and path.endswith("/test") and method == "POST":
                body = {
                    "success": True,
                    "execution_time": 42,
                    "nodes": [
                        {"node_id": "s1", "success": True, "execution_time": 12},
                        {
                            "node_id": "ts1",
                            "skipped": True,
                            "execution_time": 0,
                            "data": {"execution_state": "skipped"},
                        },
                    ],
                }
            elif path.startswith("/api/workflows/") and path.endswith("/debug"):
                body = {"debug_session": None}
            elif path.startswith("/api/workflows/") and method == "PUT":
                body = {"success": True}
            elif path.startswith("/api/workflows/"):
                wf_id = int(path.split("/")[-1])
                matched = next((w for w in MOCK_WORKFLOWS if w["id"] == wf_id), MOCK_WORKFLOWS[0])
                body = matched
            elif path == "/api/algorithms/cascade/preview" and method == "POST":
                svg_data_uri = "data:image/svg+xml;utf8," + urllib.parse.quote(MOCK_FRAME_SVG)
                body = {
                    "detection_count": 1,
                    "result_image": svg_data_uri,
                    "diagnosis": {
                        "state": "unknown",
                        "summary": "部分节点推理异常，结果可能不完整",
                    },
                    "context_evaluations": [
                        {
                            "anchor_record_id": "ctx-1",
                            "state": "unknown",
                            "summary": "主体 1 检测异常",
                            "predicates": [
                                {
                                    "node_id": "pred_1",
                                    "name": "安全帽判定",
                                    "state": "unknown",
                                    "count": 0,
                                    "reason": "前置模型推理失败",
                                }
                            ],
                        }
                    ],
                    "node_previews": [
                        {
                            "node_id": "det_1",
                            "node_name": "主体检测器",
                            "execution_state": "failed",
                            "status": "failed",
                            "input_count": 1,
                            "successful_inferences": 0,
                            "detection_count": 0,
                            "inference_time_ms": 18,
                            "reason": "推理服务返回超时",
                            "errors": ["模型推理超时", "输入通道解码失败"],
                            "image": svg_data_uri,
                        }
                    ],
                }
            elif path == "/api/algorithms":
                body = [
                    {
                        "id": 1,
                        "name": "安全帽检测",
                        "algorithm_type": "script",
                        "script_path": "templates/adaptive_yolo_detector.py",
                        "label_name": "安全帽",
                        "label_color": "#ff4d4f",
                        "interval_seconds": 1,
                        "config_json": "{}",
                    },
                    {
                        "id": 2,
                        "name": "组合安全帽检测",
                        "algorithm_type": "cascade",
                        "label_name": "未戴安全帽",
                        "label_color": "#ff4d4f",
                        "interval_seconds": 1,
                        "config_json": "{}",
                        "cascade_config": {
                            "version": 2,
                            "evaluation": {"scope": "per_anchor", "anchor_node_id": "det_1"},
                            "layout": {
                                "nodes": {
                                    "frame": {"x": 40, "y": 140},
                                    "det_1": {"x": 280, "y": 140},
                                    "pred_1": {"x": 540, "y": 140},
                                    "output": {"x": 800, "y": 140},
                                }
                            },
                            "nodes": [
                                {"id": "frame", "type": "frame", "name": "输入画面", "position": {"x": 40, "y": 140}},
                                {
                                    "id": "det_1",
                                    "type": "detector",
                                    "name": "主体检测器",
                                    "model_id": 1,
                                    "confidence": 0.5,
                                    "position": {"x": 280, "y": 140},
                                },
                                {
                                    "id": "pred_1",
                                    "type": "predicate",
                                    "name": "安全帽判定",
                                    "operator": "exists",
                                    "position": {"x": 540, "y": 140},
                                },
                                {
                                    "id": "output",
                                    "type": "output",
                                    "name": "最终输出",
                                    "label": "未戴安全帽",
                                    "color": "#ff4d4f",
                                    "box_source_node_id": "det_1",
                                    "position": {"x": 800, "y": 140},
                                },
                            ],
                            "edges": [
                                {"id": "e1", "source": "frame", "target": "det_1", "kind": "data"},
                                {"id": "e2", "source": "det_1", "target": "pred_1", "kind": "rule"},
                                {"id": "e3", "source": "pred_1", "target": "output", "kind": "rule"},
                            ],
                        },
                    },
                ]
            elif path == "/api/plugins/modules":
                body = {"modules": [], "capabilities": {"ocr": {"available": False}}}
            elif path.startswith("/api/scripts/config-schema") or path.startswith("/api/script/config-schema"):
                body = {"schema": {}}
            elif path in ("/api/models", "/api/models/"):
                body = {
                    "models": [
                        {
                            "id": 1,
                            "name": "head.pt",
                            "version": "v1.0",
                            "model_type": "YOLO",
                            "framework": "PyTorch",
                            "filename": "head.pt",
                            "file_path": "/models/head.pt",
                            "file_size_mb": 12.5,
                            "input_shape": "640x640",
                            "enabled": True,
                            "usage_count": 0,
                            "download_count": 0,
                            "created_at": "2026-12-24T08:00:00Z",
                            "quick_setup": {"eligible": True},
                        }
                    ],
                    "total": 1,
                }
            elif path == "/api/alerts/today-count":
                body = {
                    "count": 18,
                    "start": "2026-12-23 00:00:00",
                    "end": "2026-12-23 23:59:59",
                }
            elif path == "/api/alert-types":
                body = ["critical", "warning"]
            elif path == "/api/alerts/trend":
                body = {"period": "day", "buckets": [{"start": "2026-12-24T08:00:00Z", "label": "08:00", "count": 4}]}
            elif path == "/api/alerts/channel-stats":
                body = {
                    "period": "day",
                    "start": "2026-12-24 00:00:00",
                    "end": "2026-12-24 23:59:59",
                    "channels": [{"id": 1, "name": "北门入口主通道", "count": 9}],
                }
            elif path == "/api/alerts":
                items = list(MOCK_ALERTS)
                if "task_id" in query:
                    raw_tid = query["task_id"][0]
                    if raw_tid.isdigit():
                        tid = int(raw_tid)
                        items = [a for a in items if a["task_id"] == tid]
                req_page = int(query.get("page", [1])[0])
                req_per_page = int(query.get("per_page", [20])[0])
                start_idx = (req_page - 1) * req_per_page
                paged = items[start_idx : start_idx + req_per_page]
                body = {"data": paged, "pagination": {"page": req_page, "per_page": req_per_page, "total": len(items)}}
            elif path == "/api/alert-exports":
                body = {"data": [], "pagination": {"page": 1, "per_page": 20, "total": 0}}
            elif path == "/api/workflow-test-results":
                body = {"data": [], "pagination": {"page": 1, "per_page": 20, "total": 0}}
            elif path in ("/api/scripts", "/api/scripts/"):
                body = {"scripts": [{"name": "yolo_detector.py", "path": "yolo_detector.py", "algorithm_id": 1, "modified_time": 1766550000}]}
            elif path == "/api/external-apis":
                body = [{"id": 1, "name": "Remote YOLO", "description": "远程推理", "endpoint_url": "https://api.example.com/infer", "method": "POST", "timeout_seconds": 30, "enabled": True, "headers": {}, "request_template": {}, "input_schema": [], "output_schema": [], "output_mapping": {}}]
            elif path in ("/api/reid/models", "/api/reid/model-bundles"):
                body = {"success": True, "bundles": []}
            elif path == "/api/reid/runtime":
                body = {"capabilities": {"available_runtimes": ["onnxruntime"]}, "bundles": []}
            elif path == "/api/reid/catalog":
                body = {"models": []}
            elif path in ("/api/face/galleries", "/api/faces/galleries"):
                body = {"galleries": []}
            elif path in ("/api/face/model-bundles", "/api/faces/models"):
                body = {"bundles": []}
            elif path in ("/api/face/runtime", "/api/faces/runtime"):
                body = {
                    "encryption_ready": True,
                    "bundles": [],
                    "capabilities": {
                        "preferred_backend": "onnxruntime",
                        "available_runtimes": ["onnxruntime"],
                        "onnx_providers": ["CPUExecutionProvider"],
                        "machine": "x86_64",
                        "plugin_errors": [],
                    },
                }
            elif path == "/api/people-flow/workflows":
                body = {
                    "workflows": [
                        {
                            "id": 201,
                            "name": "北门入口 · 双向客流统计",
                            "is_active": True,
                            "source": {"id": 1, "name": "北门入口主通道", "source_code": "cam_north_gate_01"},
                        }
                    ]
                }
            elif path == "/api/people-flow/regions":
                body = {
                    "regions": [{"id": "reg-north", "name": "北门区域", "workflow_ids": [201]}],
                    "version": "1",
                    "configured": True,
                    "can_edit": True,
                }
            elif path == "/api/people-flow/settings":
                body = {
                    "title": "智能客流监测",
                    "can_edit": True,
                    "dedup": {
                        "enabled": True,
                        "model_bundle_id": None,
                        "reid_backend": "auto",
                        "same_camera_threshold": 0.75,
                        "cross_camera_threshold": 0.65,
                        "min_crop_height": 48,
                        "min_cross_camera_seconds": 2.0,
                        "embedding_retention_days": 1,
                    },
                    "dedup_runtime": {
                        "worker_alive": True,
                        "active_bundle_id": 1,
                        "active_bundle_name": "OSNet-AIN x1.0",
                        "active_model_contract": "osnet_ain_x1_0",
                        "active_backend": "onnxruntime",
                        "pending_count": 0,
                        "recomputing_date": None,
                        "last_error": None,
                        "updated_at": now_ts,
                    },
                }
            elif path == "/api/people-flow/summary":
                body = {
                    "day_start": day_start_ts,
                    "end": day_start_ts + 86400,
                    "updated_at": now_ts,
                    "hours": [
                        {"start": day_start_ts + 3600 * 9, "in_count": 40, "out_count": 12},
                    ],
                    "gates": [
                        {
                            "workflow_id": 201,
                            "source_id": 1,
                            "node_id": "gate-1",
                            "gate_id": "g-north",
                            "gate_name": "北门主闸机",
                            "in_count": 40,
                            "out_count": 12,
                            "unique_visitors": 36,
                        }
                    ],
                    "previous": {"in_count": 32, "out_count": 10},
                    "dedup": {
                        "enabled": True,
                        "model_name": "OSNet-AIN x1.0",
                        "unique_visitors": 36,
                        "deduped_in_count": 40,
                        "repeat_entries": 4,
                        "dedup_rate": 0.1,
                        "coverage_rate": 1.0,
                        "pending_count": 0,
                        "low_quality_count": 0,
                        "previous_unique_visitors": 28,
                        "hours": [
                            {"start": day_start_ts + 3600 * 9, "new_visitors": 36, "cumulative_uv": 36},
                        ],
                        "daily_7d": [],
                    },
                }
            elif path == "/api/people-flow/events":
                offset = int(query.get("offset", [0])[0])
                limit = int(query.get("limit", [24])[0])
                sliced = mock_flow_events[offset : offset + limit]
                body = {
                    "day_start": day_start_ts,
                    "end": day_start_ts + 86400,
                    "updated_at": now_ts,
                    "total": len(mock_flow_events),
                    "events": sliced,
                }
            elif path.startswith("/api/people-flow/events/") and (path.endswith("/crop") or path.endswith("/frame")):
                route.fulfill(status=200, content_type="image/svg+xml", body=MOCK_FRAME_SVG)
                return
            elif path == "/api/system/metrics":
                body = {"data": None}
            elif path == "/api/system/video-decode-config":
                body = {"config": {"decode_keyframes_only": False, "analysis_target_fps": None}, "default_analysis_target_fps": 5, "config_source": "environment"}
            elif path == "/api/system/vl-config":
                body = {"config": {"enabled": False, "base_url": "", "model_name": "", "api_key": "", "timeout_seconds": 30}}
            elif path == "/api/system/source-rotation-config":
                body = {"config": {"enabled": False, "batch_size": 20, "dwell_seconds": 30}, "eligible_source_count": 2, "configured_candidate_count": 2}
            elif path == "/api/system/recording-storage-config":
                body = {
                    "config": {"recording_enabled": False, "video_max_gb": 20, "image_max_gb": 10},
                    "usage": {
                        "video_bytes": 0,
                        "image_bytes": 0,
                        "disk_used_percent": 45.2,
                        "disk_free_bytes": 200 * 1024**3,
                        "disk_total_bytes": 500 * 1024**3,
                        "pressure_level": "normal",
                    },
                }
            elif path == "/api/system/ops-notification-config":
                body = {"config": {"enabled": False, "notify_alert_growth": True}}
            elif path == "/api/system/inference-resource-config":
                body = {"config": {"shared_inference_enabled": False, "gpu_scheduling_enabled": False, "rknn_shared_enabled": False}, "capabilities": {}, "status": {"worker_online": False}}
            elif path == "/api/system/face-recognition-config":
                body = {"config": {"enabled": False}}
            elif path == "/api/system/public-media-config":
                body = {"config": {"sign_media_urls": True, "delivery_mode": "url"}, "delivery_stats": {"pending": 0, "processing": 0, "retrying": 0, "failed": 0}}
            elif path == "/api/system/message-queue-config":
                body = {"config": {"enabled": False, "provider": "mqtt"}}
            elif path == "/api/people-flow/display-settings":
                body = {"enabled": False}
            else:
                body = {}

            route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

        page.route("**/api/**", handle_api)

        # Auth bootstrap
        page.goto(f"{base_url}/login", wait_until="domcontentloaded")
        page.evaluate(
            """() => {
              localStorage.setItem('token', 'mock-jwt-token');
              localStorage.setItem('user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }));
              localStorage.setItem('umi_locale', 'zh-CN');
            }"""
        )

        # --- UX Invariant 1: Dashboard Drill-Down & Error Triage ---
        print("\n[Suite 1] Dashboard Drill-Down & Error Triage")
        page.goto(f"{base_url}/dashboard", wait_until="networkidle")
        page.wait_for_timeout(400)
        clickable_cards = page.locator('.dashboard-stat-card[role="button"]').count()
        check("All 4 Dashboard KPI cards are interactive", clickable_cards == 4, f"found {clickable_cards}")
        check("Dashboard has semantic <h1>", page.locator("h1").count() == 1)

        # Keyboard Enter on nested error pill navigates to ERROR filter (not parent card's unfiltered /video-sources)
        page.locator(".dashboard-inline-alert-pill").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(400)
        check("Enter on nested error pill deep-links to /video-sources?status=ERROR", "/video-sources" in page.url and "status=ERROR" in page.url, page.url)
        rows = page.locator(".source-table tbody tr.ant-table-row").count()
        check("Video Sources filtered to 1 ERROR channel via URL", rows == 1, f"rows={rows}")

        # Dashboard Today's Alerts card carries server-provided today bounds & Channel bar carries period bounds
        page.goto(f"{base_url}/dashboard", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator('.dashboard-stat-card[role="button"]', has_text="今日告警").click()
        page.wait_for_timeout(350)
        check(
            "Today's Alerts drill-down uses server calendar-day bounds",
            "time_range=custom" in page.url
            and "2026-12-23" in page.url
            and "start_time=" in page.url
            and "end_time=" in page.url,
            page.url,
        )

        page.goto(f"{base_url}/dashboard", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator(".channel-alert-chart__item.is-clickable").first.click()
        page.wait_for_timeout(350)
        check("Channel alert bar carries task_id and period bounds", "task_id=1" in page.url and "start_time=" in page.url and "end_time=" in page.url, page.url)

        # --- UX Invariant 2: Video Sources Honest Switch, Credential Safety & Safeguard ---
        print("\n[Suite 2] Video Sources Controls, Credential Safety, Honest Switch & Safeguard")
        page.goto(f"{base_url}/video-sources?status=ERROR", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Filtered Video Sources shows 1 ERROR channel", page.locator(".source-table tbody tr.ant-table-row").count() == 1)
        # Clicking same-route Header link resets filters
        page.locator('.site-nav a[href="/video-sources"]').click()
        page.wait_for_timeout(350)
        check("Same-route Header click resets Video Sources URL filters", "status=" not in page.url and page.locator(".source-table tbody tr.ant-table-row").count() == 4, page.url)
        check("No emoji icons in Video Sources page", "⚡" not in (page.inner_text("main") or ""))
        check("SwitchBadge uses valid HTML (no <div> inside <button>)", page.locator('button[role="switch"] div').count() == 0)

        # Hovering channel metadata tooltip must NOT expose raw RTSP credentials
        page.locator(".source-table .name-code").first.hover()
        page.wait_for_timeout(650)
        tooltip_texts = " ".join(page.locator(".ant-tooltip-inner").all_inner_texts())
        check("Source metadata tooltip does not expose stream credentials", "secretpass" not in tooltip_texts and "rtsp://" not in tooltip_texts.lower(), tooltip_texts)

        # Pasting an authenticated RTSP URL must NOT leak credentials into browser URL
        search_input = page.locator('.video-sources-toolbar__search input')
        search_input.fill("rtsp://admin:supersecret@10.0.12.101:554/h264")
        page.wait_for_timeout(250)
        check("Authenticated RTSP search does not leak credentials into URL", "supersecret" not in page.url and "rtsp" not in page.url.lower(), page.url)
        search_input.fill("")
        page.wait_for_timeout(200)

        # Disabling RUNNING source opens confirmation modal
        page.locator('button[role="switch"][aria-label*="北门入口主通道"]').click()
        page.wait_for_timeout(300)
        confirm_visible = page.locator(".ant-modal-content", has_text="停用视频源").is_visible()
        check("Disabling RUNNING video source triggers confirmation dialog", confirm_visible)
        page.locator(".ant-modal-confirm-btns button.ant-btn-default").first.click()
        page.wait_for_timeout(200)

        # Disabling DRAINING source ALSO opens confirmation modal
        page.locator('button[role="switch"][aria-label*="西门出入口缓冲通道"]').click()
        page.wait_for_timeout(300)
        draining_confirm = page.locator(".ant-modal-content", has_text="停用视频源").is_visible()
        check("Disabling DRAINING video source triggers confirmation dialog", draining_confirm)
        page.locator(".ant-modal-confirm-btns button.ant-btn-default").first.click()
        page.wait_for_timeout(200)

        # Enabling STOPPED/disabled source updates directly via PUT
        page.locator('button[role="switch"][aria-label*="南侧装卸月台备用通道"]').click()
        page.wait_for_timeout(350)
        check("Enabling disabled source fires PUT with enabled=true", any(sid == 5 and payload.get("enabled") is True for sid, payload in put_requests), str(put_requests))

        # --- UX Invariant 3: Workflows Runtime-First & Test Results Reachability ---
        print("\n[Suite 3] Workflows Runtime-First & Test Results Reachability")
        # Malformed workflow URL params fall back safely instead of hiding all workflows
        page.goto(f"{base_url}/workflows?source=bogus&origin=bad&status=weird", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Malformed workflow URL filters fall back cleanly to show runtime workflows", page.locator(".workflow-runtime-table tbody tr.ant-table-row").count() == 1)

        page.goto(f"{base_url}/workflows", wait_until="networkidle")
        page.wait_for_timeout(400)
        solid_btns = page.locator("main button.app-button--solid").count()
        check("Workflows has strictly 1 solid primary button", solid_btns == 1, f"found {solid_btns}")
        runtime_selected = page.locator('button[role="tab"]', has_text="运行编排").get_attribute("aria-selected")
        check("Runtime Workflows tab is active by default", runtime_selected == "true")
        page.locator('button[role="tab"]', has_text="编排模板").click()
        page.wait_for_timeout(250)
        check("Switching to Templates syncs ?view=templates", "view=templates" in page.url, page.url)

        page.locator("header.page-header button", has_text="测试结果").click()
        page.wait_for_timeout(350)
        check("Test Results reachable from Workflows header with return query", "/workflow-test-results" in page.url and "from=" in page.url, page.url)
        wf_nav_active = page.locator('.site-nav a[href="/workflows"].active').count()
        check("Header keeps '算法编排' active on /workflow-test-results", wf_nav_active == 1)
        page.locator("header.page-header button", has_text="返回算法编排").click()
        page.wait_for_timeout(300)
        check("Back button restores /workflows?view=templates", "/workflows" in page.url and "view=templates" in page.url, page.url)

        # Opening Template Editor preserves ?view=templates on return
        page.locator(".workflow-template-table tbody tr.ant-table-row").first.locator("button[aria-label*='更多模板操作']").click()
        page.wait_for_timeout(200)
        page.locator(".ant-dropdown-menu-item", has_text="编辑模板结构").click()
        page.wait_for_timeout(450)
        check("Workflow editor URL carries return query from templates tab", "/workflows/editor/101" in page.url and "from=" in page.url, page.url)
        page.locator(".editor-header button", has_text="返回").click()
        page.wait_for_timeout(350)
        check("Workflow editor back button restores /workflows?view=templates", "/workflows" in page.url and "view=templates" in page.url, page.url)

        # --- UX Invariant 4: Alerts URL Continuity, View Switch & Keyboard Navigation ---
        print("\n[Suite 4] Alerts URL Continuity, Custom Time, List View & Keyboard Triage")
        page.goto(f"{base_url}/alerts?task_id=1&view=list&per_page=100&time_range=custom&start_time=2026-12-24T00%3A00%3A00.000Z&end_time=2026-12-24T23%3A59%3A59.000Z", wait_until="networkidle")
        page.wait_for_timeout(400)
        check("Deep-link /alerts?...&view=list renders table view", page.locator(".alerts-table-container table").is_visible())
        check("Deep-link task_id=1 filters to 1 alert", page.locator(".alerts-table-container tbody tr.ant-table-row").count() == 1)
        check("Custom RangePicker is rendered and populated from URL", page.locator(".ant-picker-range input").first.input_value().startswith("2026-12-24"))

        page.locator("header.page-header button", has_text="导出管理").click()
        page.wait_for_timeout(300)
        check("Exports route carries return query", "/alerts/exports" in page.url and "from=" in page.url, page.url)
        page.locator("header.page-header button", has_text="返回告警记录").click()
        page.wait_for_timeout(350)
        check("Returning from Exports restores task_id, view, per_page, and custom time range", all(k in page.url for k in ["task_id=1", "view=list", "per_page=100", "time_range=custom", "start_time=", "end_time="]), page.url)

        # Custom unrecognized alert type preserves raw label in list view
        page.goto(f"{base_url}/alerts?view=list", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Custom alert type 'detection' preserves label in list view", page.locator(".alerts-table-container", has_text="detection").count() == 1)

        # Same-route Header click resets active alert filters
        page.goto(f"{base_url}/alerts?task_id=1", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Filtered alerts shows 1 record before header click", page.locator(".alert-record-card").count() == 1)
        page.locator('.site-nav a[href="/alerts"]').click()
        page.wait_for_timeout(350)
        check("Same-route Header click resets Alerts URL filters and shows all 2 records", "task_id=" not in page.url and page.locator(".alert-record-card").count() == 2, page.url)

        # Invalid filter IDs and invalid/out-of-range page params are sanitized and clamped
        page.goto(f"{base_url}/alerts?task_id=1x&workflow_id=abc&page=1.5", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Invalid alert IDs and fractional page are stripped from URL", "task_id=" not in page.url and "workflow_id=" not in page.url and "page=" not in page.url, page.url)

        page.goto(f"{base_url}/alerts?page=9", wait_until="networkidle")
        page.wait_for_timeout(400)
        check("Out-of-range alert ?page=9 clamps back to page 1 with records visible", "page=9" not in page.url and page.locator(".alert-record-card").count() == 2, page.url)

        # Keyboard arrow navigation in AlertDetailModal (respects modifiers and interactive controls)
        page.goto(f"{base_url}/alerts", wait_until="networkidle")
        page.wait_for_timeout(400)
        page.locator(".alert-record-card").first.click()
        page.wait_for_timeout(300)
        pos1 = page.locator(".alertDetailModal__position").inner_text().strip()
        page.keyboard.press("Alt+ArrowRight")
        page.wait_for_timeout(150)
        pos_alt = page.locator(".alertDetailModal__position").inner_text().strip()
        check("AlertDetailModal ignores modified Alt+ArrowRight shortcut", pos_alt == pos1, f"{pos1} -> {pos_alt}")
        # Focus a button inside modal and ensure ArrowRight does not hijack interactive control
        page.locator(".ant-modal-close").focus()
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(150)
        pos_btn = page.locator(".alertDetailModal__position").inner_text().strip()
        check("AlertDetailModal ignores ArrowRight when interactive control is focused", pos_btn == pos1, f"{pos1} -> {pos_btn}")
        # Move focus back to modal body so unmodified ArrowRight navigates
        page.locator(".alertDetailModal__position").click()
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(200)
        pos2 = page.locator(".alertDetailModal__position").inner_text().strip()
        check("AlertDetailModal supports unmodified ArrowRight navigation", pos1 == "1 / 2" and pos2 == "2 / 2", f"{pos1} -> {pos2}")
        page.keyboard.press("Escape")

        # --- UX Invariant 5: Algorithm Wizard Nav State, Mode Reset & Sticky Bottom Footer ---
        print("\n[Suite 5] Algorithm Wizard Nav State, Mode Reset & Ergonomics")
        page.goto(f"{base_url}/algorithms/wizard?edit=1", wait_until="networkidle")
        page.wait_for_timeout(450)
        check("Wizard opens in edit mode for ?edit=1", "编辑算法" in page.locator(".page-header h1").inner_text())
        # Navigate from edit mode to creation wizard via Header dropdown without full reload
        page.locator(".site-nav button.nav-link", has_text="算法管理").hover()
        page.wait_for_timeout(250)
        page.locator('.ant-dropdown a[href="/algorithms/wizard"]').click()
        page.wait_for_timeout(450)
        check("Navigating to /algorithms/wizard from edit mode resets wizard to Create mode", "edit=" not in page.url and "编辑算法" not in page.locator(".page-header h1").inner_text(), page.url)
        algo_nav_active = page.locator(".site-nav button.nav-link.active").count()
        check("Header keeps '算法管理' active on /algorithms/wizard", algo_nav_active == 1)
        check("Algorithm Wizard uses PageHeader with <h1>", page.locator(".page-header h1").count() == 1)
        footer_after_body = page.evaluate(
            """() => {
              const body = document.querySelector('.wizard-body');
              const footer = document.querySelector('.wizard-footer');
              return Boolean(body && footer && (body.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING));
            }"""
        )
        check("Wizard action bar (.wizard-footer) appears AFTER form body", footer_after_body)

        # --- UX Invariant 6: System Settings Categorized Workspace & Dirty Guard ---
        print("\n[Suite 6] System Settings Categorized Workspace, Value-Based Dirty Guard & SPA Blocker")
        page.goto(f"{base_url}/system-settings", wait_until="networkidle")
        page.wait_for_timeout(450)
        groups = page.locator(".settings-nav-group").count()
        check("System Settings organizes 12 tabs into 4 domain groups", groups == 4, f"groups={groups}")
        check("Untouched System Settings does NOT show unsaved badge", page.locator(".system-settings-unsaved-badge").count() == 0)
        page.locator(".settings-nav-item", has_text="视频解码").click()
        page.wait_for_timeout(250)
        check("Selecting a setting updates ?tab=videoDecode", "tab=videoDecode" in page.url, page.url)
        switch_el = page.locator(".ant-tabs-tabpane-active .ant-switch").first
        switch_el.click()
        page.wait_for_timeout(200)
        check("Editing settings reveals unsaved-changes indicator", page.locator(".system-settings-unsaved-badge").is_visible())
        switch_el.click()
        page.wait_for_timeout(200)
        check("Reverting edit clears unsaved-changes indicator", page.locator(".system-settings-unsaved-badge").count() == 0)
        switch_el.click()
        page.wait_for_timeout(200)
        # In-app SPA navigation guard triggers when clicking Dashboard while dirty
        page.locator('.site-nav a[href="/dashboard"]').click()
        page.wait_for_timeout(300)
        check("In-app SPA navigation prompts when settings are dirty", page.locator(".ant-modal-content", has_text="放弃未保存的配置").is_visible())
        # Confirming leave navigates to /dashboard
        page.locator(".ant-modal-confirm-btns button.ant-btn-primary").first.click()
        page.wait_for_timeout(300)
        check("Confirming leave navigates to /dashboard", "/dashboard" in page.url, page.url)

        # Same-path browser Back while dirty should NOT bounce or open confirm, and blocker should re-arm
        page.goto(f"{base_url}/system-settings?tab=inference", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator(".site-user").hover()
        page.wait_for_timeout(200)
        page.locator('.ant-dropdown a[href="/system-settings"]').click()
        page.wait_for_timeout(350)
        page.locator(".settings-nav-item", has_text="视频解码").click()
        page.wait_for_timeout(250)
        page.locator(".ant-tabs-tabpane-active .ant-switch").first.click()
        page.wait_for_timeout(200)
        check("Settings marked dirty before same-path Back & logout checks", page.locator(".system-settings-unsaved-badge").is_visible())
        page.go_back()
        page.wait_for_timeout(450)
        check("Same-path browser Back while dirty completes without blocking or bouncing", "/system-settings" in page.url and "tab=inference" in page.url and page.locator(".ant-modal-content", has_text="放弃未保存的配置").count() == 0, page.url)
        # Blocker must still be armed after same-path Back
        page.locator('.site-nav a[href="/dashboard"]').click()
        page.wait_for_timeout(300)
        check("SPA blocker re-arms after same-path Back completes", page.locator(".ant-modal-content", has_text="放弃未保存的配置").is_visible())
        page.locator(".ant-modal-confirm-btns button.ant-btn-default").first.click()
        page.wait_for_timeout(250)

        # Auth logout from dirty settings must NOT be blocked
        page.locator(".site-user").hover()
        page.wait_for_timeout(250)
        page.locator(".ant-dropdown-menu-item", has_text="退出登录").click()
        page.wait_for_timeout(350)
        check("Logout from dirty settings proceeds directly to /login without blocking", "/login" in page.url and page.locator(".ant-modal-content", has_text="放弃未保存的配置").count() == 0, page.url)
        # Re-authenticate for remaining checks
        page.evaluate(
            """() => {
              localStorage.setItem('token', 'mock-jwt-token');
              localStorage.setItem('user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }));
            }"""
        )

        # --- UX Invariant 7: Secondary Pages Migration (Face, ReID, Scripts, External APIs, People Flow) ---
        print("\n[Suite 7] Secondary Pages Migration & Standardized Primitives")
        page.goto(f"{base_url}/scripts", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Scripts has AppToolbar & single primary button", page.locator(".app-toolbar").count() == 1 and page.locator("main button.app-button--solid").count() == 1)
        check("Scripts replaces silent upload with explicit 覆盖上传 action", page.locator("button", has_text="覆盖上传").count() == 1)

        page.goto(f"{base_url}/external-apis", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("External APIs has AppToolbar & StatusBadge", page.locator(".app-toolbar").count() == 1 and page.locator(".status-badge").count() >= 1)
        page.locator("header.page-header button", has_text="新建 API").click()
        page.wait_for_timeout(300)
        check("External APIs modal provides inline JSON format & validation toolbar", page.locator(".external-api-json-toolbar").is_visible())
        page.keyboard.press("Escape")

        page.goto(f"{base_url}/reid-models", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("ReID Models shows AppToolbar & AppEmptyState when empty", page.locator(".app-toolbar").count() == 1 and page.locator(".app-empty-state").count() == 1)

        page.goto(f"{base_url}/face-galleries", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("Face Galleries uses accurate wizard CTA label", page.locator("button", has_text="配置人脸识别算法").count() == 1)
        page.locator('.ant-tabs-tab', has_text="人员与名单").click()
        page.wait_for_timeout(250)
        check("Face Galleries uses AppEmptyState instead of raw AntD Empty", page.locator(".app-empty-state").count() >= 1)

        page.goto(f"{base_url}/people-flow", wait_until="networkidle")
        page.wait_for_timeout(350)
        check("People Flow standalone header provides return-to-console link & LanguageSwitch", page.locator(".people-flow__console-link").is_visible() and page.locator(".people-flow__language-switch").is_visible())

        # --- UX Invariant 8: Responsive & Zero Console Error Floor ---
        print("\n[Suite 8] Responsive Overflow & Console Error Check")
        for vp_w, vp_h in [(1440, 900), (1024, 768), (768, 1024), (390, 844)]:
            page.set_viewport_size({"width": vp_w, "height": vp_h})
            for route_path in ["/dashboard", "/video-sources", "/workflows", "/alerts", "/system-settings"]:
                page.goto(f"{base_url}{route_path}", wait_until="networkidle")
                page.wait_for_timeout(250)
                overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
                check(f"No horizontal overflow on {route_path} @ {vp_w}px", not overflow)

        # --- UX Invariant 9: Standardized Modals & Drawers Regression ---
        print("\n[Suite 9] Standardized Modals & Drawers Shell, Geometry, Controls & 4-Viewport Checks")

        def verify_modal_shell(label, expect_primary_right=False, expect_footer=False):
            modal = page.locator(".ant-modal-wrap:visible .app-modal").last
            check(f"{label} renders inside .app-modal shell", modal.is_visible())
            has_signal = modal.locator(".app-modal__signal").count() >= 1
            check(f"{label} displays standard .app-modal__signal bar", has_signal)
            bad_legacy = page.evaluate(
                """() => ({
                  customClose: document.querySelectorAll('.preview-close-btn, .wr-close-btn, .df-close-btn').length,
                  customSpinner: document.querySelectorAll('.loading-spinner, .wr-spinner').length,
                  customHero: document.querySelectorAll('.import-hero').length,
                  customDedupDot: document.querySelectorAll('.people-flow__dedup-dot').length,
                  customCapturePill: document.querySelectorAll('.people-flow__capture-pill, .people-flow__capture-badge, .people-flow__capture-visitor, .people-flow__capture-placeholder, .people-flow__timeline-dir').length,
                  customAlertPill: document.querySelectorAll('.alertDetail__typePill, .alertDetail__workflowPill').length,
                  customAlertVideoFallback: document.querySelectorAll('.alertDetail__videoFallback').length,
                  nodeSkippedBadge: document.querySelectorAll('.node-skipped-badge').length,
                })"""
            )
            check(
                f"{label} has no legacy close/spinner/hero/pill/fallback elements",
                all(v == 0 for v in bad_legacy.values()),
                str(bad_legacy),
            )
            metrics = page.evaluate(
                """() => {
                  const wraps = Array.from(document.querySelectorAll('.ant-modal-wrap')).filter(
                    el => getComputedStyle(el).display !== 'none'
                  );
                  const wrap = wraps[wraps.length - 1];
                  if (!wrap) return { found: false };
                  const content = wrap.querySelector('.ant-modal-content');
                  const header = wrap.querySelector('.ant-modal-header');
                  const body = wrap.querySelector('.ant-modal-body');
                  const footer = wrap.querySelector('.ant-modal-footer');
                  const vw = window.innerWidth;
                  const vh = window.innerHeight;
                  const contentRect = content ? content.getBoundingClientRect() : null;
                  const headerRect = header ? header.getBoundingClientRect() : null;
                  const footerRect = footer ? footer.getBoundingClientRect() : null;
                  const docOverflow = document.documentElement.scrollWidth > vw + 2;
                  const bodyOverflowX = body ? (body.scrollWidth > body.clientWidth + 2) : false;
                  const contentInViewport = Boolean(
                    contentRect &&
                    contentRect.left >= -2 &&
                    contentRect.right <= vw + 2 &&
                    contentRect.top >= -2 &&
                    contentRect.bottom <= vh + 2
                  );
                  const headerVisible = Boolean(
                    headerRect &&
                    headerRect.height > 0 &&
                    contentRect &&
                    headerRect.top >= contentRect.top - 2 &&
                    headerRect.bottom <= contentRect.bottom + 2 &&
                    headerRect.bottom <= vh + 2
                  );
                  const footerPresent = Boolean(footer && footerRect && footerRect.height > 0);
                  const footerNotClipped = !footerPresent || Boolean(
                    contentRect &&
                    footerRect.top >= (headerRect ? headerRect.bottom - 2 : contentRect.top - 2) &&
                    footerRect.bottom <= contentRect.bottom + 2 &&
                    footerRect.bottom <= vh + 2
                  );
                  let footerButtonsOk = true;
                  let primaryRight = true;
                  if (footerPresent) {
                    const btns = Array.from(footer.querySelectorAll('button')).filter(
                      b => b.offsetParent !== null
                    );
                    for (const b of btns) {
                      const r = b.getBoundingClientRect();
                      if (
                        r.width <= 0 ||
                        r.height <= 0 ||
                        r.top < footerRect.top - 2 ||
                        r.bottom > footerRect.bottom + 2 ||
                        r.left < footerRect.left - 2 ||
                        r.right > footerRect.right + 2 ||
                        r.bottom > vh + 2
                      ) {
                        footerButtonsOk = false;
                      }
                    }
                    if (btns.length >= 2) {
                      const primaryIdx = btns.findIndex(
                        b => b.classList.contains('ant-btn-primary') || b.classList.contains('app-button--solid')
                      );
                      primaryRight = primaryIdx === -1 || primaryIdx === btns.length - 1;
                    }
                  }
                  return {
                    found: true,
                    docOverflow,
                    bodyOverflowX,
                    contentInViewport,
                    headerVisible,
                    footerPresent,
                    footerNotClipped,
                    footerButtonsOk,
                    primaryRight,
                    vw,
                    vh,
                    contentRect: contentRect ? { top: Math.round(contentRect.top), bottom: Math.round(contentRect.bottom), left: Math.round(contentRect.left), right: Math.round(contentRect.right) } : null,
                    footerRect: footerRect ? { top: Math.round(footerRect.top), bottom: Math.round(footerRect.bottom) } : null,
                    bodyScroll: body ? { sw: body.scrollWidth, cw: body.clientWidth } : null,
                  };
                }"""
            )
            check(f"{label} causes no document horizontal overflow", metrics.get("found") and not metrics.get("docOverflow"), str(metrics))
            check(f"{label} body has no internal horizontal overflow", metrics.get("found") and not metrics.get("bodyOverflowX"), str(metrics.get("bodyScroll")))
            check(f"{label} stays within viewport bounds with visible header", metrics.get("contentInViewport") and metrics.get("headerVisible"), str(metrics))
            if expect_footer:
                check(f"{label} renders visible unclipped footer", metrics.get("footerPresent") and metrics.get("footerNotClipped"), str(metrics))
            else:
                check(f"{label} footer (if present) is unclipped", metrics.get("footerNotClipped"), str(metrics))
            check(f"{label} footer buttons are fully visible and unclipped", metrics.get("footerButtonsOk"), str(metrics))
            if expect_primary_right:
                check(f"{label} places primary CTA on the right of footer", metrics.get("primaryRight"), str(metrics))

        def verify_drawer_shell(label, expect_footer=True):
            drawer = page.locator(".ant-drawer-open .app-drawer").last
            check(f"{label} renders inside .app-drawer shell", drawer.is_visible())
            check(f"{label} displays standard .app-drawer__signal bar", drawer.locator(".app-drawer__signal").count() >= 1)
            metrics = page.evaluate(
                """() => {
                  const drawers = Array.from(document.querySelectorAll('.ant-drawer-open .app-drawer'));
                  const content = drawers[drawers.length - 1];
                  if (!content) return { found: false };
                  const header = content.querySelector('.ant-drawer-header');
                  const body = content.querySelector('.ant-drawer-body');
                  const footer = content.querySelector('.ant-drawer-footer');
                  const vw = window.innerWidth;
                  const vh = window.innerHeight;
                  const contentRect = content.getBoundingClientRect();
                  const headerRect = header ? header.getBoundingClientRect() : null;
                  const footerRect = footer ? footer.getBoundingClientRect() : null;
                  const docOverflow = document.documentElement.scrollWidth > vw + 2;
                  const bodyOverflowX = body ? (body.scrollWidth > body.clientWidth + 2) : false;
                  const contentInViewport = (
                    contentRect.left >= -2 &&
                    contentRect.right <= vw + 2 &&
                    contentRect.top >= -2 &&
                    contentRect.bottom <= vh + 2
                  );
                  const headerVisible = Boolean(
                    headerRect && headerRect.height > 0 && headerRect.bottom <= vh + 2
                  );
                  const footerPresent = Boolean(footer && footerRect && footerRect.height > 0);
                  const footerNotClipped = !footerPresent || (
                    footerRect.bottom <= contentRect.bottom + 2 && footerRect.bottom <= vh + 2
                  );
                  let footerButtonsOk = true;
                  if (footerPresent) {
                    const btns = Array.from(footer.querySelectorAll('button')).filter(b => b.offsetParent !== null);
                    for (const b of btns) {
                      const r = b.getBoundingClientRect();
                      if (r.bottom > footerRect.bottom + 2 || r.bottom > vh + 2 || r.right > footerRect.right + 2) {
                        footerButtonsOk = false;
                      }
                    }
                  }
                  return {
                    found: true,
                    docOverflow,
                    bodyOverflowX,
                    contentInViewport,
                    headerVisible,
                    footerPresent,
                    footerNotClipped,
                    footerButtonsOk,
                    bodyScroll: body ? { sw: body.scrollWidth, cw: body.clientWidth } : null,
                  };
                }"""
            )
            check(f"{label} causes no document horizontal overflow", metrics.get("found") and not metrics.get("docOverflow"), str(metrics))
            check(f"{label} body has no internal horizontal overflow", metrics.get("found") and not metrics.get("bodyOverflowX"), str(metrics.get("bodyScroll")))
            check(f"{label} stays within viewport bounds with visible header", metrics.get("contentInViewport") and metrics.get("headerVisible"), str(metrics))
            if expect_footer:
                check(f"{label} renders visible unclipped footer & buttons", metrics.get("footerPresent") and metrics.get("footerNotClipped") and metrics.get("footerButtonsOk"), str(metrics))

        def close_modal():
            wraps = page.locator(".ant-modal-wrap:visible")
            before = wraps.count()
            if before > 0:
                wait_closed_js = (
                    "(expected) => Array.from(document.querySelectorAll('.ant-modal-wrap'))"
                    ".filter(el => getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().height > 0)"
                    ".length <= expected"
                )
                if before > 1:
                    wraps.last.locator(".ant-modal-close").first.click()
                    page.wait_for_function(wait_closed_js, arg=before - 1, timeout=3000)
                else:
                    page.keyboard.press("Escape")
                    try:
                        page.wait_for_function(wait_closed_js, arg=0, timeout=1500)
                    except Exception:
                        wraps.last.locator(".ant-modal-close").first.click()
                        page.wait_for_function(wait_closed_js, arg=0, timeout=3000)

        def close_drawer():
            drawers = page.locator(".ant-drawer-open")
            if drawers.count() > 0:
                target = drawers.last
                page.keyboard.press("Escape")
                try:
                    target.wait_for(state="hidden", timeout=1500)
                except Exception:
                    target.locator(".ant-drawer-close").first.click()
                    target.wait_for(state="hidden", timeout=3000)

        page.set_viewport_size({"width": 1440, "height": 900})

        # 9.1 Video Sources modals (Add, Import, ONVIF, Health, Detection Frame, WebRTC Live Preview)
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(350)
        verify_modal_shell("SourceForm modal", expect_primary_right=True, expect_footer=True)
        disabled_btn_styles = page.evaluate(
            """() => {
              const footer = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .app-modal .ant-modal-footer');
              if (!footer) return { found: false };
              const btns = Array.from(footer.querySelectorAll('button'));
              const cancelBtn = btns.find(b => b.classList.contains('app-button--outline'));
              const okBtn = btns.find(b => b.classList.contains('app-button--solid'));
              if (!cancelBtn || !okBtn) return { found: false };
              const enabledOkBg = getComputedStyle(okBtn).backgroundColor;
              const enabledCancelBg = getComputedStyle(cancelBtn).backgroundColor;
              const prevOkTransition = okBtn.style.transition;
              const prevCancelTransition = cancelBtn.style.transition;
              okBtn.style.transition = 'none';
              cancelBtn.style.transition = 'none';
              void okBtn.offsetWidth;
              okBtn.disabled = true;
              cancelBtn.disabled = true;
              const disabledOk = getComputedStyle(okBtn);
              const disabledCancel = getComputedStyle(cancelBtn);
              const result = {
                found: true,
                enabledOkBg,
                enabledCancelBg,
                disabledOkBg: disabledOk.backgroundColor,
                disabledOkColor: disabledOk.color,
                disabledOkBorder: disabledOk.borderColor,
                disabledCancelBg: disabledCancel.backgroundColor,
                disabledCancelColor: disabledCancel.color,
                disabledCancelBorder: disabledCancel.borderColor,
              };
              okBtn.disabled = false;
              cancelBtn.disabled = false;
              okBtn.style.transition = prevOkTransition;
              cancelBtn.style.transition = prevCancelTransition;
              return result;
            }"""
        )
        check(
            "AppModal default OK & Cancel buttons apply disabled surface/text styling when disabled",
            disabled_btn_styles.get("found")
            and disabled_btn_styles.get("disabledOkBg") == "rgb(242, 243, 245)"
            and disabled_btn_styles.get("disabledOkColor") == "rgb(154, 161, 171)"
            and disabled_btn_styles.get("disabledCancelBg") == "rgb(242, 243, 245)"
            and disabled_btn_styles.get("disabledCancelColor") == "rgb(154, 161, 171)"
            and disabled_btn_styles.get("disabledOkBg") != disabled_btn_styles.get("enabledOkBg"),
            str(disabled_btn_styles),
        )

        # AC1: 2-column basic info grid & compact schedule row without runtime StatusBadge in Create mode
        basic_grid_metrics = page.evaluate(
            """() => {
              const code = document.querySelector('.source-form-modal #source_code');
              const name = document.querySelector('.source-form-modal #name');
              if (!code || !name) return { found: false };
              const cr = code.getBoundingClientRect();
              const nr = name.getBoundingClientRect();
              return {
                found: true,
                topDiff: Math.abs(cr.top - nr.top),
                sideBySide: cr.right < nr.left,
                codeRect: { top: Math.round(cr.top), left: Math.round(cr.left), right: Math.round(cr.right) },
                nameRect: { top: Math.round(nr.top), left: Math.round(nr.left), right: Math.round(nr.right) },
              };
            }"""
        )
        check(
            "SourceForm renders source_code and name side-by-side in 2-column grid @ 1440px",
            basic_grid_metrics.get("found")
            and basic_grid_metrics.get("topDiff", 999) <= 4
            and basic_grid_metrics.get("sideBySide"),
            str(basic_grid_metrics),
        )
        check(
            "SourceForm Create mode omits runtime StatusBadge in compact schedule row",
            page.locator(".source-form-modal .source-schedule-row .status-badge").count() == 0,
        )

        # AC2: Advanced panel collapsed by default, monospace summary, keyboard Enter & Space toggle
        adv_header = page.locator(".source-form-modal .source-advanced-collapse .ant-collapse-header")
        adv_summary = page.locator(".source-form-modal .source-advanced-summary")
        decode_width_input = page.locator(".source-form-modal #source_decode_width")
        decode_height_input = page.locator(".source-form-modal #source_decode_height")
        keyframes_item = page.locator(".source-form-modal .source-advanced-body .ant-form-item", has_text="仅解码关键帧")

        default_summary_text = adv_summary.inner_text().strip()
        check(
            "SourceForm advanced panel is collapsed by default and hides decode width input",
            adv_header.get_attribute("aria-expanded") == "false" and not decode_width_input.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, width_visible={decode_width_input.is_visible()}",
        )
        check(
            "SourceForm advanced summary displays default 640 / 360 / 5fps",
            all(tok in default_summary_text for tok in ("640", "360", "5fps")),
            default_summary_text,
        )

        adv_header.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(250)
        check(
            "SourceForm advanced panel expands via keyboard Enter and reveals decode & keyframe controls",
            adv_header.get_attribute("aria-expanded") == "true"
            and decode_width_input.is_visible()
            and decode_height_input.is_visible()
            and keyframes_item.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )

        adv_header.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(250)
        check(
            "SourceForm advanced panel collapses again via keyboard Enter",
            adv_header.get_attribute("aria-expanded") == "false" and not decode_width_input.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )

        # Space key expand & collapse on focused collapse header, without hijacking inner form controls
        adv_header.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(250)
        check(
            "SourceForm advanced panel expands via keyboard Space and reveals decode & keyframe controls",
            adv_header.get_attribute("aria-expanded") == "true"
            and decode_width_input.is_visible()
            and decode_height_input.is_visible()
            and keyframes_item.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )

        page.keyboard.press("Space")
        page.wait_for_timeout(250)
        check(
            "SourceForm advanced panel collapses again via keyboard Space while header stays focused",
            adv_header.get_attribute("aria-expanded") == "false" and not decode_width_input.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )

        adv_header.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(250)
        decode_width_input.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(200)
        check(
            "Pressing Space inside an advanced panel control does not collapse the panel",
            adv_header.get_attribute("aria-expanded") == "true" and decode_width_input.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, width_visible={decode_width_input.is_visible()}",
        )

        adv_header.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(250)
        restored_summary_text = adv_summary.inner_text().strip()
        check(
            "SourceForm advanced panel restores collapsed state and default summary after Space checks",
            adv_header.get_attribute("aria-expanded") == "false"
            and not decode_width_input.is_visible()
            and all(tok in restored_summary_text for tok in ("640", "360", "5fps")),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, summary={restored_summary_text}",
        )

        # AC4: Detect stream & apply detected params updates collapsed summary; switching to v4l2 swaps advanced fields
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.200:554/h264/ch1")
        page.locator(".source-form-modal .ant-input-group-addon").get_by_role("button", name="检测").click()
        stream_alert = page.locator(".source-form-modal .source-stream-alert")
        stream_alert.wait_for(state="visible", timeout=3000)
        stream_alert.get_by_role("button", name="应用检测参数").click()
        page.wait_for_timeout(200)
        applied_summary_text = adv_summary.inner_text().strip()
        check(
            "Applying detected stream params updates collapsed summary to 1280 / 720 / 25fps",
            adv_header.get_attribute("aria-expanded") == "false"
            and all(tok in applied_summary_text for tok in ("1280", "720", "25fps")),
            applied_summary_text,
        )

        page.locator(".source-form-modal .ant-form-item", has_text="源类型").locator(".ant-select-selector").click()
        page.wait_for_timeout(200)
        page.locator(".ant-select-dropdown:visible .ant-select-item-option", has_text="本地设备").click()
        page.wait_for_timeout(300)
        adv_header.click()
        page.wait_for_timeout(250)
        v4l2_pixel_item = page.locator(".source-form-modal .source-advanced-body .ant-form-item", has_text="输入像素格式")
        v4l2_backend_item = page.locator(".source-form-modal .source-advanced-body .ant-form-item", has_text="采集引擎")
        v4l2_sync_item = page.locator(".source-form-modal .source-advanced-body .ant-form-item", has_text="HDMI 时序自动同步")
        check(
            "Switching source_type to v4l2 displays V4L2 advanced fields and hides decode_keyframes_only",
            v4l2_pixel_item.is_visible()
            and v4l2_backend_item.is_visible()
            and v4l2_sync_item.is_visible()
            and keyframes_item.count() == 0,
            f"pixel={v4l2_pixel_item.is_visible()}, backend={v4l2_backend_item.is_visible()}, sync={v4l2_sync_item.is_visible()}, kf_count={keyframes_item.count()}",
        )

        # AC4: Verify remaining source types (http_flv, hls, file) switch primary & advanced fields cleanly
        source_type_select = page.locator(".source-form-modal .ant-form-item", has_text="源类型").locator(".ant-select-selector")
        for st_label, url_label in [("HTTP-FLV 流", "HTTP-FLV 地址"), ("HLS 流", "HLS 地址")]:
            source_type_select.click()
            page.wait_for_timeout(180)
            page.locator(".ant-select-dropdown:visible .ant-select-item-option", has_text=st_label).click()
            page.wait_for_timeout(250)
            url_item = page.locator(".source-form-modal .ant-form-item", has_text=url_label)
            check(
                f"Switching source_type to {st_label} shows stream URL input & decode_keyframes_only while hiding V4L2 fields",
                url_item.locator("#source_url").is_visible()
                and keyframes_item.is_visible()
                and v4l2_pixel_item.count() == 0
                and v4l2_backend_item.count() == 0
                and v4l2_sync_item.count() == 0,
                f"url_visible={url_item.locator('#source_url').is_visible()}, kf={keyframes_item.is_visible()}, v4l2_counts=({v4l2_pixel_item.count()},{v4l2_backend_item.count()},{v4l2_sync_item.count()})",
            )

        file_errors_before = len(console_errors)
        source_type_select.click()
        page.wait_for_timeout(180)
        page.locator(".ant-select-dropdown:visible .ant-select-item-option", has_text="本地文件").click()
        page.wait_for_timeout(300)
        upload_video_btn = page.locator(".source-form-modal").get_by_role("button", name="上传视频文件")
        existing_file_item = page.locator(".source-form-modal .source-picker-list", has_text="demo_gate.mp4")
        check(
            "Switching source_type to file displays upload button, existing file list (demo_gate.mp4), and non-V4L2 advanced fields without console errors",
            upload_video_btn.is_visible()
            and existing_file_item.is_visible()
            and keyframes_item.is_visible()
            and v4l2_pixel_item.count() == 0
            and len(console_errors) == file_errors_before,
            f"upload={upload_video_btn.is_visible()}, file_list={existing_file_item.is_visible()}, kf={keyframes_item.is_visible()}, errs={console_errors[file_errors_before:]}",
        )

        # AC3 & AC5: Reopening resets collapsed state; submitting while collapsed preserves defaults (Create) and existing values (Edit)
        close_modal()
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(350)
        check(
            "Reopening SourceForm resets advanced panel to collapsed state",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )

        post_count_before = len(post_requests)
        page.locator(".source-form-modal #source_code").fill("cam_folded_create_99")
        page.locator(".source-form-modal #name").fill("折叠态新增测试通道")
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.199:554/h264/ch1")
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        created_payload = post_requests[-1] if len(post_requests) > post_count_before else {}
        check(
            "Submitting Create SourceForm while collapsed preserves default decode params, decode_keyframes_only=None and enabled=True",
            len(post_requests) == post_count_before + 1
            and created_payload.get("source_decode_width") == 640
            and created_payload.get("source_decode_height") == 360
            and created_payload.get("source_fps") == 5
            and "decode_keyframes_only" in created_payload
            and created_payload.get("decode_keyframes_only") is None
            and created_payload.get("enabled") is True,
            str(created_payload),
        )

        first_source_row = page.locator(".source-table tbody tr.ant-table-row").first
        first_source_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(350)
        edit_summary_text = adv_summary.inner_text().strip()
        check(
            "Edit SourceForm displays read-only runtime StatusBadge, collapsed advanced panel and 1920 / 1080 / 15fps summary",
            page.locator(".source-form-modal .source-schedule-row .status-badge").is_visible()
            and adv_header.get_attribute("aria-expanded") == "false"
            and all(tok in edit_summary_text for tok in ("1920", "1080", "15fps")),
            f"badge={page.locator('.source-form-modal .source-schedule-row .status-badge').is_visible()}, expanded={adv_header.get_attribute('aria-expanded')}, summary={edit_summary_text}",
        )

        put_count_before = len(put_requests)
        page.locator(".source-form-modal .ant-modal-footer").get_by_role("button", name="保存视频源").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        edited_entry = put_requests[-1] if len(put_requests) > put_count_before else (None, {})
        edited_sid, edited_payload = edited_entry
        check(
            "Submitting Edit SourceForm while collapsed preserves existing 1920x1080@15fps decode params",
            len(put_requests) == put_count_before + 1
            and edited_sid == 1
            and edited_payload.get("source_decode_width") == 1920
            and edited_payload.get("source_decode_height") == 1080
            and edited_payload.get("source_fps") == 15,
            str(edited_entry),
        )

        # AC5: Validation failure in collapsed advanced section auto-expands panel and shows required error
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(350)
        page.locator(".source-form-modal #source_code").fill("cam_adv_validation_01")
        page.locator(".source-form-modal #name").fill("高级校验自动展开测试")
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.201:554/h264/ch1")
        adv_header.click()
        page.wait_for_timeout(250)
        decode_width_input.fill("")
        adv_header.click()
        page.wait_for_timeout(250)
        check(
            "Advanced panel collapsed before triggering validation error",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.wait_for_timeout(350)
        width_error = page.locator(".source-form-modal .ant-form-item-explain-error", has_text="请输入解码宽度")
        check(
            "Validation failure on hidden decode width auto-expands advanced panel and shows required error",
            adv_header.get_attribute("aria-expanded") == "true" and width_error.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, error_visible={width_error.is_visible()}",
        )
        close_modal()

        # Oversize detected resolution (4096x2304) must reject apply toast, auto-expand error, and block submit
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(350)
        page.wait_for_function("() => document.querySelectorAll('.ant-message-notice').length === 0", timeout=5000)
        check(
            "SourceForm starts collapsed before oversize detection test",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        page.locator(".source-form-modal #source_code").fill("cam_oversize_detect_01")
        page.locator(".source-form-modal #name").fill("超限分辨率拦截测试")
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.202:554/oversize-4k")
        page.locator(".source-form-modal .ant-input-group-addon").get_by_role("button", name="检测").click()
        stream_alert.wait_for(state="visible", timeout=3000)
        oversize_alert_text = stream_alert.inner_text()
        check(
            "Oversize stream detection displays 4096x2304 in stream alert",
            "4096x2304" in oversize_alert_text,
            oversize_alert_text,
        )
        stream_alert.get_by_role("button", name="应用检测参数").click()
        page.wait_for_timeout(300)
        applied_success_count = page.locator(".ant-message-notice", has_text="已应用检测参数").count()
        height_range_error = page.locator(
            ".source-form-modal .ant-form-item-explain-error",
            has_text=re.compile(r"90.*2160"),
        )
        check(
            "Applying oversize detected params suppresses success toast",
            applied_success_count == 0,
            f"applied_success_count={applied_success_count}",
        )
        check(
            "Applying oversize detected params auto-expands advanced panel",
            adv_header.get_attribute("aria-expanded") == "true",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        check(
            "Applying oversize detected params exposes #source_decode_height=2304 and range error (90-2160)",
            decode_height_input.is_visible()
            and decode_height_input.input_value() == "2304"
            and height_range_error.is_visible(),
            f"height_visible={decode_height_input.is_visible()}, height_val={decode_height_input.input_value()}, error_visible={height_range_error.is_visible()}",
        )

        adv_header.click()
        page.wait_for_timeout(250)
        check(
            "Advanced panel collapses manually before oversize submit check",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        oversize_post_count_before = len(post_requests)
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.wait_for_timeout(300)
        check(
            "Submitting oversize decode height is blocked and keeps modal open",
            len(post_requests) == oversize_post_count_before
            and page.locator(".ant-modal-wrap:visible .source-form-modal").is_visible(),
            f"post_before={oversize_post_count_before}, post_after={len(post_requests)}, modal_visible={page.locator('.ant-modal-wrap:visible .source-form-modal').is_visible()}",
        )
        check(
            "Blocked oversize submit re-expands advanced panel with visible #source_decode_height and range error",
            adv_header.get_attribute("aria-expanded") == "true"
            and decode_height_input.is_visible()
            and height_range_error.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, height_visible={decode_height_input.is_visible()}, error_visible={height_range_error.is_visible()}",
        )
        close_modal()

        # Edit existing oversize source (4096x2304@25fps):
        # A) Preserve unchanged oversize decode params when collapsed and only renaming
        # B) Re-applying oversize detected params still triggers range validation and blocks submit
        oversize_existing_source = {
            "id": 6,
            "name": "超清全景通道",
            "source_code": "cam_openapi_oversize_06",
            "buffer_name": "shm_cam_openapi_oversize_06",
            "source_url": "rtsp://10.0.12.106:554/h264/ch1",
            "source_type": "rtsp",
            "source_decode_width": 4096,
            "source_decode_height": 2304,
            "source_fps": 25,
            "status": "STOPPED",
            "enabled": True,
            "webrtc_preview_supported": True,
            "license_runtime_allowed": True,
        }
        sources_state.append(oversize_existing_source)
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(350)

        oversize_row = page.locator(".source-table tbody tr.ant-table-row", has_text="cam_openapi_oversize_06")
        oversize_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(350)
        oversize_edit_summary = adv_summary.inner_text().strip()
        check(
            "Edit SourceForm for oversize 4096x2304 source opens collapsed with 4096 / 2304 / 25fps summary",
            adv_header.get_attribute("aria-expanded") == "false"
            and not decode_width_input.is_visible()
            and all(tok in oversize_edit_summary for tok in ("4096", "2304", "25fps")),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, summary={oversize_edit_summary}",
        )

        oversize_put_before = len(put_requests)
        page.locator(".source-form-modal #name").fill("超清全景通道-已改名")
        page.locator(".source-form-modal .ant-modal-footer").get_by_role("button", name="保存视频源").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        oversize_put_entry = put_requests[-1] if len(put_requests) > oversize_put_before else (None, {})
        oversize_put_sid, oversize_put_payload = oversize_put_entry
        check(
            "Submitting renamed oversize Edit SourceForm while collapsed closes modal and preserves 4096x2304@25fps",
            not page.locator(".ant-modal-wrap:visible .source-form-modal").is_visible()
            and len(put_requests) == oversize_put_before + 1
            and oversize_put_sid == 6
            and oversize_put_payload.get("name") == "超清全景通道-已改名"
            and oversize_put_payload.get("source_decode_width") == 4096
            and oversize_put_payload.get("source_decode_height") == 2304
            and oversize_put_payload.get("source_fps") == 25,
            str(oversize_put_entry),
        )

        oversize_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(350)
        page.wait_for_function("() => document.querySelectorAll('.ant-message-notice').length === 0", timeout=6000)
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.206:554/oversize-4k")
        page.locator(".source-form-modal .ant-input-group-addon").get_by_role("button", name="检测").click()
        stream_alert.wait_for(state="visible", timeout=3000)
        edit_oversize_alert_text = stream_alert.inner_text()
        check(
            "Edit oversize source detection displays 4096x2304 in stream alert",
            "4096x2304" in edit_oversize_alert_text,
            edit_oversize_alert_text,
        )
        stream_alert.get_by_role("button", name="应用检测参数").click()
        page.wait_for_timeout(300)
        edit_applied_success_count = page.locator(".ant-message-notice", has_text="已应用检测参数").count()
        check(
            "Applying oversize detected params in Edit mode suppresses success toast",
            edit_applied_success_count == 0,
            f"edit_applied_success_count={edit_applied_success_count}",
        )
        check(
            "Applying oversize detected params in Edit mode auto-expands advanced panel",
            adv_header.get_attribute("aria-expanded") == "true",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        check(
            "Applying oversize detected params in Edit mode exposes #source_decode_height=2304 and range error (90-2160)",
            decode_height_input.is_visible()
            and decode_height_input.input_value() == "2304"
            and height_range_error.is_visible(),
            f"height_visible={decode_height_input.is_visible()}, height_val={decode_height_input.input_value()}, error_visible={height_range_error.is_visible()}",
        )

        adv_header.click()
        page.wait_for_timeout(250)
        check(
            "Edit oversize advanced panel collapses manually before submit check",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        edit_oversize_put_before = len(put_requests)
        page.locator(".source-form-modal .ant-modal-footer").get_by_role("button", name="保存视频源").click()
        page.wait_for_timeout(300)
        check(
            "Submitting applied oversize decode height in Edit mode is blocked and keeps modal open",
            len(put_requests) == edit_oversize_put_before
            and page.locator(".ant-modal-wrap:visible .source-form-modal").is_visible(),
            f"put_before={edit_oversize_put_before}, put_after={len(put_requests)}, modal_visible={page.locator('.ant-modal-wrap:visible .source-form-modal').is_visible()}",
        )
        check(
            "Blocked oversize Edit submit re-expands advanced panel with visible #source_decode_height and range error",
            adv_header.get_attribute("aria-expanded") == "true"
            and decode_height_input.is_visible()
            and height_range_error.is_visible(),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, height_visible={decode_height_input.is_visible()}, error_visible={height_range_error.is_visible()}",
        )
        close_modal()
        sources_state[:] = [s for s in sources_state if s["id"] != 6]
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(350)

        # === QA 补充回归：AC2 摘要策略标识 / AC3 折叠态字段保全 / AC5 切换重置 / 边界值 ===
        keyframe_source = {
            "id": 7,
            "name": "关键帧策略通道",
            "source_code": "cam_keyframe_07",
            "buffer_name": "shm_cam_keyframe_07",
            "source_url": "rtsp://10.0.12.107:554/h264/ch1",
            "source_type": "rtsp",
            "source_decode_width": 1280,
            "source_decode_height": 720,
            "source_fps": 12,
            "decode_keyframes_only": True,
            "status": "RUNNING",
            "enabled": True,
            "webrtc_preview_supported": True,
            "license_runtime_allowed": True,
        }
        v4l2_source = {
            "id": 8,
            "name": "HDMI 采集通道",
            "source_code": "hdmi_in_08",
            "buffer_name": "shm_hdmi_in_08",
            "source_url": "/dev/v4l/by-path/platform-hdmirx-video-index0",
            "source_type": "v4l2",
            "source_decode_width": 1920,
            "source_decode_height": 1080,
            "source_fps": 30,
            "decode_keyframes_only": None,
            "source_config": {
                "pixel_format": "nv12",
                "capture_backend": "v4l2_mmap",
                "sync_dv_timings": False,
            },
            "status": "STOPPED",
            "enabled": True,
            "webrtc_preview_supported": True,
            "license_runtime_allowed": True,
        }
        sources_state.extend([keyframe_source, v4l2_source])
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(400)

        # G1（AC2 + AC3）：编辑态「仅关键帧」策略 —— 折叠态摘要标识 + 折叠态提交保留 decode_keyframes_only=True
        kf_row = page.locator(".source-table tbody tr.ant-table-row", has_text="cam_keyframe_07")
        kf_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(350)
        kf_summary = adv_summary.inner_text().strip()
        check(
            "Edit keyframe source opens collapsed with 1280 / 720 / 12fps summary and 仅关键帧 policy marker",
            adv_header.get_attribute("aria-expanded") == "false"
            and not decode_width_input.is_visible()
            and all(tok in kf_summary for tok in ("1280", "720", "12fps", "仅关键帧")),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, summary={kf_summary}",
        )
        kf_put_before = len(put_requests)
        page.locator(".source-form-modal .ant-modal-footer").get_by_role("button", name="保存视频源").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        kf_sid, kf_payload = put_requests[-1] if len(put_requests) > kf_put_before else (None, {})
        check(
            "Submitting keyframe Edit SourceForm while collapsed preserves decode_keyframes_only=True and 1280x720@12fps",
            len(put_requests) == kf_put_before + 1
            and kf_sid == 7
            and kf_payload.get("decode_keyframes_only") is True
            and kf_payload.get("source_decode_width") == 1280
            and kf_payload.get("source_decode_height") == 720
            and kf_payload.get("source_fps") == 12,
            str((kf_sid, kf_payload)),
        )

        # G2（AC2 + AC3）：编辑态 V4L2 —— 折叠态摘要含像素格式/采集引擎/时序同步标识，折叠态提交保留 source_config
        v4l2_row = page.locator(".source-table tbody tr.ant-table-row", has_text="hdmi_in_08")
        v4l2_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(400)
        v4l2_summary = adv_summary.inner_text().strip()
        check(
            "Edit V4L2 source opens collapsed with 1920 / 1080 / 30fps summary plus NV12 / MMAP / 关闭时序同步 markers",
            adv_header.get_attribute("aria-expanded") == "false"
            and not decode_width_input.is_visible()
            and all(tok in v4l2_summary for tok in ("1920", "1080", "30fps", "NV12", "MMAP", "关闭时序同步")),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, summary={v4l2_summary}",
        )
        v4l2_put_before = len(put_requests)
        page.locator(".source-form-modal .ant-modal-footer").get_by_role("button", name="保存视频源").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        v4l2_sid, v4l2_payload = put_requests[-1] if len(put_requests) > v4l2_put_before else (None, {})
        v4l2_cfg = v4l2_payload.get("source_config") if isinstance(v4l2_payload, dict) else None
        check(
            "Submitting V4L2 Edit SourceForm while collapsed preserves source_config and nulls decode_keyframes_only",
            len(put_requests) == v4l2_put_before + 1
            and v4l2_sid == 8
            and v4l2_payload.get("source_type") == "v4l2"
            and v4l2_payload.get("decode_keyframes_only") is None
            and v4l2_payload.get("source_decode_width") == 1920
            and v4l2_payload.get("source_decode_height") == 1080
            and v4l2_payload.get("source_fps") == 30
            and isinstance(v4l2_cfg, dict)
            and v4l2_cfg.get("pixel_format") == "nv12"
            and v4l2_cfg.get("capture_backend") == "v4l2_mmap"
            and v4l2_cfg.get("sync_dv_timings") is False,
            str((v4l2_sid, v4l2_payload)),
        )

        # G3（AC5）：展开后关闭弹窗，再编辑另一视频源时高级配置必须重置为收起
        v4l2_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(400)
        adv_header.click()
        page.wait_for_timeout(250)
        check(
            "V4L2 Edit SourceForm advanced panel is expanded before switching to another source",
            adv_header.get_attribute("aria-expanded") == "true",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        close_modal()
        kf_row.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(400)
        switched_summary = adv_summary.inner_text().strip()
        check(
            "Switching to another editing source resets advanced panel to collapsed and shows that source's summary",
            adv_header.get_attribute("aria-expanded") == "false"
            and not decode_width_input.is_visible()
            and all(tok in switched_summary for tok in ("1280", "720", "12fps")),
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}, summary={switched_summary}",
        )
        close_modal()

        # G4（AC3）：新增 V4L2 源，折叠态直接提交应携带默认 source_config 与默认解码参数
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(400)
        page.locator(".source-form-modal .ant-form-item", has_text="源类型").locator(".ant-select-selector").click()
        page.wait_for_timeout(200)
        page.locator(".ant-select-dropdown:visible .ant-select-item-option", has_text="本地设备").click()
        page.wait_for_timeout(350)
        page.locator(".source-form-modal #source_code").fill("hdmi_in_folded_09")
        page.locator(".source-form-modal #name").fill("折叠态新增 V4L2 通道")
        page.locator(".source-form-modal #source_url").fill("/dev/video0")
        check(
            "Create V4L2 SourceForm keeps advanced panel collapsed before submit",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        v4l2_post_before = len(post_requests)
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        v4l2_created = post_requests[-1] if len(post_requests) > v4l2_post_before else {}
        v4l2_created_cfg = v4l2_created.get("source_config") if isinstance(v4l2_created, dict) else None
        check(
            "Submitting Create V4L2 SourceForm while collapsed preserves default decode params and default source_config",
            len(post_requests) == v4l2_post_before + 1
            and v4l2_created.get("source_type") == "v4l2"
            and v4l2_created.get("source_url") == "/dev/video0"
            and v4l2_created.get("source_decode_width") == 640
            and v4l2_created.get("source_decode_height") == 360
            and v4l2_created.get("source_fps") == 5
            and v4l2_created.get("decode_keyframes_only") is None
            and isinstance(v4l2_created_cfg, dict)
            and v4l2_created_cfg.get("pixel_format") == "auto"
            and v4l2_created_cfg.get("capture_backend") == "auto"
            and v4l2_created_cfg.get("sync_dv_timings") is True,
            str(v4l2_created),
        )

        # G5（边界值）：数值输入框越界输入被钳制到 min/max，折叠态提交不得携带越界值；边界合法值可正常提交
        decode_fps_input = page.locator(".source-form-modal #source_fps")
        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(400)
        page.locator(".source-form-modal #source_code").fill("cam_boundary_clamp_10")
        page.locator(".source-form-modal #name").fill("越界钳制校验通道")
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.110:554/h264/ch1")
        adv_header.click()
        page.wait_for_timeout(250)
        decode_width_input.fill("159")
        decode_fps_input.fill("61")
        adv_header.click()
        page.wait_for_timeout(250)
        check(
            "Advanced panel is collapsed before out-of-range boundary submit",
            adv_header.get_attribute("aria-expanded") == "false",
            f"aria-expanded={adv_header.get_attribute('aria-expanded')}",
        )
        clamp_post_before = len(post_requests)
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        clamp_payload = post_requests[-1] if len(post_requests) > clamp_post_before else {}
        check(
            "Out-of-range typed decode width / fps are clamped to min/max and never sent out of range",
            len(post_requests) == clamp_post_before + 1
            and clamp_payload.get("source_decode_width") == 160
            and clamp_payload.get("source_decode_height") == 360
            and clamp_payload.get("source_fps") == 60,
            str(clamp_payload),
        )

        page.get_by_role("button", name="添加视频源").click()
        page.wait_for_timeout(400)
        page.locator(".source-form-modal #source_code").fill("cam_boundary_valid_11")
        page.locator(".source-form-modal #name").fill("边界合法值通道")
        page.locator(".source-form-modal #source_url").fill("rtsp://10.0.12.111:554/h264/ch1")
        adv_header.click()
        page.wait_for_timeout(250)
        decode_width_input.fill("160")
        decode_height_input.fill("90")
        decode_fps_input.fill("60")
        page.wait_for_timeout(200)
        boundary_summary = adv_summary.inner_text().strip()
        check(
            "Boundary-valid decode params update collapsed summary to 160 / 90 / 60fps",
            all(tok in boundary_summary for tok in ("160", "90", "60fps")),
            boundary_summary,
        )
        boundary_ok_before = len(post_requests)
        page.locator(".source-form-modal .ant-modal-footer button.app-button--solid").click()
        page.locator(".ant-modal-wrap:visible .source-form-modal").wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(200)
        boundary_payload = post_requests[-1] if len(post_requests) > boundary_ok_before else {}
        check(
            "Boundary-valid decode params (160x90@60fps) submit successfully and are preserved in payload",
            len(post_requests) == boundary_ok_before + 1
            and boundary_payload.get("source_decode_width") == 160
            and boundary_payload.get("source_decode_height") == 90
            and boundary_payload.get("source_fps") == 60,
            str(boundary_payload),
        )
        sources_state[:] = [s for s in sources_state if s["id"] not in (7, 8)]
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(350)

        page.get_by_role("button", name="批量导入").click()
        page.wait_for_timeout(350)
        verify_modal_shell("ImportSourcesModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        page.get_by_role("button", name="ONVIF 扫描").click()
        page.wait_for_timeout(350)
        verify_modal_shell("OnvifScanModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        first_source_row = page.locator(".source-table tbody tr.ant-table-row").first
        first_source_row.get_by_role("button", name=re.compile("探测")).click()
        page.wait_for_timeout(350)
        verify_modal_shell("SourceHealthModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        first_source_row.get_by_role("button", name="检测帧").click()
        page.wait_for_timeout(350)
        verify_modal_shell("DetectionFrameModal")
        close_modal()

        first_source_row.get_by_role("button", name=re.compile("实时预览")).click()
        page.wait_for_timeout(500)
        verify_modal_shell("WebRtcPreviewModal (failed state)")
        retry_btn = page.locator(".webrtc-preview-modal").get_by_role("button", name="重试")
        check("WebRtcPreviewModal shows visible retry button on WHEP failure", retry_btn.is_visible())
        close_modal()

        # 9.2 Algorithm TestModal
        page.goto(f"{base_url}/algorithms", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator(".algorithm-table tbody tr.ant-table-row").first.get_by_role("button", name="测试").click()
        page.wait_for_timeout(350)
        verify_modal_shell("Algorithm TestModal")
        close_modal()

        # 9.3 Workflows: WorkflowForm, CopyWorkflowModal & BatchConfigDrawer (AppDrawer)
        page.goto(f"{base_url}/workflows", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name="新建算法编排").click()
        page.wait_for_timeout(350)
        verify_modal_shell("WorkflowForm modal", expect_primary_right=True, expect_footer=True)
        close_modal()

        # BatchConfigDrawer via row selection (including expanded TimeScheduleEditor verification)
        page.locator(".workflow-runtime-table tbody tr.ant-table-row").first.locator(".ant-checkbox-wrapper").click()
        page.wait_for_timeout(200)
        page.get_by_role("button", name="批量配置").click()
        page.wait_for_timeout(350)
        verify_drawer_shell("BatchConfigDrawer @ 1440px", expect_footer=True)
        schedule_header = page.locator(".batch-config-drawer .ant-collapse-header", has_text="工作时段计划")
        schedule_header.click()
        page.wait_for_timeout(250)
        schedule_panel = page.locator(".batch-config-drawer .ant-collapse-item", has_text="工作时段计划")
        schedule_panel.locator(".batch-config-section-switch .ant-switch").click()
        page.wait_for_timeout(250)
        schedule_metrics = page.evaluate(
            """() => {
              const editor = document.querySelector('.batch-config-drawer .time-schedule-editor');
              const sep = document.querySelector('.batch-config-drawer .time-schedule-separator');
              const body = document.querySelector('.batch-config-drawer .ant-drawer-body');
              if (!editor || !sep || !body) return { found: false };
              const sepStyle = getComputedStyle(sep);
              return {
                found: true,
                editorOverflowX: editor.scrollWidth > editor.clientWidth + 2,
                bodyOverflowX: body.scrollWidth > body.clientWidth + 2,
                sepBorderTopColor: sepStyle.borderTopColor,
              };
            }"""
        )
        check(
            "BatchConfigDrawer renders TimeScheduleEditor without overflow or legacy #d9d9d9 border @ 1440px",
            schedule_metrics.get("found")
            and not schedule_metrics.get("editorOverflowX")
            and not schedule_metrics.get("bodyOverflowX")
            and schedule_metrics.get("sepBorderTopColor") != "rgb(217, 217, 217)",
            str(schedule_metrics),
        )
        close_drawer()

        # CascadeEditor test result AppDrawer (node errors rendered as AntD Alert + tokenized context rows)
        page.goto(f"{base_url}/algorithms/wizard?edit=2", wait_until="networkidle")
        page.wait_for_timeout(500)
        page.locator(".wizard-footer").get_by_role("button", name="下一步").click()
        page.wait_for_selector(".cascade-preview-card input[type='file']", state="attached", timeout=10000)
        page.locator(".cascade-preview-card input[type='file']").set_input_files(
            {
                "name": "sample.svg",
                "mimeType": "image/svg+xml",
                "buffer": MOCK_FRAME_SVG.encode("utf-8"),
            }
        )
        page.wait_for_timeout(250)
        page.locator(".cascade-preview-card").get_by_role("button", name="运行测试").click()
        page.wait_for_timeout(450)
        verify_drawer_shell("CascadeEditor Test Result AppDrawer @ 1440px", expect_footer=False)
        cascade_drawer_ok = page.evaluate(
            """() => {
              const drawer = document.querySelector('.ant-drawer-open .app-drawer');
              if (!drawer) return { found: false };
              const errorAlert = drawer.querySelector('.cascade-node-errors.ant-alert-error');
              const rawErrorDiv = drawer.querySelector('div.cascade-node-errors:not(.ant-alert)');
              const ctxRow = drawer.querySelector('.combination-context-row');
              const ctxBorder = ctxRow ? getComputedStyle(ctxRow).borderBottomColor : '';
              const alertText = errorAlert ? errorAlert.innerText : '';
              return {
                found: true,
                hasErrorAlert: Boolean(errorAlert),
                hasRawErrorDiv: Boolean(rawErrorDiv),
                preservesErrors: alertText.includes('模型推理超时') && alertText.includes('输入通道解码失败'),
                ctxBorderNotLegacy: Boolean(ctxRow) && ctxBorder !== 'rgb(237, 241, 245)',
                ctxBorder,
              };
            }"""
        )
        check(
            "CascadeEditor drawer renders node errors with AntD Alert & tokenized context rows",
            cascade_drawer_ok.get("found")
            and cascade_drawer_ok.get("hasErrorAlert")
            and not cascade_drawer_ok.get("hasRawErrorDiv")
            and cascade_drawer_ok.get("preservesErrors")
            and cascade_drawer_ok.get("ctxBorderNotLegacy"),
            str(cascade_drawer_ok),
        )
        close_drawer()

        # WorkflowEditor TestResultModal: verify skipped/unexecuted nodes render single standard Tag (no .node-skipped-badge)
        page.goto(f"{base_url}/workflows/editor/201", wait_until="networkidle")
        page.wait_for_timeout(450)
        page.locator(".editor-header").get_by_role("button", name="测试").click()
        page.wait_for_timeout(300)
        page.locator(".test-panel .capture-frame-btn").click()
        page.wait_for_timeout(350)
        page.locator(".test-panel .run-test-btn").click()
        page.wait_for_timeout(500)
        verify_modal_shell("Workflow TestResultModal")
        tr_node_metrics = page.evaluate(
            """() => {
              const modal = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .test-result-modal');
              if (!modal) return { found: false };
              const nodes = Array.from(modal.querySelectorAll('.test-result-node'));
              const customBadges = modal.querySelectorAll('.node-skipped-badge').length;
              const perNodeStatusCounts = nodes.map(n => n.querySelectorAll('.node-status .ant-tag').length);
              const statusTexts = nodes.map(n => {
                const tag = n.querySelector('.node-status .ant-tag');
                return tag ? tag.innerText.trim() : '';
              });
              return {
                found: true,
                nodeCount: nodes.length,
                customBadges,
                perNodeStatusCounts,
                statusTexts,
              };
            }"""
        )
        check(
            "TestResultModal renders skipped/unexecuted/success nodes with single standard Tag each (no custom pill)",
            tr_node_metrics.get("found")
            and tr_node_metrics.get("nodeCount") == 3
            and tr_node_metrics.get("customBadges") == 0
            and tr_node_metrics.get("perNodeStatusCounts") == [1, 1, 1]
            and set(tr_node_metrics.get("statusTexts") or []) == {"成功", "跳过", "未执行"},
            str(tr_node_metrics),
        )
        close_modal()

        page.goto(f"{base_url}/workflows", wait_until="networkidle")
        page.wait_for_timeout(300)

        # CopyWorkflowModal from Templates tab
        page.locator('button[role="tab"]', has_text="编排模板").click()
        page.wait_for_timeout(250)
        page.locator(".workflow-template-table tbody tr.ant-table-row").first.get_by_role("button", name="应用到视频源").click()
        page.wait_for_timeout(350)
        verify_modal_shell("CopyWorkflowModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        # 9.4 Models: UploadModal & QuickSetupModal
        page.goto(f"{base_url}/models", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name="上传模型").click()
        page.wait_for_timeout(350)
        verify_modal_shell("Model UploadModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        page.get_by_role("button", name=re.compile("快速创建算法和模板")).first.click()
        page.wait_for_timeout(400)
        verify_modal_shell("Model QuickSetupModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        # 9.5 Scripts: TemplateLibrary, EditModal & ValidationModal
        page.goto(f"{base_url}/scripts", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name="模板库").click()
        page.wait_for_timeout(350)
        verify_modal_shell("Scripts TemplateLibrary modal", expect_primary_right=True, expect_footer=True)
        close_modal()

        page.locator(".script-table tbody tr.ant-table-row").first.get_by_role("button", name="编辑").click()
        page.wait_for_timeout(400)
        verify_modal_shell("Scripts EditModal", expect_primary_right=True, expect_footer=True)
        page.locator(".edit-modal").get_by_role("button", name="验证").click()
        page.wait_for_timeout(350)
        verify_modal_shell("Scripts ValidationModal (passed)", expect_footer=True)
        close_modal()

        page.locator(".edit-modal").get_by_role("button", name="验证").click()
        page.wait_for_timeout(350)
        verify_modal_shell("Scripts ValidationModal (syntax error)", expect_footer=True)
        validation_alert = page.locator(".validation-modal .ant-alert.ant-alert-error")
        check(
            "Scripts ValidationModal renders syntax error via AntD Alert (no custom .validation-error div)",
            validation_alert.count() == 1
            and validation_alert.first.is_visible()
            and page.locator(".validation-modal .validation-error").count() == 0,
            f"alert_count={validation_alert.count()}",
        )
        validation_alert_text = validation_alert.first.inner_text() if validation_alert.count() else ""
        check(
            "Scripts ValidationModal error Alert includes line number and error message",
            "12" in validation_alert_text and "SyntaxError: invalid syntax" in validation_alert_text,
            validation_alert_text,
        )
        close_modal()
        close_modal()

        # 9.6 Face Galleries: FaceModelSetupWizard (via 跨平台模型 tab)
        page.goto(f"{base_url}/face-galleries", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator('.ant-tabs-tab', has_text="跨平台模型").click()
        page.wait_for_timeout(250)
        page.get_by_role("button", name="快速配置模型").click()
        page.wait_for_timeout(350)
        verify_modal_shell("FaceModelSetupWizard modal", expect_primary_right=True, expect_footer=True)
        close_modal()

        # 9.7 People Flow: DedupSettingsModal, FlowRegionsModal, FlowDedupGallery & Capture Detail Modal
        page.goto(f"{base_url}/people-flow", wait_until="networkidle")
        page.wait_for_timeout(450)
        page.get_by_role("button", name="去重设置").click()
        page.wait_for_timeout(350)
        verify_modal_shell("DedupSettingsModal", expect_primary_right=True, expect_footer=True)
        check(
            "DedupSettingsModal uses StatusBadge for runtime state",
            page.locator(".people-flow__dedup-status .status-badge").count() >= 1,
        )
        close_modal()

        page.get_by_role("button", name="区域管理").click()
        page.wait_for_timeout(350)
        verify_modal_shell("FlowRegionsModal", expect_primary_right=True, expect_footer=True)
        close_modal()

        page.get_by_role("button", name=re.compile("查看去重抓拍")).click()
        page.wait_for_timeout(450)
        verify_modal_shell("FlowDedupGallery @ 1440px", expect_footer=True)
        check(
            "FlowDedupGallery renders visible pagination in footer when total > 24",
            page.locator(".ant-modal-wrap:visible .ant-modal-footer .ant-pagination").is_visible(),
        )
        gallery_card_checks = page.evaluate(
            """() => {
              const modal = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .app-modal');
              if (!modal) return { found: false };
              const cards = modal.querySelectorAll('.people-flow__capture');
              const badges = modal.querySelectorAll('.people-flow__capture .status-badge');
              const empties = modal.querySelectorAll('.people-flow__capture .app-empty-state');
              const legacy = modal.querySelectorAll('.people-flow__capture-badge, .people-flow__capture-visitor, .people-flow__capture-placeholder');
              return {
                found: true,
                cardCount: cards.length,
                badgeCount: badges.length,
                emptyCount: empties.length,
                legacyCount: legacy.length,
              };
            }"""
        )
        check(
            "FlowDedupGallery uses StatusBadge & AppEmptyState inside FlowCaptureCard without legacy pills",
            gallery_card_checks.get("found")
            and gallery_card_checks.get("cardCount", 0) >= 1
            and gallery_card_checks.get("badgeCount", 0) >= gallery_card_checks.get("cardCount", 0) * 2
            and gallery_card_checks.get("emptyCount", 0) >= 1
            and gallery_card_checks.get("legacyCount", 1) == 0,
            str(gallery_card_checks),
        )
        close_modal()

        # Capture Detail Modal from FlowPhotoWall (event 0 has no crop/frame -> tests AppEmptyState & StatusBadge)
        page.locator(".people-flow__wall-grid button.people-flow__capture").first.click()
        page.wait_for_timeout(350)
        verify_modal_shell("FlowPhotoWall CaptureDetail modal")
        check(
            "FlowPhotoWall CaptureDetail uses StatusBadge for direction",
            page.locator(".people-flow__capture-info .status-badge").count() >= 1,
        )
        check(
            "FlowPhotoWall CaptureDetail uses AppEmptyState when image unavailable",
            page.locator(".people-flow__capture-stage .app-empty-state").count() >= 1,
        )
        close_modal()

        # 9.8 Alerts: AlertDetailModal standardized badges & video fallback
        page.goto(f"{base_url}/alerts", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.locator(".alert-record-card").first.click()
        page.wait_for_timeout(350)
        verify_modal_shell("AlertDetailModal @ 1440px")
        check(
            "AlertDetailModal uses StatusBadge for alert type & Tag for workflow",
            page.locator(".alertDetail__headerTags .status-badge").count() >= 1
            and page.locator(".alertDetail__headerTags .ant-tag").count() >= 1,
        )
        close_modal()

        # 9.9 System Settings: API Key generation & result modal button order
        page.goto(f"{base_url}/system-settings?tab=apiKeys", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name="生成 API Key").click()
        page.wait_for_timeout(350)
        verify_modal_shell("API Key Create modal", expect_primary_right=True, expect_footer=True)
        page.locator(".ant-modal-wrap:visible input").first.fill("测试集成密钥")
        page.locator(".ant-modal-wrap:visible .ant-modal-footer").get_by_role("button", name=re.compile(r"生\s*成")).click()
        page.wait_for_timeout(400)
        verify_modal_shell("API Key Generated modal", expect_primary_right=True, expect_footer=True)
        page.locator(".ant-modal-wrap:visible .ant-modal-footer").get_by_role("button", name="我已保存").click()
        page.wait_for_timeout(250)

        # 9.10 4-Viewport Core Modal & Drawer Regression (1440px, 1024px, 768px, 390px)
        for vp_w, vp_h in [(1440, 900), (1024, 768), (768, 1024), (390, 844)]:
            page.set_viewport_size({"width": vp_w, "height": vp_h})

            # Media modal with pagination (FlowDedupGallery)
            page.goto(f"{base_url}/people-flow", wait_until="networkidle")
            page.wait_for_timeout(400)
            page.get_by_role("button", name=re.compile("查看去重抓拍")).click()
            page.wait_for_timeout(450)
            verify_modal_shell(f"FlowDedupGallery @ {vp_w}x{vp_h}", expect_footer=True)
            pag_ok = page.evaluate(
                """() => {
                  const pag = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .ant-modal-footer .ant-pagination');
                  const content = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .ant-modal-content');
                  if (!pag || !content) return false;
                  const pr = pag.getBoundingClientRect();
                  const cr = content.getBoundingClientRect();
                  return pr.height > 0 && pr.bottom <= cr.bottom + 2 && pr.bottom <= window.innerHeight + 2;
                }"""
            )
            check(f"FlowDedupGallery pagination is fully visible & unclipped @ {vp_w}x{vp_h}", pag_ok)
            close_modal()

            # Form modal (SourceForm) & WebRTC failed state retry visibility
            page.goto(f"{base_url}/video-sources", wait_until="networkidle")
            page.wait_for_timeout(350)
            page.get_by_role("button", name="添加视频源").click()
            page.wait_for_timeout(350)
            verify_modal_shell(f"SourceForm @ {vp_w}x{vp_h}", expect_primary_right=True, expect_footer=True)
            vp_basic_grid = page.evaluate(
                """() => {
                  const code = document.querySelector('.source-form-modal #source_code');
                  const name = document.querySelector('.source-form-modal #name');
                  if (!code || !name) return { found: false };
                  const cr = code.getBoundingClientRect();
                  const nr = name.getBoundingClientRect();
                  return {
                    found: true,
                    topDiff: Math.abs(cr.top - nr.top),
                    sideBySide: cr.right < nr.left,
                    stacked: nr.top >= cr.bottom - 2,
                    alignedLeft: Math.abs(cr.left - nr.left) <= 4,
                    codeRect: { top: Math.round(cr.top), bottom: Math.round(cr.bottom), left: Math.round(cr.left), right: Math.round(cr.right) },
                    nameRect: { top: Math.round(nr.top), bottom: Math.round(nr.bottom), left: Math.round(nr.left), right: Math.round(nr.right) },
                  };
                }"""
            )
            if vp_w <= 640:
                check(
                    f"SourceForm stacks source_code and name into single column @ {vp_w}x{vp_h}",
                    vp_basic_grid.get("found")
                    and vp_basic_grid.get("stacked")
                    and vp_basic_grid.get("alignedLeft"),
                    str(vp_basic_grid),
                )
            else:
                check(
                    f"SourceForm renders source_code and name side-by-side in 2 columns @ {vp_w}x{vp_h}",
                    vp_basic_grid.get("found")
                    and vp_basic_grid.get("topDiff", 999) <= 4
                    and vp_basic_grid.get("sideBySide"),
                    str(vp_basic_grid),
                )
            vp_adv_header = page.locator(".source-form-modal .source-advanced-collapse .ant-collapse-header")
            vp_adv_header.click()
            page.wait_for_timeout(250)
            check(
                f"SourceForm advanced panel expands cleanly @ {vp_w}x{vp_h}",
                vp_adv_header.get_attribute("aria-expanded") == "true",
                f"aria-expanded={vp_adv_header.get_attribute('aria-expanded')}",
            )
            verify_modal_shell(f"SourceForm expanded @ {vp_w}x{vp_h}", expect_primary_right=True, expect_footer=True)
            vp_adv_layout = page.evaluate(
                """() => {
                  const w = document.querySelector('.source-form-modal .decode-params #source_decode_width');
                  const h = document.querySelector('.source-form-modal .decode-params #source_decode_height');
                  const f = document.querySelector('.source-form-modal .decode-params #source_fps');
                  const sched = document.querySelector('.source-form-modal .source-schedule-row');
                  const summary = document.querySelector('.source-form-modal .source-advanced-summary');
                  if (!w || !h || !f || !sched || !summary) return { found: false };
                  const wr = w.getBoundingClientRect();
                  const hr = h.getBoundingClientRect();
                  const fr = f.getBoundingClientRect();
                  return {
                    found: true,
                    threeCol: (
                      Math.abs(wr.top - hr.top) <= 4 &&
                      Math.abs(hr.top - fr.top) <= 4 &&
                      wr.right < hr.left &&
                      hr.right < fr.left
                    ),
                    singleCol: (
                      hr.top >= wr.bottom - 2 &&
                      fr.top >= hr.bottom - 2 &&
                      Math.abs(wr.left - hr.left) <= 4 &&
                      Math.abs(hr.left - fr.left) <= 4
                    ),
                    schedOverflowX: sched.scrollWidth > sched.clientWidth + 2,
                    summaryOverflowX: summary.scrollWidth > summary.clientWidth + 2,
                    schedScroll: { sw: sched.scrollWidth, cw: sched.clientWidth },
                    summaryScroll: { sw: summary.scrollWidth, cw: summary.clientWidth },
                    rects: {
                      w: { top: Math.round(wr.top), bottom: Math.round(wr.bottom), left: Math.round(wr.left), right: Math.round(wr.right) },
                      h: { top: Math.round(hr.top), bottom: Math.round(hr.bottom), left: Math.round(hr.left), right: Math.round(hr.right) },
                      f: { top: Math.round(fr.top), bottom: Math.round(fr.bottom), left: Math.round(fr.left), right: Math.round(fr.right) },
                    },
                  };
                }"""
            )
            if vp_w <= 768:
                check(
                    f"SourceForm decode params degrade to single column @ {vp_w}x{vp_h}",
                    vp_adv_layout.get("found") and vp_adv_layout.get("singleCol"),
                    str(vp_adv_layout),
                )
            else:
                check(
                    f"SourceForm decode params align in 3 columns @ {vp_w}x{vp_h}",
                    vp_adv_layout.get("found") and vp_adv_layout.get("threeCol"),
                    str(vp_adv_layout),
                )
            check(
                f"SourceForm schedule row and advanced summary have no horizontal overflow @ {vp_w}x{vp_h}",
                vp_adv_layout.get("found")
                and not vp_adv_layout.get("schedOverflowX")
                and not vp_adv_layout.get("summaryOverflowX"),
                str(vp_adv_layout),
            )
            close_modal()

            page.locator(".source-table tbody tr.ant-table-row").first.get_by_role("button", name=re.compile("实时预览")).click()
            page.wait_for_timeout(500)
            verify_modal_shell(f"WebRtcPreviewModal failed @ {vp_w}x{vp_h}")
            retry_unclipped = page.evaluate(
                """() => {
                  const stage = document.querySelector('.webrtc-preview-modal .wr-stage');
                  const body = document.querySelector('.webrtc-preview-modal .ant-modal-body');
                  const btn = document.querySelector('.webrtc-preview-modal .wr-error-state button');
                  if (!stage || !body || !btn) return false;
                  btn.scrollIntoView({ block: 'nearest' });
                  const sr = stage.getBoundingClientRect();
                  const br = body.getBoundingClientRect();
                  const r = btn.getBoundingClientRect();
                  return (
                    r.height > 0 &&
                    r.top >= sr.top - 2 &&
                    r.bottom <= sr.bottom + 2 &&
                    r.bottom <= br.bottom + 2 &&
                    r.bottom <= window.innerHeight + 2
                  );
                }"""
            )
            check(f"WebRtcPreviewModal failed retry button is unclipped @ {vp_w}x{vp_h}", retry_unclipped)
            close_modal()

            # Detail modal (AlertDetailModal)
            page.goto(f"{base_url}/alerts", wait_until="networkidle")
            page.wait_for_timeout(350)
            page.locator(".alert-record-card").first.click()
            page.wait_for_timeout(350)
            verify_modal_shell(f"AlertDetailModal @ {vp_w}x{vp_h}")
            close_modal()

            # Scripts TemplateLibrary with real templates across all 4 viewports (especially 390px narrow layout)
            page.goto(f"{base_url}/scripts", wait_until="networkidle")
            page.wait_for_timeout(350)
            page.get_by_role("button", name="模板库").click()
            page.wait_for_timeout(350)
            verify_modal_shell(f"Scripts TemplateLibrary @ {vp_w}x{vp_h}", expect_primary_right=True, expect_footer=True)
            tpl_metrics = page.evaluate(
                """() => {
                  const modal = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .template-library-modal');
                  if (!modal) return { found: false };
                  const body = modal.querySelector('.ant-modal-body');
                  const bodyRect = body.getBoundingClientRect();
                  const cards = Array.from(modal.querySelectorAll('.template-card'));
                  let cardOverflow = false;
                  let btnOverflow = false;
                  for (const card of cards) {
                    const cr = card.getBoundingClientRect();
                    if (card.scrollWidth > card.clientWidth + 2 || cr.right > bodyRect.right + 2) {
                      cardOverflow = true;
                    }
                    for (const btn of card.querySelectorAll('.template-actions button')) {
                      const br = btn.getBoundingClientRect();
                      if (br.right > cr.right + 2 || br.left < cr.left - 2) {
                        btnOverflow = true;
                      }
                    }
                  }
                  return {
                    found: true,
                    cardCount: cards.length,
                    cardOverflow,
                    btnOverflow,
                  };
                }"""
            )
            check(
                f"Scripts TemplateLibrary cards and 4 action buttons fit without overflow @ {vp_w}x{vp_h}",
                tpl_metrics.get("found")
                and tpl_metrics.get("cardCount", 0) >= 2
                and not tpl_metrics.get("cardOverflow")
                and not tpl_metrics.get("btnOverflow"),
                str(tpl_metrics),
            )
            page.locator(".template-library-modal .template-card").first.get_by_role("button", name="查看").click()
            page.wait_for_timeout(350)
            verify_modal_shell(f"Scripts TemplateDetail @ {vp_w}x{vp_h}", expect_primary_right=True, expect_footer=True)
            detail_footer_metrics = page.evaluate(
                """() => {
                  const modal = document.querySelector('.ant-modal-wrap:not([style*="display: none"]) .view-template-modal');
                  if (!modal) return { found: false };
                  const footer = modal.querySelector('.ant-modal-footer');
                  const fr = footer ? footer.getBoundingClientRect() : null;
                  const btns = footer ? Array.from(footer.querySelectorAll('button')).filter(b => b.offsetParent !== null) : [];
                  const labels = btns.map(b => b.innerText.replace(/\\s+/g, '').trim());
                  const rects = btns.map(b => b.getBoundingClientRect());
                  let overlap = false;
                  for (let i = 0; i < rects.length; i += 1) {
                    for (let j = i + 1; j < rects.length; j += 1) {
                      const a = rects[i];
                      const b = rects[j];
                      if (a.left < b.right - 1 && a.right > b.left + 1 && a.top < b.bottom - 1 && a.bottom > b.top + 1) {
                        overlap = true;
                      }
                    }
                  }
                  const allInsideFooter = Boolean(fr) && rects.every(
                    r => r.width > 0 && r.height > 0 && r.left >= fr.left - 2 && r.right <= fr.right + 2 && r.top >= fr.top - 2 && r.bottom <= fr.bottom + 2
                  );
                  const noTextOverflow = btns.every(b => b.scrollWidth <= b.clientWidth + 2);
                  return {
                    found: true,
                    labels,
                    overlap,
                    allInsideFooter,
                    noTextOverflow,
                  };
                }"""
            )
            check(
                f"Scripts TemplateDetail footer keeps order and unclipped non-overlapping buttons @ {vp_w}x{vp_h}",
                detail_footer_metrics.get("found")
                and detail_footer_metrics.get("labels") == ["关闭", "下载模板", "克隆为新脚本"]
                and not detail_footer_metrics.get("overlap")
                and detail_footer_metrics.get("allInsideFooter")
                and detail_footer_metrics.get("noTextOverflow"),
                str(detail_footer_metrics),
            )
            close_modal()
            close_modal()

            # Drawer (BatchConfigDrawer + expanded TimeScheduleEditor) across all 4 viewports including mobile 390px
            page.goto(f"{base_url}/workflows", wait_until="networkidle")
            page.wait_for_timeout(350)
            page.locator(".workflow-runtime-table tbody tr.ant-table-row").first.locator(".ant-checkbox-wrapper").click()
            page.wait_for_timeout(200)
            page.get_by_role("button", name="批量配置").click()
            page.wait_for_timeout(350)
            verify_drawer_shell(f"BatchConfigDrawer @ {vp_w}x{vp_h}", expect_footer=True)
            page.locator(".batch-config-drawer .ant-collapse-header", has_text="工作时段计划").click()
            page.wait_for_timeout(200)
            page.locator(".batch-config-drawer .ant-collapse-item", has_text="工作时段计划").locator(".batch-config-section-switch .ant-switch").click()
            page.wait_for_timeout(250)
            drawer_sched_ok = page.evaluate(
                """() => {
                  const body = document.querySelector('.batch-config-drawer .ant-drawer-body');
                  const editor = document.querySelector('.batch-config-drawer .time-schedule-editor');
                  if (!body || !editor) return false;
                  return editor.scrollWidth <= editor.clientWidth + 2 && body.scrollWidth <= body.clientWidth + 2;
                }"""
            )
            check(f"BatchConfigDrawer TimeScheduleEditor has no horizontal overflow @ {vp_w}x{vp_h}", drawer_sched_ok)
            close_drawer()

        # 9.11 SourceForm en-US i18n completeness regression (AC6)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate("localStorage.setItem('umi_locale', 'en-US')")
        page.goto(f"{base_url}/video-sources", wait_until="networkidle")
        page.wait_for_timeout(350)
        page.get_by_role("button", name=re.compile(r"Add video source", re.I)).first.click()
        page.wait_for_timeout(350)
        verify_modal_shell("SourceForm en-US collapsed @ 1440x900", expect_primary_right=True, expect_footer=True)

        en_modal = page.locator(".ant-modal-wrap:visible .source-form-modal")
        en_collapsed_text = en_modal.inner_text()
        check(
            "SourceForm en-US collapsed state renders English headings and contains zero CJK characters",
            "Basic Information" in en_collapsed_text
            and "Advanced Settings" in en_collapsed_text
            and not re.search(r"[\u4e00-\u9fff]", en_collapsed_text),
            en_collapsed_text[:300],
        )

        # Trigger stream detection in en-US and verify alert copy has no CJK characters
        en_modal.locator("#source_url").fill("rtsp://10.0.12.208:554/h264/ch1")
        en_modal.locator(".ant-input-group-addon button").click()
        en_stream_alert = en_modal.locator(".source-stream-alert")
        en_stream_alert.wait_for(state="visible", timeout=3000)
        en_alert_text = en_stream_alert.inner_text()
        check(
            "SourceForm en-US stream detection alert renders English copy without CJK characters",
            "Flow information detected" in en_alert_text
            and "Apply detection parameters" in en_alert_text
            and not re.search(r"[\u4e00-\u9fff]", en_alert_text),
            en_alert_text,
        )

        # Expand advanced settings in en-US
        en_adv_header = en_modal.locator(".source-advanced-collapse .ant-collapse-header")
        en_adv_header.click()
        page.wait_for_timeout(250)
        verify_modal_shell("SourceForm en-US expanded @ 1440x900", expect_primary_right=True, expect_footer=True)
        en_expanded_text = en_modal.inner_text()
        check(
            "SourceForm en-US expanded state renders English decode & keyframe labels without CJK characters",
            "Decoding width" in en_expanded_text
            and "Decoding height" in en_expanded_text
            and "Decoding frame rate" in en_expanded_text
            and "Decode keyframes only" in en_expanded_text
            and not re.search(r"[\u4e00-\u9fff]", en_expanded_text),
            en_expanded_text[:400],
        )

        # Switch to v4l2 in en-US and verify V4L2 advanced fields & zero CJK characters
        en_modal.locator(".ant-form-item", has_text="Source type").locator(".ant-select-selector").click()
        page.wait_for_timeout(200)
        page.locator(".ant-select-dropdown:visible .ant-select-item-option", has_text="Local Device").click()
        page.wait_for_timeout(300)
        verify_modal_shell("SourceForm en-US v4l2 expanded @ 1440x900", expect_primary_right=True, expect_footer=True)
        en_v4l2_text = en_modal.inner_text()
        check(
            "SourceForm en-US v4l2 expanded state renders English V4L2 labels without CJK characters",
            "Input pixel format" in en_v4l2_text
            and "Capture engine" in en_v4l2_text
            and "Auto-sync HDMI timing" in en_v4l2_text
            and not re.search(r"[\u4e00-\u9fff]", en_v4l2_text),
            en_v4l2_text[:400],
        )
        close_modal()
        page.evaluate("localStorage.setItem('umi_locale', 'zh-CN')")

        check("Zero browser console/page errors across entire suite", len(console_errors) == 0, "; ".join(console_errors[:5]))
        check("Zero browser console warnings across entire suite", len(console_warnings) == 0, "; ".join(console_warnings[:5]))

        browser.close()

    httpd.shutdown()

    if failures:
        print(f"\nFAILED: {len(failures)} assertion(s) failed.")
        sys.exit(1)
    print("\nALL UX INVARIANT CHECKS PASSED!")


if __name__ == "__main__":
    run_suite()
