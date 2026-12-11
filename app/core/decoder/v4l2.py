"""Direct V4L2 video capture decoders (native mmap zero-copy + optional FFmpeg)."""

from __future__ import annotations

import ctypes
import errno
import mmap
import os
import queue
import select
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from app import logger
from app.core.decoder.async_dec import AsyncFFmpegDecoder
from app.core.decoder.base import BaseDecoder, DecoderStatus
from app.core.decoder.rk import probe_rkrga_available
from app.core.frame_utils import normalize_pixel_format
from app.core.v4l2_device import (
    CANONICAL_FORMAT_TO_FOURCC,
    DEFAULT_PIXEL_FORMAT_PRIORITY,
    FOURCC_TO_CANONICAL_FORMAT,
    V4L2_BUF_TYPE_VIDEO_CAPTURE,
    V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE,
    V4L2_CAP_STREAMING,
    V4L2_EVENT_SOURCE_CHANGE,
    V4L2_FIELD_ANY,
    V4L2_MEMORY_MMAP,
    VIDEO_MAX_PLANES,
    VIDIOC_DQBUF,
    VIDIOC_DQEVENT,
    VIDIOC_G_FMT,
    VIDIOC_QBUF,
    VIDIOC_QUERY_DV_TIMINGS,
    VIDIOC_QUERYBUF,
    VIDIOC_QUERYCAP,
    VIDIOC_REQBUFS,
    VIDIOC_S_DV_TIMINGS,
    VIDIOC_S_FMT,
    VIDIOC_S_PARM,
    VIDIOC_STREAMOFF,
    VIDIOC_STREAMON,
    VIDIOC_SUBSCRIBE_EVENT,
    _capture_buf_type_from_caps,
    _cstr,
    _enum_formats,
    _extract_effective_caps,
    classify_v4l2_interface,
    compute_dv_timings_fps,
    convert_v4l2_frame,
    fourcc_to_str,
    probe_v4l2_device,
    v4l2_buffer,
    v4l2_capability,
    v4l2_dv_timings,
    v4l2_event,
    v4l2_event_subscription,
    v4l2_format,
    v4l2_plane,
    v4l2_requestbuffers,
    v4l2_streamparm,
    xioctl,
)
from app.core.video_source_types import validate_v4l2_device_path


_rkmpp_mjpeg_probe_lock = threading.Lock()
_rkmpp_mjpeg_available: Optional[bool] = None


def probe_rkmpp_mjpeg_available() -> bool:
    """Detect whether local ffmpeg exposes the hardware mjpeg_rkmpp decoder."""
    global _rkmpp_mjpeg_available
    with _rkmpp_mjpeg_probe_lock:
        if _rkmpp_mjpeg_available is not None:
            return _rkmpp_mjpeg_available
    available = False
    try:
        if os.path.exists("/dev/mpp_service"):
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-decoders"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and "mjpeg_rkmpp" in (result.stdout or ""):
                available = True
    except Exception:
        available = False
    with _rkmpp_mjpeg_probe_lock:
        _rkmpp_mjpeg_available = available
    return available


class V4L2MmapCaptureDecoder(BaseDecoder):
    """High-performance native Linux V4L2 mmap capture decoder.

    Supports both single-planar (USB UVC) and multi-planar (RK3588/RK3576
    HDMI-IN `rk_hdmirx`, MIPI-CSI `rkisp`/`rkcif`) capture nodes with:
    - Automatic HDMI DV-Timings negotiation & SOURCE_CHANGE event detection
    - Kernel-ring zero-copy FPS throttling (unused frames are requeued immediately)
    - Fast dual-plane NV12/YUV resize without BGR roundtrips
    """

    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        self.device_path = validate_v4l2_device_path(
            kwargs.get("device_path") or kwargs.get("input_url") or ""
        )
        self.output_format = normalize_pixel_format(kwargs.get("output_format", "nv12"))
        self.output_fps = max(0.0, float(kwargs.get("output_fps") or 0.0))
        self.requested_pixel_format = str(kwargs.get("pixel_format") or "auto").strip().lower()
        self.capture_width = kwargs.get("capture_width")
        self.capture_height = kwargs.get("capture_height")
        self.capture_fps = kwargs.get("capture_fps")
        self.sync_dv_timings = bool(kwargs.get("sync_dv_timings", True))
        self.buffer_count = max(2, min(8, int(kwargs.get("buffer_count") or 4)))
        self.read_timeout_seconds = max(5.0, float(kwargs.get("read_timeout_seconds") or 15.0))

        self._fd: Optional[int] = None
        self._buf_type: int = V4L2_BUF_TYPE_VIDEO_CAPTURE
        self._is_mplane: bool = False
        self._num_planes: int = 1
        self._src_width: int = 0
        self._src_height: int = 0
        self._src_format: str = "nv12"
        self._plane_bytesperlines: List[int] = []
        self._mapped_buffers: List[List[mmap.mmap]] = []
        self._streaming: bool = False
        self._running: bool = False
        self._reader_thread: Optional[threading.Thread] = None
        self._event_subscribed: bool = False
        self._driver: str = ""
        self._card: str = ""
        self._interface_type: str = "V4L2"
        self._stop_reason: Optional[str] = None
        self._cleanup_lock = threading.Lock()

        super().__init__(decoder_id=decoder_id, width=width, height=height, **kwargs)

    def _choose_pixel_format(self, available_formats: List[Dict[str, Any]]) -> Tuple[int, str]:
        supported = {
            f["canonical"]: int(f["fourcc_int"])
            for f in available_formats
            if f.get("supported") and f.get("canonical")
        }
        if self.requested_pixel_format and self.requested_pixel_format != "auto":
            if self.requested_pixel_format in supported:
                return supported[self.requested_pixel_format], self.requested_pixel_format
            fourcc = CANONICAL_FORMAT_TO_FOURCC.get(self.requested_pixel_format)
            if fourcc is not None and not available_formats:
                return fourcc, self.requested_pixel_format
            raise RuntimeError(
                f"设备 {self.device_path} 不支持指定的像素格式 '{self.requested_pixel_format}' "
                f"(可用: {list(supported.keys()) or [f['fourcc'] for f in available_formats]})"
            )

        priority = list(DEFAULT_PIXEL_FORMAT_PRIORITY)
        if self.output_format in priority:
            priority.remove(self.output_format)
            priority.insert(0, self.output_format)
        for fmt_name in priority:
            if fmt_name in supported:
                return supported[fmt_name], fmt_name

        # Fallback: inspect current format from driver if ENUM_FMT was empty/custom.
        if available_formats:
            raise RuntimeError(
                f"设备 {self.device_path} 提供的像素格式暂不支持: "
                f"{[f['fourcc'] for f in available_formats]}"
            )
        return CANONICAL_FORMAT_TO_FOURCC["nv12"], "nv12"

    def _negotiate_dv_timings(self, fd: int) -> Optional[Tuple[int, int, float]]:
        if not self.sync_dv_timings:
            return None
        timings = v4l2_dv_timings()
        try:
            xioctl(fd, VIDIOC_QUERY_DV_TIMINGS, timings)
        except OSError as exc:
            if exc.errno in (errno.ENOTTY, errno.EINVAL, errno.ENODATA, errno.EOPNOTSUPP):
                return None
            if exc.errno in (errno.ENOLINK, errno.ENOLCK, errno.ERANGE, errno.EAGAIN):
                raise RuntimeError(
                    f"HDMI-IN 设备 {self.device_path} 当前无有效输入信号，等待信号锁定"
                ) from exc
            logger.warning("查询 %s DV-Timings 失败（继续尝试采集）: %s", self.device_path, exc)
            return None

        bt = timings.u.bt
        if bt.width <= 0 or bt.height <= 0:
            raise RuntimeError(f"HDMI-IN 设备 {self.device_path} 未检测到有效输入分辨率")

        try:
            xioctl(fd, VIDIOC_S_DV_TIMINGS, timings)
        except OSError as exc:
            logger.warning("设置 %s DV-Timings 失败（将尝试读取当前格式）: %s", self.device_path, exc)
        fps = compute_dv_timings_fps(timings)
        logger.info(
            "V4L2 %s 已锁定 DV-Timings: %dx%d @ %.2f fps",
            self.device_path,
            bt.width,
            bt.height,
            fps,
        )
        return int(bt.width), int(bt.height), fps

    def _negotiate_format(
        self,
        fd: int,
        dv_size: Optional[Tuple[int, int, float]],
    ) -> None:
        available = _enum_formats(fd, self._buf_type)
        cur_fmt = v4l2_format()
        cur_fmt.type = self._buf_type
        has_current = False
        try:
            xioctl(fd, VIDIOC_G_FMT, cur_fmt)
            has_current = True
        except OSError:
            pass

        # Respect HDMI locked timings or explicit capture dimensions; otherwise target size.
        if self.capture_width and self.capture_height:
            req_w = int(self.capture_width)
            req_h = int(self.capture_height)
        elif dv_size is not None:
            req_w, req_h = dv_size[0], dv_size[1]
        elif has_current:
            if self._is_mplane:
                req_w = int(cur_fmt.fmt.pix_mp.width) or self.width
                req_h = int(cur_fmt.fmt.pix_mp.height) or self.height
            else:
                req_w = int(cur_fmt.fmt.pix.width) or self.width
                req_h = int(cur_fmt.fmt.pix.height) or self.height
        else:
            req_w, req_h = self.width, self.height

        req_fourcc, _ = self._choose_pixel_format(available)

        fmt = v4l2_format()
        fmt.type = self._buf_type
        if self._is_mplane:
            fmt.fmt.pix_mp.width = req_w
            fmt.fmt.pix_mp.height = req_h
            fmt.fmt.pix_mp.pixelformat = req_fourcc
            fmt.fmt.pix_mp.field = V4L2_FIELD_ANY
        else:
            fmt.fmt.pix.width = req_w
            fmt.fmt.pix.height = req_h
            fmt.fmt.pix.pixelformat = req_fourcc
            fmt.fmt.pix.field = V4L2_FIELD_ANY

        try:
            xioctl(fd, VIDIOC_S_FMT, fmt)
        except OSError as exc:
            # Some fixed-format HDMI/ISP drivers reject S_FMT while G_FMT is already valid.
            if not has_current:
                raise RuntimeError(
                    f"设置 V4L2 采集格式失败 ({self.device_path}): {exc.strerror or exc}"
                ) from exc
            logger.warning(
                "V4L2 %s S_FMT 失败(%s)，回退使用驱动当前格式",
                self.device_path,
                exc,
            )
            fmt = cur_fmt

        if self._is_mplane:
            pix_mp = fmt.fmt.pix_mp
            actual_fourcc = int(pix_mp.pixelformat)
            canonical = FOURCC_TO_CANONICAL_FORMAT.get(actual_fourcc)
            if not canonical:
                raise RuntimeError(
                    f"V4L2 设备 {self.device_path} 协商后的像素格式不支持: "
                    f"{fourcc_to_str(actual_fourcc)}"
                )
            self._src_width = int(pix_mp.width)
            self._src_height = int(pix_mp.height)
            self._src_format = canonical
            self._num_planes = max(1, min(VIDEO_MAX_PLANES, int(pix_mp.num_planes or 1)))
            self._plane_bytesperlines = [
                int(pix_mp.plane_fmt[i].bytesperline)
                for i in range(self._num_planes)
            ]
        else:
            pix = fmt.fmt.pix
            actual_fourcc = int(pix.pixelformat)
            canonical = FOURCC_TO_CANONICAL_FORMAT.get(actual_fourcc)
            if not canonical:
                raise RuntimeError(
                    f"V4L2 设备 {self.device_path} 协商后的像素格式不支持: "
                    f"{fourcc_to_str(actual_fourcc)}"
                )
            self._src_width = int(pix.width)
            self._src_height = int(pix.height)
            self._src_format = canonical
            self._num_planes = 1
            self._plane_bytesperlines = [int(pix.bytesperline)]

        if self._src_width <= 0 or self._src_height <= 0:
            raise RuntimeError(
                f"V4L2 设备 {self.device_path} 返回无效分辨率: {self._src_width}x{self._src_height}"
            )

    def _try_set_capture_fps(self, fd: int) -> None:
        target_fps = int(self.capture_fps or 0)
        if target_fps <= 0:
            return
        parm = v4l2_streamparm()
        parm.type = self._buf_type
        parm.parm.capture.timeperframe.numerator = 1
        parm.parm.capture.timeperframe.denominator = target_fps
        try:
            xioctl(fd, VIDIOC_S_PARM, parm)
        except OSError:
            pass

    def _try_subscribe_source_change(self, fd: int) -> None:
        sub = v4l2_event_subscription()
        sub.type = V4L2_EVENT_SOURCE_CHANGE
        try:
            xioctl(fd, VIDIOC_SUBSCRIBE_EVENT, sub)
            self._event_subscribed = True
        except OSError:
            self._event_subscribed = False

    def _allocate_and_start_stream(self, fd: int) -> None:
        req = v4l2_requestbuffers()
        req.count = self.buffer_count
        req.type = self._buf_type
        req.memory = V4L2_MEMORY_MMAP
        xioctl(fd, VIDIOC_REQBUFS, req)
        if req.count < 2:
            raise RuntimeError(f"V4L2 设备 {self.device_path} 分配的内核缓冲区不足: {req.count}")

        self._mapped_buffers = []
        for idx in range(int(req.count)):
            buf = v4l2_buffer()
            buf.type = self._buf_type
            buf.memory = V4L2_MEMORY_MMAP
            buf.index = idx
            if self._is_mplane:
                planes = (v4l2_plane * self._num_planes)()
                buf.m.planes = planes
                buf.length = self._num_planes
                xioctl(fd, VIDIOC_QUERYBUF, buf)
                plane_maps: List[mmap.mmap] = []
                for p in range(self._num_planes):
                    mm = mmap.mmap(
                        fd,
                        int(planes[p].length),
                        mmap.MAP_SHARED,
                        mmap.PROT_READ | mmap.PROT_WRITE,
                        offset=int(planes[p].m.mem_offset),
                    )
                    plane_maps.append(mm)
                self._mapped_buffers.append(plane_maps)
                xioctl(fd, VIDIOC_QBUF, buf)
            else:
                xioctl(fd, VIDIOC_QUERYBUF, buf)
                mm = mmap.mmap(
                    fd,
                    int(buf.length),
                    mmap.MAP_SHARED,
                    mmap.PROT_READ | mmap.PROT_WRITE,
                    offset=int(buf.m.offset),
                )
                self._mapped_buffers.append([mm])
                xioctl(fd, VIDIOC_QBUF, buf)

        stream_type = ctypes.c_int32(self._buf_type)
        xioctl(fd, VIDIOC_STREAMON, stream_type)
        self._streaming = True

    def _initialize(self) -> bool:
        try:
            fd = os.open(self.device_path, os.O_RDWR | os.O_NONBLOCK)
            self._fd = fd

            cap = v4l2_capability()
            xioctl(fd, VIDIOC_QUERYCAP, cap)
            device_caps = _extract_effective_caps(cap)
            buf_type = _capture_buf_type_from_caps(device_caps)
            if buf_type is None or not (device_caps & V4L2_CAP_STREAMING):
                raise RuntimeError(f"设备 {self.device_path} 不支持 V4L2 流式视频采集")

            self._buf_type = buf_type
            self._is_mplane = buf_type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE
            self._driver = _cstr(cap.driver)
            self._card = _cstr(cap.card)
            self._interface_type = classify_v4l2_interface(
                self._driver, self._card, _cstr(cap.bus_info)
            )

            dv_size = self._negotiate_dv_timings(fd)
            self._negotiate_format(fd, dv_size)
            self._try_set_capture_fps(fd)
            self._try_subscribe_source_change(fd)
            self._allocate_and_start_stream(fd)

            logger.info(
                "V4L2 直读采集器已启动: device=%s (%s/%s, %s, mplane=%s) "
                "capture=%dx%d(%s) -> output=%dx%d(%s, fps=%s, buffers=%d)",
                self.device_path,
                self._driver,
                self._card,
                self._interface_type,
                self._is_mplane,
                self._src_width,
                self._src_height,
                self._src_format,
                self.width,
                self.height,
                self.output_format,
                self.output_fps or "unlimited",
                len(self._mapped_buffers),
            )

            self._running = True
            self._reader_thread = threading.Thread(
                target=self._capture_loop,
                name=f"v4l2-capture-{self.decoder_id}",
                daemon=True,
            )
            self._reader_thread.start()
            return True
        except Exception as exc:
            logger.error("初始化 V4L2 采集器失败 (%s): %s", self.device_path, exc)
            self._cleanup()
            return False

    def _drain_source_change_event(self, fd: int) -> bool:
        ev = v4l2_event()
        try:
            xioctl(fd, VIDIOC_DQEVENT, ev)
        except OSError:
            return False
        if ev.type == V4L2_EVENT_SOURCE_CHANGE:
            logger.warning(
                "V4L2 设备 %s 检测到信号源/分辨率变化 (changes=%#x)，停止当前采集以触发重协商",
                self.device_path,
                int(ev.u.src_change.changes),
            )
            self._stop_reason = "source_change"
            return True
        return False

    def _capture_loop(self) -> None:
        fd = self._fd
        if fd is None:
            self._running = False
            return

        min_interval = (1.0 / self.output_fps) if self.output_fps > 0 else 0.0
        last_emit_time = 0.0
        last_frame_monotonic = time.monotonic()

        while self._running:
            try:
                xlist = [fd] if self._event_subscribed else []
                readable, _, exceptional = select.select([fd], [], xlist, 1.0)
            except (OSError, ValueError) as exc:
                if self._running:
                    logger.error("V4L2 select 异常 (%s): %s", self.device_path, exc)
                break

            if exceptional and self._drain_source_change_event(fd):
                break

            if not readable:
                idle_sec = time.monotonic() - last_frame_monotonic
                if idle_sec >= self.read_timeout_seconds:
                    logger.warning(
                        "V4L2 设备 %s 连续 %.1f 秒未收到帧，退出采集以触发重连",
                        self.device_path,
                        idle_sec,
                    )
                    self._stop_reason = "timeout"
                    break
                continue

            buf = v4l2_buffer()
            buf.type = self._buf_type
            buf.memory = V4L2_MEMORY_MMAP
            planes_arr = None
            if self._is_mplane:
                planes_arr = (v4l2_plane * self._num_planes)()
                buf.m.planes = planes_arr
                buf.length = self._num_planes

            try:
                xioctl(fd, VIDIOC_DQBUF, buf)
            except OSError as exc:
                if exc.errno == errno.EAGAIN:
                    continue
                if self._running:
                    logger.error("V4L2 DQBUF 失败 (%s): %s", self.device_path, exc)
                break

            now = time.monotonic()
            last_frame_monotonic = now
            requeue_failed = False
            try:
                should_emit = (
                    min_interval <= 0.0
                    or last_emit_time == 0.0
                    or (now - last_emit_time) >= min_interval
                )
                if should_emit:
                    buf_idx = int(buf.index)
                    plane_maps = self._mapped_buffers[buf_idx]
                    plane_views = []
                    if self._is_mplane and planes_arr is not None:
                        for p in range(self._num_planes):
                            offset = int(planes_arr[p].data_offset)
                            used = int(planes_arr[p].bytesused)
                            mm = plane_maps[p]
                            end = used if used > offset else len(mm)
                            plane_views.append(memoryview(mm)[offset:end])
                    else:
                        mm = plane_maps[0]
                        used = int(buf.bytesused)
                        end = used if used > 0 else len(mm)
                        plane_views.append(memoryview(mm)[:end])

                    try:
                        frame = convert_v4l2_frame(
                            plane_views,
                            src_format=self._src_format,
                            src_width=self._src_width,
                            src_height=self._src_height,
                            dst_width=self.width,
                            dst_height=self.height,
                            output_format=self.output_format,
                            bytesperlines=self._plane_bytesperlines,
                        )
                    finally:
                        for view in plane_views:
                            view.release()

                    self._enqueue_decoded_frame(frame)
                    last_emit_time = now
            except Exception as exc:
                if self._running:
                    logger.warning("V4L2 帧转换失败 (%s): %s", self.device_path, exc)
            finally:
                try:
                    xioctl(fd, VIDIOC_QBUF, buf)
                except OSError as exc:
                    requeue_failed = True
                    if self._running:
                        logger.error("V4L2 QBUF 归还失败 (%s): %s", self.device_path, exc)
            if requeue_failed:
                break

        self._running = False
        logger.info("V4L2 采集线程已退出 (%s)", self.device_path)

    def is_running(self) -> bool:
        return bool(
            self._running
            and self._reader_thread is not None
            and self._reader_thread.is_alive()
        )

    @property
    def returncode(self):
        return None if self.is_running() else 1

    def send_packet(self, data: bytes):
        raise RuntimeError("V4L2 直读采集器不接受外部编码数据包")

    def get_frame(self, timeout: float = 1.0) -> Optional[np.ndarray]:
        try:
            item = self.output_queue.get(timeout=timeout)
            return self._unwrap_decoded_frame(item).image
        except queue.Empty:
            return None

    def _cleanup(self) -> None:
        with self._cleanup_lock:
            self._running = False
            thread = self._reader_thread
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=2.0)
            self._reader_thread = None

            fd = self._fd
            self._fd = None
            if fd is not None:
                if self._streaming:
                    try:
                        stream_type = ctypes.c_int32(self._buf_type)
                        xioctl(fd, VIDIOC_STREAMOFF, stream_type)
                    except OSError:
                        pass
                    self._streaming = False

                for plane_maps in self._mapped_buffers:
                    for mm in plane_maps:
                        try:
                            mm.close()
                        except Exception:
                            pass
                self._mapped_buffers = []

                try:
                    req = v4l2_requestbuffers()
                    req.count = 0
                    req.type = self._buf_type
                    req.memory = V4L2_MEMORY_MMAP
                    xioctl(fd, VIDIOC_REQBUFS, req)
                except OSError:
                    pass

                try:
                    os.close(fd)
                except OSError:
                    pass
            else:
                for plane_maps in self._mapped_buffers:
                    for mm in plane_maps:
                        try:
                            mm.close()
                        except Exception:
                            pass
                self._mapped_buffers = []


class FFmpegV4L2CaptureDecoder(AsyncFFmpegDecoder):
    """FFmpeg `-f v4l2` capture decoder (suited for single-planar USB MJPEG + RKMPP)."""

    _FFMPEG_INPUT_FORMAT_MAP = {
        "nv12": "nv12",
        "nv21": "nv21",
        "yuyv": "yuyv422",
        "uyvy": "uyvy422",
        "bgr24": "bgr24",
        "rgb24": "rgb24",
        "yuv420p": "yuv420p",
        "mjpeg": "mjpeg",
    }

    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        device_path = validate_v4l2_device_path(
            kwargs.get("device_path") or kwargs.get("input_url") or ""
        )
        kwargs = dict(kwargs)
        kwargs["input_url"] = device_path
        self.device_path = device_path
        self.requested_pixel_format = str(kwargs.get("pixel_format") or "auto").strip().lower()
        self.capture_width = kwargs.get("capture_width")
        self.capture_height = kwargs.get("capture_height")
        self.capture_fps = kwargs.get("capture_fps")
        super().__init__(decoder_id=decoder_id, width=width, height=height, **kwargs)

    def _build_ffmpeg_command(self) -> list:
        input_args: List[str] = [
            "-f", "v4l2",
            "-fflags", "nobuffer",
            "-flags", "low_delay",
        ]
        ffmpeg_in_fmt = self._FFMPEG_INPUT_FORMAT_MAP.get(self.requested_pixel_format)
        if ffmpeg_in_fmt:
            input_args.extend(["-input_format", ffmpeg_in_fmt])
        if self.capture_width and self.capture_height:
            input_args.extend(["-video_size", f"{int(self.capture_width)}x{int(self.capture_height)}"])
        if self.capture_fps:
            input_args.extend(["-framerate", str(int(self.capture_fps))])

        use_rkmpp_mjpeg = (
            self.requested_pixel_format == "mjpeg"
            and probe_rkmpp_mjpeg_available()
        )
        if use_rkmpp_mjpeg:
            input_args.extend(["-hwaccel", "rkmpp", "-hwaccel_output_format", "drm_prime", "-c:v", "mjpeg_rkmpp"])

        input_args.extend(["-i", self.device_path])

        filters: List[str] = []
        output_fps = max(0.0, float(self.config.get("output_fps") or 0.0))
        if output_fps > 0:
            fps_value = int(output_fps) if output_fps.is_integer() else output_fps
            filters.append(f"fps={fps_value}")

        use_rga = (
            use_rkmpp_mjpeg
            and self.output_format == "nv12"
            and self.width % 2 == 0
            and self.height % 2 == 0
            and probe_rkrga_available()
        )
        if use_rga:
            filters.extend([
                f"scale_rkrga=w={self.width}:h={self.height}:format=nv12:afbc=0",
                "hwdownload",
                "format=nv12",
            ])
        elif use_rkmpp_mjpeg:
            filters.extend(["hwdownload", f"format={self.output_format}"])

        output_args: List[str] = [
            "-map", "0:v:0",
            "-an",
            "-dn",
            *self._filter_thread_args(),
        ]
        if filters:
            output_args.extend(["-vf", ",".join(filters)])
        output_args.extend([
            "-f", "rawvideo",
            "-pix_fmt", self.output_format,
        ])
        if not use_rga:
            output_args.extend(["-s", f"{self.width}x{self.height}"])

        return [
            "ffmpeg",
            *self._global_ffmpeg_args(),
            *input_args,
            *output_args,
            "pipe:1",
        ]


class AutoV4L2CaptureDecoder(BaseDecoder):
    """Selects the optimal V4L2 capture engine automatically with fallback.

    - Multi-planar nodes (RK3588/RK3576 HDMI-IN / MIPI-CSI) -> `V4L2MmapCaptureDecoder`
    - Single-planar MJPEG with hardware `mjpeg_rkmpp` -> `FFmpegV4L2CaptureDecoder`
      (automatically falls back to `V4L2MmapCaptureDecoder` on init failure)
    - All other single-planar nodes (NV12/YUYV/BGR24/etc.) -> `V4L2MmapCaptureDecoder`
    """

    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        self._delegate: Optional[BaseDecoder] = None
        self._init_kwargs = dict(kwargs)
        super().__init__(decoder_id=decoder_id, width=width, height=height, **kwargs)

    def _select_backend(self) -> str:
        requested = str(self._init_kwargs.get("capture_backend") or "auto").strip().lower()
        if requested in ("v4l2_mmap", "ffmpeg_v4l2"):
            return requested

        device_path = self._init_kwargs.get("device_path") or self._init_kwargs.get("input_url") or ""
        requested_fmt = str(self._init_kwargs.get("pixel_format") or "auto").strip().lower()
        try:
            probe = probe_v4l2_device(device_path)
        except Exception:
            return "v4l2_mmap"

        if not probe.get("success"):
            return "v4l2_mmap"

        if probe.get("is_mplane") or probe.get("dv_timings_supported"):
            return "v4l2_mmap"

        supported_formats = probe.get("supported_pixel_formats") or []
        wants_mjpeg = requested_fmt == "mjpeg" or (
            requested_fmt == "auto" and supported_formats == ["mjpeg"]
        )
        if wants_mjpeg and probe_rkmpp_mjpeg_available():
            return "ffmpeg_v4l2"
        return "v4l2_mmap"

    def _initialize(self) -> bool:
        backend = self._select_backend()
        kwargs = dict(self._init_kwargs)
        if backend == "ffmpeg_v4l2":
            delegate = FFmpegV4L2CaptureDecoder(self.decoder_id, self.width, self.height, **kwargs)
            if delegate.initialize():
                self._delegate = delegate
                return True
            logger.warning("FFmpeg V4L2 采集初始化失败，回退至原生 V4L2 mmap 采集")
            delegate.close()

        delegate = V4L2MmapCaptureDecoder(self.decoder_id, self.width, self.height, **kwargs)
        if delegate.initialize():
            self._delegate = delegate
            return True
        delegate.close()
        return False

    def is_running(self) -> bool:
        return bool(self._delegate is not None and self._delegate.is_running())

    @property
    def returncode(self):
        return None if self._delegate is None else getattr(self._delegate, "returncode", None)

    def send_packet(self, data: bytes):
        if self._delegate is not None:
            return self._delegate.send_packet(data)
        raise RuntimeError("V4L2 直读采集器未初始化")

    def get_frame(self, timeout: float = 1.0) -> Optional[np.ndarray]:
        if self._delegate is None:
            return None
        return self._delegate.get_frame(timeout=timeout)

    def get_pending_frames(self, timeout: float = 0.5):
        if self._delegate is None:
            return []
        return self._delegate.get_pending_frames(timeout=timeout)

    def get_frame_with_metrics(self, timeout: float = 1.0):
        if self._delegate is None:
            return None
        return self._delegate.get_frame_with_metrics(timeout=timeout)

    def get_statistics(self) -> dict:
        if self._delegate is not None:
            return self._delegate.get_statistics()
        return super().get_statistics()

    def _cleanup(self) -> None:
        if self._delegate is not None:
            self._delegate.close()
            self._delegate = None
