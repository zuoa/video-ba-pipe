"""Unit tests for V4L2 local video capture (HDMI-IN / MIPI-CSI / USB UVC)."""

from __future__ import annotations

import ctypes
import json
import types

import cv2
import numpy as np
import peewee as pw
import pytest

import app.core.database_models as db_models
import app.core.orchestrator as orchestrator_module
import app.core.v4l2_device as v4l2_device
import app.core.decoder.v4l2 as v4l2_decoder_module
import app.setup_database as setup_database
import app.web.api.preview as preview_api
from app.core.decoder.base import DecoderStatus
from app.core.decoder.v4l2 import AutoV4L2CaptureDecoder, V4L2MmapCaptureDecoder
from app.core.video_source_types import (
    infer_video_source_type,
    is_v4l2_source,
    normalize_source_config,
    normalize_video_source_type,
    supports_webrtc_preview,
    validate_v4l2_device_path,
)
from app.decoder_worker import DecoderWorker


# ---------------------------------------------------------------------------
# 1. Linux 64-bit V4L2 ABI struct size & ioctl number verification
# ---------------------------------------------------------------------------

def test_v4l2_64bit_linux_abi_sizes_and_ioctls():
    assert ctypes.sizeof(v4l2_device.v4l2_capability) == 104
    assert ctypes.sizeof(v4l2_device.v4l2_fmtdesc) == 64
    assert ctypes.sizeof(v4l2_device.v4l2_frmsizeenum) == 44
    assert ctypes.sizeof(v4l2_device.v4l2_frmivalenum) == 52
    assert ctypes.sizeof(v4l2_device.v4l2_pix_format) == 48
    assert ctypes.sizeof(v4l2_device.v4l2_plane_pix_format) == 20
    assert ctypes.sizeof(v4l2_device.v4l2_pix_format_mplane) == 192
    assert ctypes.sizeof(v4l2_device.v4l2_format) == 208
    assert v4l2_device.v4l2_format.fmt.offset == 8
    assert ctypes.sizeof(v4l2_device.v4l2_streamparm) == 204
    assert ctypes.sizeof(v4l2_device.v4l2_bt_timings) == 124
    assert ctypes.sizeof(v4l2_device.v4l2_dv_timings) == 132
    assert ctypes.sizeof(v4l2_device.v4l2_requestbuffers) == 20
    assert ctypes.sizeof(v4l2_device.v4l2_plane) == 64
    assert ctypes.sizeof(v4l2_device.v4l2_buffer) == 88
    assert ctypes.sizeof(v4l2_device.v4l2_event_subscription) == 32
    assert ctypes.sizeof(v4l2_device.v4l2_event) == 136

    assert v4l2_device.VIDIOC_QUERYCAP == 0x80685600
    assert v4l2_device.VIDIOC_G_FMT == 0xC0D05604
    assert v4l2_device.VIDIOC_S_FMT == 0xC0D05605
    assert v4l2_device.VIDIOC_REQBUFS == 0xC0145608
    assert v4l2_device.VIDIOC_QBUF == 0xC058560F
    assert v4l2_device.VIDIOC_DQBUF == 0xC0585611
    assert v4l2_device.VIDIOC_STREAMON == 0x40045612
    assert v4l2_device.VIDIOC_STREAMOFF == 0x40045613
    assert v4l2_device.VIDIOC_QUERY_DV_TIMINGS == 0x80845663


# ---------------------------------------------------------------------------
# 2. VideoSourceType & config validation
# ---------------------------------------------------------------------------

def test_video_source_type_inference_and_validation():
    assert infer_video_source_type("/dev/video0") == "v4l2"
    assert infer_video_source_type("/dev/v4l/by-path/platform-fdee0000.hdmirx-video-index0") == "v4l2"
    assert infer_video_source_type("rtsp://192.168.1.10/live") == "rtsp"
    assert infer_video_source_type("http://10.0.0.1/live.m3u8") == "hls"
    assert infer_video_source_type("http://10.0.0.1/live.flv") == "http_flv"
    assert infer_video_source_type("/data/videos/demo.mp4") == "file"

    assert normalize_video_source_type("hdmi_in") == "v4l2"
    assert normalize_video_source_type("mipi-csi") == "v4l2"
    assert normalize_video_source_type("http-flv") == "http_flv"

    assert validate_v4l2_device_path("/dev/video11") == "/dev/video11"
    assert (
        validate_v4l2_device_path("/dev/v4l/by-path/platform-fdee0000.hdmirx-video-index0")
        == "/dev/v4l/by-path/platform-fdee0000.hdmirx-video-index0"
    )
    for bad in ("/etc/passwd", "/dev/video0; rm -rf /", "/dev/v4l/../video0", "rtsp://1.2.3.4/a"):
        with pytest.raises(ValueError):
            validate_v4l2_device_path(bad)

    cfg = normalize_source_config(
        "v4l2",
        {"pixel_format": "yuyv422", "capture_backend": "v4l2_mmap", "sync_dv_timings": True},
    )
    assert cfg == {
        "pixel_format": "yuyv",
        "capture_backend": "v4l2_mmap",
        "sync_dv_timings": True,
        "buffer_count": 4,
    }
    assert is_v4l2_source("/dev/video0") is True
    assert supports_webrtc_preview("/dev/video0") is False
    assert supports_webrtc_preview("rtsp://192.168.1.2/stream") is True


# ---------------------------------------------------------------------------
# 3. Fast V4L2 frame conversion & dual-plane NV12 resize
# ---------------------------------------------------------------------------

def test_convert_v4l2_frame_all_supported_formats():
    src_w, src_h = 32, 24
    dst_w, dst_h = 16, 12

    # 1) Single-plane NV12 with row stride padding -> resized NV12
    stride = 40
    y_padded = np.zeros((src_h, stride), dtype=np.uint8)
    y_padded[:, :src_w] = 180
    uv_padded = np.zeros((src_h // 2, stride), dtype=np.uint8)
    uv_padded[:, :src_w] = 100
    nv12_buf = np.concatenate([y_padded.reshape(-1), uv_padded.reshape(-1)]).tobytes()
    out = v4l2_device.convert_v4l2_frame(
        [nv12_buf],
        src_format="nv12",
        src_width=src_w,
        src_height=src_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
        bytesperlines=[stride],
    )
    assert out.shape == (dst_h * 3 // 2, dst_w)
    assert np.all(out[:dst_h, :] == 180)
    assert np.all(out[dst_h:, :] == 100)

    # 2) Multi-plane NV12 (2 planes, same size zero-copy path)
    y_plane = np.full((dst_h, dst_w), 90, dtype=np.uint8).tobytes()
    uv_plane = np.full((dst_h // 2, dst_w), 140, dtype=np.uint8).tobytes()
    out_mp = v4l2_device.convert_v4l2_frame(
        [y_plane, uv_plane],
        src_format="nv12",
        src_width=dst_w,
        src_height=dst_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
        bytesperlines=[dst_w, dst_w],
    )
    assert out_mp.shape == (dst_h * 3 // 2, dst_w)
    assert np.all(out_mp[:dst_h, :] == 90)
    assert np.all(out_mp[dst_h:, :] == 140)

    # 3) NV21 -> NV12 swaps V/U correctly
    vu = np.zeros((dst_h // 2, dst_w), dtype=np.uint8)
    vu[:, 0::2] = 200  # V
    vu[:, 1::2] = 50   # U
    out_nv21 = v4l2_device.convert_v4l2_frame(
        [y_plane, vu.tobytes()],
        src_format="nv21",
        src_width=dst_w,
        src_height=dst_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
    )
    assert np.all(out_nv21[dst_h:, 0::2] == 50)
    assert np.all(out_nv21[dst_h:, 1::2] == 200)

    # 4) NV24 (RK3588 HDMI-IN 4:4:4 semi-planar) -> NV12
    uv_444 = np.zeros((src_h, src_w, 2), dtype=np.uint8)
    uv_444[:, :, 0] = 70
    uv_444[:, :, 1] = 190
    nv24_buf = np.concatenate([
        np.full((src_h, src_w), 120, dtype=np.uint8).reshape(-1),
        uv_444.reshape(-1),
    ]).tobytes()
    out_nv24 = v4l2_device.convert_v4l2_frame(
        [nv24_buf],
        src_format="nv24",
        src_width=src_w,
        src_height=src_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
    )
    assert out_nv24.shape == (dst_h * 3 // 2, dst_w)
    assert np.all(out_nv24[:dst_h, :] == 120)
    assert np.all(out_nv24[dst_h:, 0::2] == 70)
    assert np.all(out_nv24[dst_h:, 1::2] == 190)

    # 5) YUYV -> NV12 vectorized fast path
    yuyv = np.zeros((dst_h, dst_w, 2), dtype=np.uint8)
    yuyv[:, :, 0] = 150
    yuyv[:, 0::2, 1] = 60   # U
    yuyv[:, 1::2, 1] = 210  # V
    out_yuyv = v4l2_device.convert_v4l2_frame(
        [yuyv.tobytes()],
        src_format="yuyv",
        src_width=dst_w,
        src_height=dst_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
    )
    assert np.all(out_yuyv[:dst_h, :] == 150)
    assert np.all(out_yuyv[dst_h:, 0::2] == 60)
    assert np.all(out_yuyv[dst_h:, 1::2] == 210)

    # 6) BGR24 (RK3588 HDMI-IN default) & MJPEG (USB camera) -> NV12
    bgr = np.full((src_h, src_w, 3), (40, 120, 200), dtype=np.uint8)
    out_bgr = v4l2_device.convert_v4l2_frame(
        [bgr.tobytes()],
        src_format="bgr24",
        src_width=src_w,
        src_height=src_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
    )
    assert out_bgr.shape == (dst_h * 3 // 2, dst_w)

    ok, encoded = cv2.imencode(".jpg", bgr)
    assert ok
    out_mjpeg = v4l2_device.convert_v4l2_frame(
        [encoded.tobytes()],
        src_format="mjpeg",
        src_width=src_w,
        src_height=src_h,
        dst_width=dst_w,
        dst_height=dst_h,
        output_format="nv12",
    )
    assert out_mjpeg.shape == (dst_h * 3 // 2, dst_w)


# ---------------------------------------------------------------------------
# 4. V4L2MmapCaptureDecoder lifecycle (mplane HDMI-IN + SOURCE_CHANGE)
# ---------------------------------------------------------------------------

class _FakeMmap:
    def __init__(self, payload: bytearray):
        self._buf = payload
        self.closed = False

    def __len__(self):
        return len(self._buf)

    def __buffer__(self, flags):
        return memoryview(self._buf)

    def close(self):
        self.closed = True


def test_v4l2_mmap_capture_mplane_hdmi_and_source_change(monkeypatch):
    src_w, src_h = 32, 24
    dst_w, dst_h = 16, 12
    frame_y = bytearray([160] * (src_w * src_h))
    frame_uv = bytearray([110] * (src_w * (src_h // 2)))

    state = {
        "streamon": False,
        "streamoff": False,
        "closed": False,
        "dq_count": 0,
        "q_count": 0,
        "dv_set": False,
    }

    def fake_open(path, flags):
        assert path == "/dev/video0"
        return 99

    def fake_close(fd):
        assert fd == 99
        state["closed"] = True

    def fake_mmap(fd, length, flags, prot, offset=0):
        return _FakeMmap(bytearray(frame_y if offset == 0 else frame_uv))

    def fake_xioctl(fd, req, arg):
        if req == v4l2_device.VIDIOC_QUERYCAP:
            arg.driver[:9] = b"rk_hdmirx"
            arg.card[:9] = b"rk_hdmirx"
            arg.capabilities = (
                v4l2_device.V4L2_CAP_DEVICE_CAPS
                | v4l2_device.V4L2_CAP_VIDEO_CAPTURE_MPLANE
                | v4l2_device.V4L2_CAP_STREAMING
            )
            arg.device_caps = (
                v4l2_device.V4L2_CAP_VIDEO_CAPTURE_MPLANE
                | v4l2_device.V4L2_CAP_STREAMING
            )
            return 0
        if req == v4l2_device.VIDIOC_QUERY_DV_TIMINGS:
            arg.u.bt.width = src_w
            arg.u.bt.height = src_h
            arg.u.bt.pixelclock = src_w * src_h * 60
            return 0
        if req == v4l2_device.VIDIOC_S_DV_TIMINGS:
            state["dv_set"] = True
            return 0
        if req == v4l2_device.VIDIOC_ENUM_FMT:
            if arg.index == 0:
                arg.pixelformat = v4l2_device.V4L2_PIX_FMT_NV12
                arg.description[:4] = b"NV12"
                return 0
            raise OSError(22, "EINVAL")
        if req in (v4l2_device.VIDIOC_G_FMT, v4l2_device.VIDIOC_S_FMT):
            arg.fmt.pix_mp.width = src_w
            arg.fmt.pix_mp.height = src_h
            arg.fmt.pix_mp.pixelformat = v4l2_device.V4L2_PIX_FMT_NV12
            arg.fmt.pix_mp.num_planes = 2
            arg.fmt.pix_mp.plane_fmt[0].bytesperline = src_w
            arg.fmt.pix_mp.plane_fmt[0].sizeimage = len(frame_y)
            arg.fmt.pix_mp.plane_fmt[1].bytesperline = src_w
            arg.fmt.pix_mp.plane_fmt[1].sizeimage = len(frame_uv)
            return 0
        if req == v4l2_device.VIDIOC_SUBSCRIBE_EVENT:
            return 0
        if req == v4l2_device.VIDIOC_REQBUFS:
            return 0
        if req == v4l2_device.VIDIOC_QUERYBUF:
            arg.m.planes[0].length = len(frame_y)
            arg.m.planes[0].m.mem_offset = 0
            arg.m.planes[1].length = len(frame_uv)
            arg.m.planes[1].m.mem_offset = 4096
            return 0
        if req == v4l2_device.VIDIOC_QBUF:
            state["q_count"] += 1
            return 0
        if req == v4l2_device.VIDIOC_STREAMON:
            state["streamon"] = True
            return 0
        if req == v4l2_device.VIDIOC_STREAMOFF:
            state["streamoff"] = True
            return 0
        if req == v4l2_device.VIDIOC_DQBUF:
            state["dq_count"] += 1
            arg.index = 0
            arg.m.planes[0].bytesused = len(frame_y)
            arg.m.planes[1].bytesused = len(frame_uv)
            return 0
        if req == v4l2_device.VIDIOC_DQEVENT:
            arg.type = v4l2_device.V4L2_EVENT_SOURCE_CHANGE
            arg.u.src_change.changes = v4l2_device.V4L2_EVENT_SRC_CH_RESOLUTION
            return 0
        return 0

    def fake_select(rlist, wlist, xlist, timeout):
        if state["dq_count"] < 2:
            return (rlist, [], [])
        return ([], [], xlist)

    monkeypatch.setattr(v4l2_decoder_module.os, "open", fake_open)
    monkeypatch.setattr(v4l2_decoder_module.os, "close", fake_close)
    monkeypatch.setattr(v4l2_decoder_module.mmap, "mmap", fake_mmap)
    monkeypatch.setattr(v4l2_decoder_module, "xioctl", fake_xioctl)
    monkeypatch.setattr(v4l2_device, "xioctl", fake_xioctl)
    monkeypatch.setattr(v4l2_decoder_module.select, "select", fake_select)

    decoder = V4L2MmapCaptureDecoder(
        decoder_id=10,
        width=dst_w,
        height=dst_h,
        device_path="/dev/video0",
        output_format="nv12",
        output_fps=30,
        buffer_count=2,
    )
    assert decoder.initialize() is True
    assert decoder.status == DecoderStatus.READY
    assert state["dv_set"] is True
    assert state["streamon"] is True

    frame = decoder.get_frame(timeout=2.0)
    assert frame is not None
    assert frame.shape == (dst_h * 3 // 2, dst_w)
    assert np.all(frame[:dst_h, :] == 160)

    # Wait for SOURCE_CHANGE event to stop the capture thread cleanly.
    decoder._reader_thread.join(timeout=2.0)
    assert decoder._stop_reason == "source_change"
    assert decoder.is_running() is False

    decoder.close()
    assert state["streamoff"] is True
    assert state["closed"] is True
    # Initial 2 QBUFs + 2 requeues after DQBUF
    assert state["q_count"] == 4


def test_auto_v4l2_backend_selection(monkeypatch):
    # MPLANE HDMI-IN always selects v4l2_mmap
    monkeypatch.setattr(
        v4l2_decoder_module,
        "probe_v4l2_device",
        lambda path: {
            "success": True,
            "is_mplane": True,
            "dv_timings_supported": True,
            "supported_pixel_formats": ["nv12", "bgr24"],
        },
    )
    auto = AutoV4L2CaptureDecoder(
        1, 640, 360, device_path="/dev/video0", capture_backend="auto"
    )
    assert auto._select_backend() == "v4l2_mmap"

    # Single-planar MJPEG + mjpeg_rkmpp selects ffmpeg_v4l2
    monkeypatch.setattr(
        v4l2_decoder_module,
        "probe_v4l2_device",
        lambda path: {
            "success": True,
            "is_mplane": False,
            "dv_timings_supported": False,
            "supported_pixel_formats": ["mjpeg"],
        },
    )
    monkeypatch.setattr(v4l2_decoder_module, "probe_rkmpp_mjpeg_available", lambda: True)
    auto_mjpg = AutoV4L2CaptureDecoder(
        2, 640, 360, device_path="/dev/video20", capture_backend="auto"
    )
    assert auto_mjpg._select_backend() == "ffmpeg_v4l2"


# ---------------------------------------------------------------------------
# 5. Orchestrator & DecoderWorker V4L2 integration
# ---------------------------------------------------------------------------

def test_orchestrator_v4l2_args_signature_and_mediamtx_skip(monkeypatch):
    source = types.SimpleNamespace(
        id=7,
        name="HDMI Input",
        source_code="hdmi-0",
        source_type="v4l2",
        source_url="/dev/video0",
        source_config_json='{"capture_backend":"auto","pixel_format":"auto","sync_dv_timings":true}',
        source_decode_width=1280,
        source_decode_height=720,
        source_fps=10,
        source_codec="unknown",
        decode_keyframes_only=None,
    )

    args = orchestrator_module.Orchestrator._build_decoder_args(
        source,
        analysis_fps=5,
        input_format="raw",
        decoder_type="v4l2",
    )
    assert "--stream-type" in args
    assert args[args.index("--stream-type") + 1] == "v4l2"
    assert args[args.index("--decoder-type") + 1] == "v4l2"
    assert args[args.index("--input-format") + 1] == "raw"
    assert "--source-config-json" in args

    orch = orchestrator_module.Orchestrator.__new__(orchestrator_module.Orchestrator)
    orch.decode_keyframes_only = False
    orch.video_decode_config = None
    orch.running_processes = {}

    sig_start = orch._runtime_source_config_signature(
        source,
        source_url="/dev/video0",
        source_codec="raw",
    )
    sig_poll = orch._runtime_source_config_signature(source)
    # Must match so orchestrator does not restart v4l2 worker on every poll.
    assert sig_start == sig_poll

    # Changing source_config_json must invalidate signature.
    source.source_config_json = '{"capture_backend":"v4l2_mmap","pixel_format":"bgr24","sync_dv_timings":true}'
    assert orch._runtime_source_config_signature(source) != sig_start


def test_decoder_worker_v4l2_direct_path(monkeypatch):
    created = {}

    class DummyV4L2Decoder:
        status = DecoderStatus.READY

        def __init__(self, decoder_id, **kwargs):
            created["decoder_id"] = decoder_id
            created["kwargs"] = kwargs

    monkeypatch.setattr(
        "app.decoder_worker.DecoderFactory.create_decoder",
        lambda decoder_type, **kwargs: (
            created.setdefault("decoder_type", decoder_type),
            DummyV4L2Decoder(**kwargs),
        )[1],
    )

    worker = DecoderWorker(
        stream_url="/dev/video0",
        analysis_buffer_name="buf_a",
        recording_buffer_name=None,
        source_info={"code": "hdmi0", "name": "HDMI Input"},
        stream_config={
            "type": "v4l2",
            "source_config": {"pixel_format": "nv12", "sync_dv_timings": True},
        },
        decoder_config={"type": "rk_mpp", "id": 12, "input_format": "raw"},
    )
    source = types.SimpleNamespace(
        source_decode_width=1280,
        source_decode_height=720,
        source_fps=15,
        source_config_json='{"pixel_format":"nv12","sync_dv_timings":true}',
    )
    worker._create_decode_path(source, direct_rtsp=False)
    assert worker.streamer is None
    assert worker.direct_v4l2_active is True
    assert created["decoder_type"] == "v4l2"
    assert created["kwargs"]["device_path"] == "/dev/video0"
    assert created["kwargs"]["pixel_format"] == "nv12"
    assert created["kwargs"]["sync_dv_timings"] is True


# ---------------------------------------------------------------------------
# 6. Web API, Preview rejection, Conflict check & DB Migration
# ---------------------------------------------------------------------------

def test_webapp_v4l2_crud_conflict_discovery_and_preview(tmp_path, monkeypatch):
    from datetime import datetime
    from app.web.api.auth import generate_token

    test_db = pw.SqliteDatabase(str(tmp_path / "test_v4l2.db"))
    models = [
        db_models.User,
        db_models.VideoSource,
        db_models.SystemSetting,
        db_models.Workflow,
        db_models.Algorithm,
    ]
    monkeypatch.setattr(setup_database, "verify_database_schema", lambda: None)

    import app.web.webapp as webapp_module

    monkeypatch.setattr(webapp_module, "db", test_db)
    monkeypatch.setattr(webapp_module, "quota_capacity", lambda *_a, **_kw: _NoOpCtx())
    monkeypatch.setattr(preview_api, "ensure_resource_entitled", lambda *_a, **_kw: None)

    monkeypatch.setattr(
        webapp_module,
        "fetch_local_video_devices",
        lambda: (
            {
                "success": True,
                "devices": [
                    {
                        "path": "/dev/video0",
                        "real_path": "/dev/video0",
                        "driver": "rk_hdmirx",
                        "card": "rk_hdmirx",
                        "interface_type": "HDMI-IN",
                        "is_mplane": True,
                        "width": 1920,
                        "height": 1080,
                        "fps": 60,
                        "supported_pixel_formats": ["nv12", "bgr24"],
                    }
                ],
            },
            200,
        ),
    )
    monkeypatch.setattr(
        webapp_module,
        "probe_local_video_device",
        lambda path: (
            {
                "success": True,
                "path": path,
                "driver": "rk_hdmirx",
                "card": "rk_hdmirx",
                "interface_type": "HDMI-IN",
                "width": 1920,
                "height": 1080,
                "fps": 60,
                "signal_locked": True,
                "supported_pixel_formats": ["nv12", "bgr24"],
            },
            200,
        ),
    )

    with test_db.bind_ctx(models):
        test_db.connect()
        test_db.create_tables(models)
        try:
            admin = db_models.User.create(
                username="admin",
                password_hash="unused",
                role="admin",
                created_at=datetime.now(),
            )
            headers = {"Authorization": f"Bearer {generate_token(admin.id, admin.username, admin.role)}"}
            client = webapp_module.app.test_client()

            # Create a V4L2 source
            resp = client.post(
                "/api/video-sources",
                headers=headers,
                json={
                    "name": "HDMI 主输入",
                    "source_code": "hdmi0",
                    "source_type": "v4l2",
                    "source_url": "/dev/video0",
                    "source_config": {"pixel_format": "auto", "sync_dv_timings": True},
                    "source_decode_width": 1280,
                    "source_decode_height": 720,
                    "source_fps": 10,
                    "enabled": True,
                },
            )
            assert resp.status_code == 201
            source_id = resp.get_json()["id"]

            # Reject second enabled source using the same physical device node
            conflict_resp = client.post(
                "/api/video-sources",
                headers=headers,
                json={
                    "name": "重复占用 HDMI",
                    "source_code": "hdmi0-dup",
                    "source_type": "v4l2",
                    "source_url": "/dev/video0",
                    "enabled": True,
                },
            )
            assert conflict_resp.status_code == 409

            # Local devices discovery marks in_use_by
            dev_resp = client.get("/api/video-sources/local-devices", headers=headers)
            assert dev_resp.status_code == 200
            devices = dev_resp.get_json()["devices"]
            assert len(devices) == 1
            assert devices[0]["in_use_by"]["source_code"] == "hdmi0"

            # /api/stream/detect routes v4l2 path to local device probe
            detect_resp = client.post(
                "/api/stream/detect",
                headers=headers,
                json={"url": "/dev/video0", "source_type": "v4l2"},
            )
            assert detect_resp.status_code == 200
            detect_data = detect_resp.get_json()
            assert detect_data["width"] == 1920
            assert detect_data["interface_type"] == "HDMI-IN"

            # Preview ensure rejects v4l2 source (option 3)
            preview_resp = client.post(f"/api/preview/ensure/{source_id}", headers=headers)
            assert preview_resp.status_code == 400
            assert "最新检测帧" in preview_resp.get_json()["message"]

            # List returns source_type, source_config, and webrtc_preview_supported=False
            list_resp = client.get("/api/video-sources", headers=headers)
            assert list_resp.status_code == 200
            item = list_resp.get_json()[0]
            assert item["source_type"] == "v4l2"
            assert item["webrtc_preview_supported"] is False
            assert item["source_config"]["sync_dv_timings"] is True
        finally:
            test_db.close()


def test_ensure_video_source_columns_migrates_legacy_table(tmp_path, monkeypatch):
    legacy_db = pw.SqliteDatabase(str(tmp_path / "legacy.db"))
    legacy_db.connect()
    legacy_db.execute_sql(
        """
        CREATE TABLE videosource (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(255) NOT NULL,
            enabled INTEGER DEFAULT 1,
            source_code VARCHAR(255) UNIQUE NOT NULL,
            source_url TEXT NOT NULL,
            source_decode_width INTEGER DEFAULT 640,
            source_decode_height INTEGER DEFAULT 360,
            source_fps INTEGER DEFAULT 5,
            status VARCHAR(32) DEFAULT 'STOPPED',
            decoder_pid INTEGER NULL,
            created_by VARCHAR(255) DEFAULT 'admin'
        )
        """
    )
    legacy_db.execute_sql(
        "INSERT INTO videosource (name, source_code, source_url) VALUES "
        "('cam', 'c1', 'rtsp://10.0.0.1/live'),"
        "('demo', 'f1', '/data/videos/a.mp4'),"
        "('hdmi', 'v1', '/dev/video0')"
    )

    monkeypatch.setattr(setup_database, "db", legacy_db)
    setup_database._ensure_video_source_columns()

    rows = dict(
        legacy_db.execute_sql(
            "SELECT source_code, source_type FROM videosource"
        ).fetchall()
    )
    assert rows == {"c1": "rtsp", "f1": "file", "v1": "v4l2"}
    cols = {c.name for c in legacy_db.get_columns("videosource")}
    assert {"source_type", "source_config_json", "source_codec", "decode_keyframes_only"} <= cols
    legacy_db.close()


class _NoOpCtx:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False
