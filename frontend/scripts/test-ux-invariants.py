#!/usr/bin/env python3
"""Automated UX Invariant & E2E Flow Regression Suite for Video BA Pipe Frontend.

Runs against the compiled frontend/dist bundle with deterministic mocked APIs
to verify UX invariants, cross-page context continuity, accessibility floor,
and responsive layout integrity.
"""
import functools
import http.server
import json
import socketserver
import sys
import threading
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
        "updated_at": "2026-12-23T14:20:00Z",
        "data_json": json.dumps({"nodes": [], "edges": []}),
    },
    {
        "id": 201,
        "name": "北门入口 · 人员入侵与安全帽",
        "description": "实时合规检测编排",
        "is_template": False,
        "is_active": True,
        "source_template_id": 101,
        "source_template_name": "安全帽与反光衣标准模板",
        "updated_at": "2026-12-24T08:15:00Z",
        "data_json": json.dumps({"nodes": [{"id": "s1", "type": "source", "data": {"dataId": 1}}], "edges": []}),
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
    console_errors = []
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
        page.on(
            "console",
            lambda msg: console_errors.append(f"console.error: {msg.text}")
            if msg.type == "error"
            else None,
        )

        sources_state = [dict(s) for s in MOCK_VIDEO_SOURCES]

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
            elif path == "/api/video-sources":
                body = sources_state
            elif path.startswith("/api/video-sources/") and method == "PUT":
                sid = int(path.split("/")[-1])
                payload = json.loads(route.request.post_data or "{}")
                put_requests.append((sid, payload))
                for s in sources_state:
                    if s["id"] == sid and "enabled" in payload:
                        s["enabled"] = payload["enabled"]
                body = {"message": "视频源更新成功"}
            elif path == "/api/preview/config":
                body = {"webrtc_enabled": True}
            elif path == "/api/workflows":
                body = MOCK_WORKFLOWS
            elif path.startswith("/api/workflows/") and path.endswith("/debug"):
                body = {"debug_session": None}
            elif path.startswith("/api/workflows/"):
                wf_id = int(path.split("/")[-1])
                matched = next((w for w in MOCK_WORKFLOWS if w["id"] == wf_id), MOCK_WORKFLOWS[0])
                body = matched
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
                    }
                ]
            elif path == "/api/plugins/modules":
                body = {"modules": [], "capabilities": {"ocr": {"available": False}}}
            elif path.startswith("/api/scripts/config-schema") or path.startswith("/api/script/config-schema"):
                body = {"schema": {}}
            elif path == "/api/models":
                body = {"models": [{"id": 1, "name": "head.pt"}], "total": 1}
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
                body = {"encryption_ready": True, "capabilities": {"preferred_backend": "onnxruntime", "onnx_providers": [], "plugin_errors": []}}
            elif path == "/api/people-flow/regions":
                body = {"regions": [], "can_edit": True}
            elif path == "/api/people-flow/settings":
                body = {"title": "智能客流监测", "dedup": {"enabled": False}}
            elif path == "/api/people-flow/summary":
                body = {"day_start": 1766505600, "end": 1766592000, "hours": [], "previous": {"in_count": 0, "out_count": 0}}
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

        check("Zero browser console/page errors across entire suite", len(console_errors) == 0, "; ".join(console_errors[:3]))

        browser.close()

    httpd.shutdown()

    if failures:
        print(f"\nFAILED: {len(failures)} assertion(s) failed.")
        sys.exit(1)
    print("\nALL UX INVARIANT CHECKS PASSED!")


if __name__ == "__main__":
    run_suite()
