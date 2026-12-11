"""Native Linux V4L2 device discovery, probing, and frame conversion helpers.

Supports both single-planar (USB UVC) and multi-planar (RK3588/RK3576 HDMI-IN
`rk_hdmirx`, MIPI-CSI `rkisp`/`rkcif`) video capture nodes directly via Linux
V4L2 ioctls, without requiring external `v4l-utils` or GStreamer packages.
"""

from __future__ import annotations

import ctypes
import errno
import glob
import os
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from app.core.cv2_compat import cv2, require_cv2
from app.core.frame_utils import normalize_pixel_format
from app.core.video_source_types import (
    canonicalize_v4l2_device_path,
    validate_v4l2_device_path,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Linux V4L2 constants & 64-bit LP64 ABI structures (aarch64 / x86_64)
# ---------------------------------------------------------------------------

_IOC_NONE = 0
_IOC_WRITE = 1
_IOC_READ = 2
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = 8
_IOC_SIZESHIFT = 16
_IOC_DIRSHIFT = 30


def _ioc(direction: int, ioc_type: str, nr: int, size: int) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (ord(ioc_type) << _IOC_TYPESHIFT)
        | (nr << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


def _ior(ioc_type: str, nr: int, struct_type: Any) -> int:
    return _ioc(_IOC_READ, ioc_type, nr, ctypes.sizeof(struct_type))


def _iow(ioc_type: str, nr: int, struct_type: Any) -> int:
    return _ioc(_IOC_WRITE, ioc_type, nr, ctypes.sizeof(struct_type))


def _iowr(ioc_type: str, nr: int, struct_type: Any) -> int:
    return _ioc(_IOC_READ | _IOC_WRITE, ioc_type, nr, ctypes.sizeof(struct_type))


def v4l2_fourcc(a: str, b: str, c: str, d: str) -> int:
    return ord(a) | (ord(b) << 8) | (ord(c) << 16) | (ord(d) << 24)


def fourcc_to_str(code: int) -> str:
    chars = [
        chr((code >> shift) & 0xFF)
        for shift in (0, 8, 16, 24)
    ]
    return "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in chars)


V4L2_BUF_TYPE_VIDEO_CAPTURE = 1
V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE = 9

V4L2_MEMORY_MMAP = 1
V4L2_FIELD_ANY = 0
V4L2_FIELD_NONE = 1

V4L2_CAP_VIDEO_CAPTURE = 0x00000001
V4L2_CAP_VIDEO_CAPTURE_MPLANE = 0x00001000
V4L2_CAP_VIDEO_M2M_MPLANE = 0x00004000
V4L2_CAP_VIDEO_M2M = 0x00008000
V4L2_CAP_STREAMING = 0x04000000
V4L2_CAP_META_CAPTURE = 0x00800000
V4L2_CAP_DEVICE_CAPS = 0x80000000

V4L2_FRMSIZE_TYPE_DISCRETE = 1
V4L2_FRMSIZE_TYPE_CONTINUOUS = 2
V4L2_FRMSIZE_TYPE_STEPWISE = 3

V4L2_FRMIVAL_TYPE_DISCRETE = 1
V4L2_FRMIVAL_TYPE_CONTINUOUS = 2
V4L2_FRMIVAL_TYPE_STEPWISE = 3

V4L2_DV_BT_656_1120 = 0
V4L2_DV_FL_REDUCED_FPS = 1 << 7

V4L2_EVENT_SOURCE_CHANGE = 5
V4L2_EVENT_SRC_CH_RESOLUTION = 1 << 0
VIDEO_MAX_PLANES = 8

V4L2_PIX_FMT_NV12 = v4l2_fourcc("N", "V", "1", "2")
V4L2_PIX_FMT_NV21 = v4l2_fourcc("N", "V", "2", "1")
V4L2_PIX_FMT_NV16 = v4l2_fourcc("N", "V", "1", "6")
V4L2_PIX_FMT_NV24 = v4l2_fourcc("N", "V", "2", "4")
V4L2_PIX_FMT_YUV420 = v4l2_fourcc("Y", "U", "1", "2")
V4L2_PIX_FMT_YUYV = v4l2_fourcc("Y", "U", "Y", "V")
V4L2_PIX_FMT_UYVY = v4l2_fourcc("U", "Y", "V", "Y")
V4L2_PIX_FMT_BGR24 = v4l2_fourcc("B", "G", "R", "3")
V4L2_PIX_FMT_RGB24 = v4l2_fourcc("R", "G", "B", "3")
V4L2_PIX_FMT_MJPEG = v4l2_fourcc("M", "J", "P", "G")
V4L2_PIX_FMT_JPEG = v4l2_fourcc("J", "P", "E", "G")

FOURCC_TO_CANONICAL_FORMAT: Dict[int, str] = {
    V4L2_PIX_FMT_NV12: "nv12",
    V4L2_PIX_FMT_NV21: "nv21",
    V4L2_PIX_FMT_NV16: "nv16",
    V4L2_PIX_FMT_NV24: "nv24",
    V4L2_PIX_FMT_YUV420: "yuv420p",
    V4L2_PIX_FMT_YUYV: "yuyv",
    V4L2_PIX_FMT_UYVY: "uyvy",
    V4L2_PIX_FMT_BGR24: "bgr24",
    V4L2_PIX_FMT_RGB24: "rgb24",
    V4L2_PIX_FMT_MJPEG: "mjpeg",
    V4L2_PIX_FMT_JPEG: "mjpeg",
}

CANONICAL_FORMAT_TO_FOURCC: Dict[str, int] = {
    "nv12": V4L2_PIX_FMT_NV12,
    "nv21": V4L2_PIX_FMT_NV21,
    "nv16": V4L2_PIX_FMT_NV16,
    "nv24": V4L2_PIX_FMT_NV24,
    "yuv420p": V4L2_PIX_FMT_YUV420,
    "yuyv": V4L2_PIX_FMT_YUYV,
    "uyvy": V4L2_PIX_FMT_UYVY,
    "bgr24": V4L2_PIX_FMT_BGR24,
    "rgb24": V4L2_PIX_FMT_RGB24,
    "mjpeg": V4L2_PIX_FMT_MJPEG,
}

# Preferred native capture formats in descending efficiency order (NV12 zero-copy first)
DEFAULT_PIXEL_FORMAT_PRIORITY: Tuple[str, ...] = (
    "nv12",
    "nv21",
    "yuv420p",
    "yuyv",
    "uyvy",
    "bgr24",
    "rgb24",
    "nv16",
    "nv24",
    "mjpeg",
)


class v4l2_capability(ctypes.Structure):
    _fields_ = [
        ("driver", ctypes.c_ubyte * 16),
        ("card", ctypes.c_ubyte * 32),
        ("bus_info", ctypes.c_ubyte * 32),
        ("version", ctypes.c_uint32),
        ("capabilities", ctypes.c_uint32),
        ("device_caps", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 3),
    ]


class v4l2_fmtdesc(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("description", ctypes.c_ubyte * 32),
        ("pixelformat", ctypes.c_uint32),
        ("mbus_code", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 3),
    ]


class v4l2_fract(ctypes.Structure):
    _fields_ = [
        ("numerator", ctypes.c_uint32),
        ("denominator", ctypes.c_uint32),
    ]


class v4l2_frmsize_discrete(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
    ]


class v4l2_frmsize_stepwise(ctypes.Structure):
    _fields_ = [
        ("min_width", ctypes.c_uint32),
        ("max_width", ctypes.c_uint32),
        ("step_width", ctypes.c_uint32),
        ("min_height", ctypes.c_uint32),
        ("max_height", ctypes.c_uint32),
        ("step_height", ctypes.c_uint32),
    ]


class _v4l2_frmsize_union(ctypes.Union):
    _fields_ = [
        ("discrete", v4l2_frmsize_discrete),
        ("stepwise", v4l2_frmsize_stepwise),
    ]


class v4l2_frmsizeenum(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("pixel_format", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("u", _v4l2_frmsize_union),
        ("reserved", ctypes.c_uint32 * 2),
    ]


class v4l2_frmival_stepwise(ctypes.Structure):
    _fields_ = [
        ("min", v4l2_fract),
        ("max", v4l2_fract),
        ("step", v4l2_fract),
    ]


class _v4l2_frmival_union(ctypes.Union):
    _fields_ = [
        ("discrete", v4l2_fract),
        ("stepwise", v4l2_frmival_stepwise),
    ]


class v4l2_frmivalenum(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("pixel_format", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("u", _v4l2_frmival_union),
        ("reserved", ctypes.c_uint32 * 2),
    ]


class v4l2_pix_format(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("pixelformat", ctypes.c_uint32),
        ("field", ctypes.c_uint32),
        ("bytesperline", ctypes.c_uint32),
        ("sizeimage", ctypes.c_uint32),
        ("colorspace", ctypes.c_uint32),
        ("priv", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("ycbcr_enc", ctypes.c_uint32),
        ("quantization", ctypes.c_uint32),
        ("xfer_func", ctypes.c_uint32),
    ]


class v4l2_plane_pix_format(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("sizeimage", ctypes.c_uint32),
        ("bytesperline", ctypes.c_uint32),
        ("reserved", ctypes.c_uint16 * 6),
    ]


class v4l2_pix_format_mplane(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("pixelformat", ctypes.c_uint32),
        ("field", ctypes.c_uint32),
        ("colorspace", ctypes.c_uint32),
        ("plane_fmt", v4l2_plane_pix_format * VIDEO_MAX_PLANES),
        ("num_planes", ctypes.c_uint8),
        ("flags", ctypes.c_uint8),
        ("ycbcr_enc", ctypes.c_uint8),
        ("quantization", ctypes.c_uint8),
        ("xfer_func", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 7),
    ]


class _v4l2_format_union(ctypes.Union):
    _fields_ = [
        ("pix", v4l2_pix_format),
        ("pix_mp", v4l2_pix_format_mplane),
        # Match kernel v4l2_window pointer alignment on 64-bit Linux (offset 8, total 208).
        ("_align_ptr", ctypes.c_void_p),
        ("raw_data", ctypes.c_ubyte * 200),
    ]


class v4l2_format(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("fmt", _v4l2_format_union),
    ]


class v4l2_captureparm(ctypes.Structure):
    _fields_ = [
        ("capability", ctypes.c_uint32),
        ("capturemode", ctypes.c_uint32),
        ("timeperframe", v4l2_fract),
        ("extendedmode", ctypes.c_uint32),
        ("readbuffers", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 4),
    ]


class _v4l2_streamparm_union(ctypes.Union):
    _fields_ = [
        ("capture", v4l2_captureparm),
        ("raw_data", ctypes.c_ubyte * 200),
    ]


class v4l2_streamparm(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("parm", _v4l2_streamparm_union),
    ]


class v4l2_bt_timings(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("interlaced", ctypes.c_uint32),
        ("polarities", ctypes.c_uint32),
        ("pixelclock", ctypes.c_uint64),
        ("hfrontporch", ctypes.c_uint32),
        ("hsync", ctypes.c_uint32),
        ("hbackporch", ctypes.c_uint32),
        ("vfrontporch", ctypes.c_uint32),
        ("vsync", ctypes.c_uint32),
        ("vbackporch", ctypes.c_uint32),
        ("il_vfrontporch", ctypes.c_uint32),
        ("il_vsync", ctypes.c_uint32),
        ("il_vbackporch", ctypes.c_uint32),
        ("standards", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("picture_aspect", v4l2_fract),
        ("cea861_vic", ctypes.c_uint8),
        ("hdmi_vic", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 46),
    ]


class _v4l2_dv_timings_union(ctypes.Union):
    _pack_ = 1
    _fields_ = [
        ("bt", v4l2_bt_timings),
        ("reserved", ctypes.c_uint32 * 32),
    ]


class v4l2_dv_timings(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("u", _v4l2_dv_timings_union),
    ]


class v4l2_requestbuffers(ctypes.Structure):
    _fields_ = [
        ("count", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("memory", ctypes.c_uint32),
        ("capabilities", ctypes.c_uint32),
        ("flags", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


class _v4l2_plane_m(ctypes.Union):
    _fields_ = [
        ("mem_offset", ctypes.c_uint32),
        ("userptr", ctypes.c_ulong),
        ("fd", ctypes.c_int32),
    ]


class v4l2_plane(ctypes.Structure):
    _fields_ = [
        ("bytesused", ctypes.c_uint32),
        ("length", ctypes.c_uint32),
        ("m", _v4l2_plane_m),
        ("data_offset", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 11),
    ]


class _timeval(ctypes.Structure):
    _fields_ = [
        ("tv_sec", ctypes.c_long),
        ("tv_usec", ctypes.c_long),
    ]


class _timespec(ctypes.Structure):
    _fields_ = [
        ("tv_sec", ctypes.c_long),
        ("tv_nsec", ctypes.c_long),
    ]


class v4l2_timecode(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("frames", ctypes.c_uint8),
        ("seconds", ctypes.c_uint8),
        ("minutes", ctypes.c_uint8),
        ("hours", ctypes.c_uint8),
        ("userbits", ctypes.c_uint8 * 4),
    ]


class _v4l2_buffer_m(ctypes.Union):
    _fields_ = [
        ("offset", ctypes.c_uint32),
        ("userptr", ctypes.c_ulong),
        ("planes", ctypes.POINTER(v4l2_plane)),
        ("fd", ctypes.c_int32),
    ]


class v4l2_buffer(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("bytesused", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("field", ctypes.c_uint32),
        ("timestamp", _timeval),
        ("timecode", v4l2_timecode),
        ("sequence", ctypes.c_uint32),
        ("memory", ctypes.c_uint32),
        ("m", _v4l2_buffer_m),
        ("length", ctypes.c_uint32),
        ("reserved2", ctypes.c_uint32),
        ("request_fd", ctypes.c_int32),
    ]


class v4l2_event_subscription(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("id", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 5),
    ]


class v4l2_event_src_change(ctypes.Structure):
    _fields_ = [
        ("changes", ctypes.c_uint32),
    ]


class _v4l2_event_union(ctypes.Union):
    _fields_ = [
        ("src_change", v4l2_event_src_change),
        ("_align64", ctypes.c_uint64 * 8),
        ("data", ctypes.c_ubyte * 64),
    ]


class v4l2_event(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("u", _v4l2_event_union),
        ("pending", ctypes.c_uint32),
        ("sequence", ctypes.c_uint32),
        ("timestamp", _timespec),
        ("id", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 8),
    ]


VIDIOC_QUERYCAP = _ior("V", 0, v4l2_capability)
VIDIOC_ENUM_FMT = _iowr("V", 2, v4l2_fmtdesc)
VIDIOC_G_FMT = _iowr("V", 4, v4l2_format)
VIDIOC_S_FMT = _iowr("V", 5, v4l2_format)
VIDIOC_REQBUFS = _iowr("V", 8, v4l2_requestbuffers)
VIDIOC_QUERYBUF = _iowr("V", 9, v4l2_buffer)
VIDIOC_QBUF = _iowr("V", 15, v4l2_buffer)
VIDIOC_DQBUF = _iowr("V", 17, v4l2_buffer)
VIDIOC_STREAMON = _iow("V", 18, ctypes.c_int32)
VIDIOC_STREAMOFF = _iow("V", 19, ctypes.c_int32)
VIDIOC_G_PARM = _iowr("V", 21, v4l2_streamparm)
VIDIOC_S_PARM = _iowr("V", 22, v4l2_streamparm)
VIDIOC_ENUM_FRAMESIZES = _iowr("V", 74, v4l2_frmsizeenum)
VIDIOC_ENUM_FRAMEINTERVALS = _iowr("V", 75, v4l2_frmivalenum)
VIDIOC_S_DV_TIMINGS = _iowr("V", 87, v4l2_dv_timings)
VIDIOC_G_DV_TIMINGS = _iowr("V", 88, v4l2_dv_timings)
VIDIOC_DQEVENT = _ior("V", 89, v4l2_event)
VIDIOC_SUBSCRIBE_EVENT = _iow("V", 90, v4l2_event_subscription)
VIDIOC_QUERY_DV_TIMINGS = _ior("V", 99, v4l2_dv_timings)


def _cstr(buf: Any) -> str:
    return bytes(buf).split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()


def xioctl(fd: int, request: int, arg: Any) -> int:
    if fcntl is None:  # pragma: no cover
        raise OSError(errno.ENOSYS, "V4L2 ioctl requires Linux")
    while True:
        try:
            return fcntl.ioctl(fd, request, arg)
        except InterruptedError:
            continue
        except OSError as exc:
            if exc.errno == errno.EINTR:
                continue
            raise


def classify_v4l2_interface(driver: str, card: str, bus_info: str = "") -> str:
    combined = f"{driver} {card} {bus_info}".lower()
    if "hdmirx" in combined or "hdmi_rx" in combined or "hdmi-in" in combined or "hdmi in" in combined:
        return "HDMI-IN"
    if any(token in combined for token in ("rkisp", "rkcif", "mipi", "csi", "isp_mainpath", "isp_selfpath")):
        return "MIPI-CSI"
    if "uvc" in combined or "usb-" in combined:
        return "USB"
    return "V4L2"


def compute_dv_timings_fps(timings: v4l2_dv_timings) -> float:
    bt = timings.u.bt
    total_w = bt.width + bt.hfrontporch + bt.hsync + bt.hbackporch
    total_h = bt.height + bt.vfrontporch + bt.vsync + bt.vbackporch
    if bt.interlaced:
        total_h += bt.il_vfrontporch + bt.il_vsync + bt.il_vbackporch
    if total_w <= 0 or total_h <= 0 or bt.pixelclock <= 0:
        return 0.0
    fps = float(bt.pixelclock) / float(total_w * total_h)
    if bt.flags & V4L2_DV_FL_REDUCED_FPS:
        fps = fps * 1000.0 / 1001.0
    return round(fps, 2)


def _collect_stable_symlinks() -> Dict[str, Dict[str, str]]:
    """Map real /dev/videoX path -> {'by_path': ..., 'by_id': ...}."""
    mapping: Dict[str, Dict[str, str]] = {}
    for bucket, pattern in (
        ("by_path", "/dev/v4l/by-path/*"),
        ("by_id", "/dev/v4l/by-id/*"),
    ):
        for link in sorted(glob.glob(pattern)):
            real = canonicalize_v4l2_device_path(link)
            if real:
                mapping.setdefault(real, {})[bucket] = link
    return mapping


def _natural_video_sort_key(path: str) -> Tuple[int, str]:
    match = re.search(r"video(\d+)$", path)
    if match:
        return (int(match.group(1)), path)
    return (10**9, path)


def _extract_effective_caps(cap: v4l2_capability) -> int:
    if cap.capabilities & V4L2_CAP_DEVICE_CAPS:
        return int(cap.device_caps)
    return int(cap.capabilities)


def _capture_buf_type_from_caps(device_caps: int) -> Optional[int]:
    # Filter out M2M codecs (video-dec0 / video-enc0) and metadata-only nodes.
    if device_caps & (V4L2_CAP_VIDEO_M2M | V4L2_CAP_VIDEO_M2M_MPLANE):
        return None
    if device_caps & V4L2_CAP_VIDEO_CAPTURE_MPLANE:
        return V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE
    if device_caps & V4L2_CAP_VIDEO_CAPTURE:
        return V4L2_BUF_TYPE_VIDEO_CAPTURE
    return None


def _enum_formats(fd: int, buf_type: int) -> List[Dict[str, Any]]:
    formats: List[Dict[str, Any]] = []
    seen: set[int] = set()
    index = 0
    while index < 64:
        desc = v4l2_fmtdesc()
        desc.index = index
        desc.type = buf_type
        try:
            xioctl(fd, VIDIOC_ENUM_FMT, desc)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.ENOTTY):
                break
            break
        index += 1
        fourcc = int(desc.pixelformat)
        if fourcc in seen:
            continue
        seen.add(fourcc)
        canonical = FOURCC_TO_CANONICAL_FORMAT.get(fourcc)
        formats.append({
            "fourcc": fourcc_to_str(fourcc),
            "fourcc_int": fourcc,
            "canonical": canonical,
            "description": _cstr(desc.description),
            "supported": canonical is not None,
        })
    return formats


def _enum_frame_sizes(fd: int, pixelformat: int, limit: int = 8) -> List[Dict[str, Any]]:
    sizes: List[Dict[str, Any]] = []
    index = 0
    while index < limit:
        fse = v4l2_frmsizeenum()
        fse.index = index
        fse.pixel_format = pixelformat
        try:
            xioctl(fd, VIDIOC_ENUM_FRAMESIZES, fse)
        except OSError:
            break
        index += 1
        if fse.type == V4L2_FRMSIZE_TYPE_DISCRETE:
            sizes.append({
                "type": "discrete",
                "width": int(fse.u.discrete.width),
                "height": int(fse.u.discrete.height),
            })
        elif fse.type in (V4L2_FRMSIZE_TYPE_STEPWISE, V4L2_FRMSIZE_TYPE_CONTINUOUS):
            sizes.append({
                "type": "stepwise",
                "min_width": int(fse.u.stepwise.min_width),
                "max_width": int(fse.u.stepwise.max_width),
                "min_height": int(fse.u.stepwise.min_height),
                "max_height": int(fse.u.stepwise.max_height),
            })
            break
        else:
            break
    return sizes


def _query_current_format(fd: int, buf_type: int) -> Dict[str, Any]:
    fmt = v4l2_format()
    fmt.type = buf_type
    try:
        xioctl(fd, VIDIOC_G_FMT, fmt)
    except OSError:
        return {}
    if buf_type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE:
        pix = fmt.fmt.pix_mp
        fourcc = int(pix.pixelformat)
        return {
            "width": int(pix.width),
            "height": int(pix.height),
            "pixelformat": fourcc_to_str(fourcc),
            "canonical_format": FOURCC_TO_CANONICAL_FORMAT.get(fourcc),
            "num_planes": int(pix.num_planes),
        }
    pix = fmt.fmt.pix
    fourcc = int(pix.pixelformat)
    return {
        "width": int(pix.width),
        "height": int(pix.height),
        "pixelformat": fourcc_to_str(fourcc),
        "canonical_format": FOURCC_TO_CANONICAL_FORMAT.get(fourcc),
        "num_planes": 1,
    }


def _query_current_fps(fd: int, buf_type: int) -> float:
    parm = v4l2_streamparm()
    parm.type = buf_type
    try:
        xioctl(fd, VIDIOC_G_PARM, parm)
    except OSError:
        return 0.0
    num = int(parm.parm.capture.timeperframe.numerator)
    den = int(parm.parm.capture.timeperframe.denominator)
    if num > 0 and den > 0:
        return round(float(den) / float(num), 2)
    return 0.0


def _query_dv_timings_info(fd: int) -> Dict[str, Any]:
    timings = v4l2_dv_timings()
    try:
        xioctl(fd, VIDIOC_QUERY_DV_TIMINGS, timings)
        bt = timings.u.bt
        return {
            "supported": True,
            "signal_locked": bool(bt.width > 0 and bt.height > 0),
            "width": int(bt.width),
            "height": int(bt.height),
            "fps": compute_dv_timings_fps(timings),
            "interlaced": bool(bt.interlaced),
        }
    except OSError as exc:
        if exc.errno in (errno.ENOLINK, errno.ENOLCK, errno.ERANGE, errno.EAGAIN):
            return {
                "supported": True,
                "signal_locked": False,
                "width": 0,
                "height": 0,
                "fps": 0.0,
                "interlaced": False,
            }
        if exc.errno in (errno.ENOTTY, errno.ENODATA, errno.EINVAL, errno.EOPNOTSUPP):
            return {"supported": False}
        return {"supported": False}


def probe_v4l2_device(device_path: str) -> Dict[str, Any]:
    """Probe a single V4L2 video capture node and return capabilities & signal info."""
    validated = validate_v4l2_device_path(device_path)
    if sys.platform != "linux":
        return {
            "success": False,
            "path": validated,
            "error": "V4L2 本地视频采集仅支持 Linux 平台",
        }
    if not os.path.exists(validated):
        return {
            "success": False,
            "path": validated,
            "error": f"设备节点不存在: {validated}",
        }

    symlinks = _collect_stable_symlinks()
    real_path = canonicalize_v4l2_device_path(validated)

    try:
        fd = os.open(validated, os.O_RDWR | os.O_NONBLOCK)
    except PermissionError:
        return {
            "success": False,
            "path": validated,
            "error": f"无权限访问设备 {validated}，请检查容器设备映射或权限配置",
        }
    except OSError as exc:
        return {
            "success": False,
            "path": validated,
            "error": f"无法打开设备 {validated}: {exc.strerror or exc}",
        }

    try:
        cap = v4l2_capability()
        try:
            xioctl(fd, VIDIOC_QUERYCAP, cap)
        except OSError as exc:
            return {
                "success": False,
                "path": validated,
                "error": f"{validated} 不是有效的 V4L2 设备: {exc.strerror or exc}",
            }

        device_caps = _extract_effective_caps(cap)
        buf_type = _capture_buf_type_from_caps(device_caps)
        if buf_type is None:
            return {
                "success": False,
                "path": validated,
                "error": f"{validated} 不是视频采集节点（可能是编解码器或元数据节点）",
            }
        if not (device_caps & V4L2_CAP_STREAMING):
            return {
                "success": False,
                "path": validated,
                "error": f"{validated} 不支持 V4L2 流式采集（STREAMING）",
            }

        driver = _cstr(cap.driver)
        card = _cstr(cap.card)
        bus_info = _cstr(cap.bus_info)
        interface_type = classify_v4l2_interface(driver, card, bus_info)
        is_mplane = buf_type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE

        formats = _enum_formats(fd, buf_type)
        current_fmt = _query_current_format(fd, buf_type)
        current_fps = _query_current_fps(fd, buf_type)
        dv_info = _query_dv_timings_info(fd)

        width = int(current_fmt.get("width") or 0)
        height = int(current_fmt.get("height") or 0)
        fps = current_fps
        signal_locked: Optional[bool] = None
        if dv_info.get("supported"):
            signal_locked = bool(dv_info.get("signal_locked"))
            if signal_locked:
                width = int(dv_info.get("width") or width)
                height = int(dv_info.get("height") or height)
                fps = float(dv_info.get("fps") or fps)
            else:
                width = 0
                height = 0
                fps = 0.0

        # Enumerate sample resolutions from the first preferred supported format.
        sample_sizes: List[Dict[str, Any]] = []
        supported_canonical = [
            f["canonical"] for f in formats if f.get("supported") and f.get("canonical")
        ]
        if formats:
            preferred_fmt = next(
                (f for f in formats if f.get("canonical") in DEFAULT_PIXEL_FORMAT_PRIORITY),
                formats[0],
            )
            sample_sizes = _enum_frame_sizes(fd, int(preferred_fmt["fourcc_int"]))

        if (width <= 0 or height <= 0) and signal_locked is not False and sample_sizes:
            first_size = sample_sizes[0]
            if first_size.get("type") == "discrete":
                width = int(first_size["width"])
                height = int(first_size["height"])

        if fps <= 0 and signal_locked is not False:
            fps = 30.0

        link_info = symlinks.get(real_path, {})
        payload: Dict[str, Any] = {
            "success": True,
            "path": validated,
            "real_path": real_path,
            "by_path": link_info.get("by_path"),
            "by_id": link_info.get("by_id"),
            "driver": driver,
            "card": card,
            "bus_info": bus_info,
            "interface_type": interface_type,
            "is_mplane": is_mplane,
            "width": width,
            "height": height,
            "fps": int(round(fps)) if fps > 0 else 0,
            "fps_exact": fps,
            "current_format": current_fmt.get("canonical_format") or current_fmt.get("pixelformat"),
            "pixel_formats": [
                {
                    "fourcc": f["fourcc"],
                    "canonical": f["canonical"],
                    "description": f["description"],
                    "supported": f["supported"],
                }
                for f in formats
            ],
            "supported_pixel_formats": list(dict.fromkeys(supported_canonical)),
            "sample_sizes": sample_sizes,
            "dv_timings_supported": bool(dv_info.get("supported")),
            "signal_locked": signal_locked,
            "recommended_backend": "v4l2_mmap",
        }
        if signal_locked is False:
            payload["warning"] = "检测到 HDMI-IN 接口，但当前未锁定有效输入信号，请检查线缆连接与信号源输出"
        return payload
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def discover_v4l2_devices() -> List[Dict[str, Any]]:
    """Enumerate all valid Linux V4L2 video capture devices on the local host."""
    if sys.platform != "linux":
        return []

    candidates = sorted(
        glob.glob("/dev/video*"),
        key=_natural_video_sort_key,
    )
    devices: List[Dict[str, Any]] = []
    seen_real_paths: set[str] = set()
    for path in candidates:
        real_path = canonicalize_v4l2_device_path(path)
        if not real_path or real_path in seen_real_paths:
            continue
        info = probe_v4l2_device(path)
        if not info.get("success"):
            continue
        seen_real_paths.add(real_path)
        devices.append(info)
    return devices


# ---------------------------------------------------------------------------
# Fast V4L2 frame format conversion & dual-plane NV12 resize
# ---------------------------------------------------------------------------

def _extract_plane_2d(
    buf: Any,
    height: int,
    row_bytes: int,
    bytesperline: int,
    offset: int = 0,
) -> np.ndarray:
    stride = max(int(bytesperline or 0), row_bytes)
    needed = offset + stride * height
    arr = np.frombuffer(buf, dtype=np.uint8)
    if arr.size < needed:
        # Fallback when last row omits trailing padding.
        needed_compact = offset + stride * (height - 1) + row_bytes
        if arr.size < needed_compact:
            raise ValueError(
                f"V4L2 缓冲区长度不足: actual={arr.size}, expected>={needed_compact}"
            )
        out = np.empty((height, row_bytes), dtype=np.uint8)
        for row in range(height):
            start = offset + row * stride
            out[row] = arr[start:start + row_bytes]
        return out
    view = arr[offset:offset + stride * height].reshape((height, stride))
    if stride == row_bytes:
        return view
    return np.ascontiguousarray(view[:, :row_bytes])


def _resize_nv12_fast(
    y_plane: np.ndarray,
    uv_plane: np.ndarray,
    dst_width: int,
    dst_height: int,
) -> np.ndarray:
    """Resize NV12 directly in YUV space (Y + interleaved UV) without BGR roundtrip."""
    require_cv2()
    src_h, src_w = y_plane.shape
    if src_w == dst_width and src_h == dst_height:
        out = np.empty((dst_height * 3 // 2, dst_width), dtype=np.uint8)
        out[:dst_height, :] = y_plane
        out[dst_height:, :] = uv_plane.reshape((dst_height // 2, dst_width))
        return out

    interp = cv2.INTER_AREA if (dst_width < src_w and dst_height < src_h) else cv2.INTER_LINEAR
    y_resized = cv2.resize(y_plane, (dst_width, dst_height), interpolation=interp)
    uv_2ch = uv_plane.reshape((src_h // 2, src_w // 2, 2))
    uv_resized = cv2.resize(
        uv_2ch,
        (dst_width // 2, dst_height // 2),
        interpolation=interp,
    )
    out = np.empty((dst_height * 3 // 2, dst_width), dtype=np.uint8)
    out[:dst_height, :] = y_resized
    out[dst_height:, :] = uv_resized.reshape((dst_height // 2, dst_width))
    return out


def _bgr_to_target(
    frame_bgr: np.ndarray,
    dst_width: int,
    dst_height: int,
    output_format: str,
) -> np.ndarray:
    require_cv2()
    h, w = frame_bgr.shape[:2]
    if w != dst_width or h != dst_height:
        interp = cv2.INTER_AREA if (dst_width < w and dst_height < h) else cv2.INTER_LINEAR
        frame_bgr = cv2.resize(frame_bgr, (dst_width, dst_height), interpolation=interp)

    out_fmt = normalize_pixel_format(output_format)
    if out_fmt == "bgr24":
        return np.ascontiguousarray(frame_bgr, dtype=np.uint8)
    if out_fmt == "rgb24":
        return np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB), dtype=np.uint8)
    if out_fmt == "yuv420p":
        return np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YUV_I420), dtype=np.uint8)
    if out_fmt in ("nv12", "nv21"):
        i420 = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YUV_I420).reshape(-1)
        y_size = dst_width * dst_height
        uv_size = y_size // 4
        out = np.empty((dst_height * 3 // 2, dst_width), dtype=np.uint8)
        out[:dst_height, :] = i420[:y_size].reshape((dst_height, dst_width))
        u_plane = i420[y_size:y_size + uv_size].reshape((dst_height // 2, dst_width // 2))
        v_plane = i420[y_size + uv_size:y_size + uv_size * 2].reshape((dst_height // 2, dst_width // 2))
        if out_fmt == "nv12":
            out[dst_height:, 0::2] = u_plane
            out[dst_height:, 1::2] = v_plane
        else:
            out[dst_height:, 0::2] = v_plane
            out[dst_height:, 1::2] = u_plane
        return out
    raise ValueError(f"Unsupported output pixel format: {output_format}")


def _extract_semi_planar_planes(
    planes: Sequence[Any],
    src_width: int,
    src_height: int,
    bytesperlines: Sequence[int],
    uv_height: int,
    uv_row_bytes: int,
) -> Tuple[np.ndarray, np.ndarray]:
    y_stride = int(bytesperlines[0]) if bytesperlines else src_width
    if len(planes) >= 2:
        uv_stride = int(bytesperlines[1]) if len(bytesperlines) > 1 else uv_row_bytes
        y_plane = _extract_plane_2d(planes[0], src_height, src_width, y_stride, offset=0)
        uv_plane = _extract_plane_2d(planes[1], uv_height, uv_row_bytes, uv_stride, offset=0)
        return y_plane, uv_plane

    y_plane = _extract_plane_2d(planes[0], src_height, src_width, y_stride, offset=0)
    y_total = max(y_stride, src_width) * src_height
    uv_stride = max(y_stride, uv_row_bytes) if uv_row_bytes == src_width else uv_row_bytes
    uv_plane = _extract_plane_2d(planes[0], uv_height, uv_row_bytes, uv_stride, offset=y_total)
    return y_plane, uv_plane


def convert_v4l2_frame(
    planes: Sequence[Any],
    *,
    src_format: str,
    src_width: int,
    src_height: int,
    dst_width: int,
    dst_height: int,
    output_format: str = "nv12",
    bytesperlines: Sequence[int] = (),
) -> np.ndarray:
    """Convert raw V4L2 plane buffer(s) into a contiguous target-format frame."""
    in_fmt = str(src_format or "").strip().lower()
    out_fmt = normalize_pixel_format(output_format)

    if in_fmt == "nv12":
        y_plane, uv_plane = _extract_semi_planar_planes(
            planes, src_width, src_height, bytesperlines, src_height // 2, src_width
        )
        if out_fmt == "nv12":
            return _resize_nv12_fast(y_plane, uv_plane, dst_width, dst_height)
        nv12_full = _resize_nv12_fast(y_plane, uv_plane, src_width, src_height)
        require_cv2()
        bgr = cv2.cvtColor(nv12_full, cv2.COLOR_YUV2BGR_NV12)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "nv21":
        y_plane, vu_plane = _extract_semi_planar_planes(
            planes, src_width, src_height, bytesperlines, src_height // 2, src_width
        )
        if out_fmt == "nv12":
            # Swap V/U into U/V directly without BGR roundtrip.
            vu_2ch = vu_plane.reshape((src_height // 2, src_width // 2, 2))
            uv_plane = np.ascontiguousarray(vu_2ch[:, :, ::-1]).reshape((src_height // 2, src_width))
            return _resize_nv12_fast(y_plane, uv_plane, dst_width, dst_height)
        if out_fmt == "nv21":
            return _resize_nv12_fast(y_plane, vu_plane, dst_width, dst_height)
        nv21_full = _resize_nv12_fast(y_plane, vu_plane, src_width, src_height)
        require_cv2()
        bgr = cv2.cvtColor(nv21_full, cv2.COLOR_YUV2BGR_NV21)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "nv16":
        # 4:2:2 semi-planar (Y: HxW, UV: HxW interleaved U,V) -> downsample UV vertically to NV12
        y_plane, uv_422 = _extract_semi_planar_planes(
            planes, src_width, src_height, bytesperlines, src_height, src_width
        )
        uv_420 = uv_422[0::2, :]
        if out_fmt == "nv12":
            return _resize_nv12_fast(y_plane, uv_420, dst_width, dst_height)
        nv12_full = _resize_nv12_fast(y_plane, uv_420, src_width, src_height)
        require_cv2()
        bgr = cv2.cvtColor(nv12_full, cv2.COLOR_YUV2BGR_NV12)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "nv24":
        # 4:4:4 semi-planar (common on RK3588 HDMI-IN): Y HxW, UV Hx(2*W)
        y_plane, uv_444 = _extract_semi_planar_planes(
            planes, src_width, src_height, bytesperlines, src_height, src_width * 2
        )
        uv_444_2ch = uv_444.reshape((src_height, src_width, 2))
        uv_420 = np.ascontiguousarray(uv_444_2ch[0::2, 0::2, :]).reshape(
            (src_height // 2, src_width)
        )
        if out_fmt == "nv12":
            return _resize_nv12_fast(y_plane, uv_420, dst_width, dst_height)
        nv12_full = _resize_nv12_fast(y_plane, uv_420, src_width, src_height)
        require_cv2()
        bgr = cv2.cvtColor(nv12_full, cv2.COLOR_YUV2BGR_NV12)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "yuv420p":
        y_stride = int(bytesperlines[0]) if bytesperlines else src_width
        if len(planes) >= 3:
            u_stride = int(bytesperlines[1]) if len(bytesperlines) > 1 else src_width // 2
            v_stride = int(bytesperlines[2]) if len(bytesperlines) > 2 else src_width // 2
            y_plane = _extract_plane_2d(planes[0], src_height, src_width, y_stride, 0)
            u_plane = _extract_plane_2d(planes[1], src_height // 2, src_width // 2, u_stride, 0)
            v_plane = _extract_plane_2d(planes[2], src_height // 2, src_width // 2, v_stride, 0)
        else:
            y_plane = _extract_plane_2d(planes[0], src_height, src_width, y_stride, 0)
            y_bytes = max(y_stride, src_width) * src_height
            uv_stride = max(y_stride // 2, src_width // 2)
            u_plane = _extract_plane_2d(planes[0], src_height // 2, src_width // 2, uv_stride, y_bytes)
            u_bytes = uv_stride * (src_height // 2)
            v_plane = _extract_plane_2d(
                planes[0], src_height // 2, src_width // 2, uv_stride, y_bytes + u_bytes
            )
        uv_plane = np.empty((src_height // 2, src_width), dtype=np.uint8)
        uv_plane[:, 0::2] = u_plane
        uv_plane[:, 1::2] = v_plane
        if out_fmt == "nv12":
            return _resize_nv12_fast(y_plane, uv_plane, dst_width, dst_height)
        nv12_full = _resize_nv12_fast(y_plane, uv_plane, src_width, src_height)
        require_cv2()
        bgr = cv2.cvtColor(nv12_full, cv2.COLOR_YUV2BGR_NV12)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "yuyv":
        stride = int(bytesperlines[0]) if bytesperlines else src_width * 2
        packed = _extract_plane_2d(planes[0], src_height, src_width * 2, stride, 0).reshape(
            (src_height, src_width, 2)
        )
        if out_fmt == "nv12":
            # Fast vectorized YUYV -> NV12 without BGR roundtrip.
            y_plane = np.ascontiguousarray(packed[:, :, 0])
            uv_plane = np.ascontiguousarray(packed[0::2, :, 1])
            return _resize_nv12_fast(y_plane, uv_plane, dst_width, dst_height)
        require_cv2()
        bgr = cv2.cvtColor(packed, cv2.COLOR_YUV2BGR_YUYV)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "uyvy":
        stride = int(bytesperlines[0]) if bytesperlines else src_width * 2
        packed = _extract_plane_2d(planes[0], src_height, src_width * 2, stride, 0).reshape(
            (src_height, src_width, 2)
        )
        if out_fmt == "nv12":
            y_plane = np.ascontiguousarray(packed[:, :, 1])
            uv_plane = np.ascontiguousarray(packed[0::2, :, 0])
            return _resize_nv12_fast(y_plane, uv_plane, dst_width, dst_height)
        require_cv2()
        bgr = cv2.cvtColor(packed, cv2.COLOR_YUV2BGR_UYVY)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "bgr24":
        stride = int(bytesperlines[0]) if bytesperlines else src_width * 3
        bgr = _extract_plane_2d(planes[0], src_height, src_width * 3, stride, 0).reshape(
            (src_height, src_width, 3)
        )
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "rgb24":
        require_cv2()
        stride = int(bytesperlines[0]) if bytesperlines else src_width * 3
        rgb = _extract_plane_2d(planes[0], src_height, src_width * 3, stride, 0).reshape(
            (src_height, src_width, 3)
        )
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    if in_fmt == "mjpeg":
        require_cv2()
        raw_bytes = np.frombuffer(planes[0], dtype=np.uint8)
        bgr = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError("MJPEG 帧解码失败")
        return _bgr_to_target(bgr, dst_width, dst_height, out_fmt)

    raise ValueError(f"暂不支持的 V4L2 输入像素格式: {src_format}")
