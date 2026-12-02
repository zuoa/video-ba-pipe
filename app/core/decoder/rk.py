import os
import subprocess
import threading

from app import logger
from app.config import RKMPP_RGA_SCALE_ENABLED
from app.core.decoder.async_dec import AsyncFFmpegDecoder


_rkrga_probe_lock = threading.Lock()
_rkrga_probe_result = None
_rkrga_failed_codecs: set[str] = set()


def reset_rkrga_probe_cache():
    """Reset cached RGA capability probe and runtime fallback state (mainly for tests)."""
    global _rkrga_probe_result
    with _rkrga_probe_lock:
        _rkrga_probe_result = None
        _rkrga_failed_codecs.clear()


def mark_rkrga_codec_failed(input_format: str):
    """Disable RGA scaling for a codec after a zero-frame runtime failure."""
    codec_key = (input_format or 'h264').lower()
    with _rkrga_probe_lock:
        _rkrga_failed_codecs.add(codec_key)


def probe_rkrga_available() -> bool:
    """Detect whether /dev/rga is accessible and ffmpeg exposes scale_rkrga."""
    global _rkrga_probe_result
    if not RKMPP_RGA_SCALE_ENABLED:
        return False

    with _rkrga_probe_lock:
        if _rkrga_probe_result is not None:
            return _rkrga_probe_result

    available = False
    try:
        if os.path.exists('/dev/rga') and os.access('/dev/rga', os.R_OK | os.W_OK):
            result = subprocess.run(
                ['ffmpeg', '-hide_banner', '-filters'],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and 'scale_rkrga' in (result.stdout or ''):
                available = True
    except Exception as exc:
        logger.debug(f"探测 RK RGA 硬件缩放能力失败，将回退 CPU swscale: {exc}")
        available = False

    with _rkrga_probe_lock:
        _rkrga_probe_result = available
    logger.info(f"RK3588 RGA 硬件缩放探测结果: {'可用 (scale_rkrga)' if available else '不可用，使用 CPU swscale'}")
    return available


class FFmpegRKMPPDecoder(AsyncFFmpegDecoder):
    """
    FFmpeg + Rockchip MPP 硬件解码器
    依赖 ffmpeg 编译时启用 rkmpp（例如 h264_rkmpp / hevc_rkmpp）。
    支持在 RK3588 上优先使用 drm_prime + scale_rkrga 进行硬件缩放，异常时自动回退 CPU 缩放。
    """

    _DEMUXER_MAP = {
        'h264': 'h264',
        'h265': 'hevc',
        'hevc': 'hevc',
        'mjpeg': 'mjpeg',
    }

    _DECODER_MAP = {
        'h264': 'h264_rkmpp',
        'h265': 'hevc_rkmpp',
        'hevc': 'hevc_rkmpp',
        'mjpeg': 'mjpeg_rkmpp',
    }

    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        self.rga_scale_active = False
        self._rga_input_format = (kwargs.get('input_format', 'h264') or 'h264').lower()
        super().__init__(decoder_id=decoder_id, width=width, height=height, **kwargs)

    def _should_use_rga_scale(self, input_format: str, output_format: str) -> bool:
        if not bool(self.config.get('rga_scale', RKMPP_RGA_SCALE_ENABLED)):
            return False
        if input_format not in ('h264', 'h265', 'hevc'):
            return False
        if output_format != 'nv12':
            return False
        if self.width <= 0 or self.height <= 0 or (self.width % 2 != 0) or (self.height % 2 != 0):
            return False
        with _rkrga_probe_lock:
            if input_format in _rkrga_failed_codecs:
                return False
        return probe_rkrga_available()

    def _build_ffmpeg_command(self) -> list:
        input_format = (self.config.get('input_format', 'h264') or 'h264').lower()
        self._rga_input_format = input_format
        demuxer = self._DEMUXER_MAP.get(input_format, input_format)
        decoder = self._DECODER_MAP.get(input_format)
        output_format = self.config.get('output_format', 'nv12')
        output_fps = max(0.0, float(self.config.get('output_fps') or 0.0))
        self.keyframes_only = bool(self.config.get('keyframes_only', False))

        if not decoder:
            raise ValueError(f'RKMPP 解码器暂不支持输入格式: {input_format}')

        use_rga = self._should_use_rga_scale(input_format, output_format)
        self.rga_scale_active = use_rga

        logger.info(
            f"构建 RKMPP 硬件解码命令: demuxer={demuxer}, "
            f"decoder={decoder}, keyframes_only={self.keyframes_only}, "
            f"output_fps={output_fps or 'unlimited'}, rga_scale={use_rga}"
        )
        if self.keyframes_only:
            logger.warning(
                "RKMPP 已开启仅关键帧解码；该模式可能在部分 RK3588 码流上产生多 GOP 固定延迟"
            )

        if use_rga:
            decoder_input_args = [
                '-hwaccel', 'rkmpp',
                '-hwaccel_output_format', 'drm_prime',
            ]
            if self.keyframes_only:
                decoder_input_args.extend(['-skip_frame', 'nokey'])
            decoder_input_args.extend(['-c:v', decoder])
            if input_format in ('h265', 'hevc') and bool(self.config.get('rkmpp_afbc_off', True)):
                decoder_input_args.extend(['-afbc', 'off'])

            vf_parts = []
            if output_fps > 0:
                fps_value = int(output_fps) if output_fps.is_integer() else output_fps
                vf_parts.append(f'fps={fps_value}')
            vf_parts.append(f'scale_rkrga=w={self.width}:h={self.height}:format=nv12')
            vf_parts.append('hwdownload')
            vf_parts.append('format=nv12')

            return [
                'ffmpeg',
                *self._global_ffmpeg_args(),
                *self._input_args(demuxer, *decoder_input_args),
                *self._direct_output_selection_args(),
                *self._filter_thread_args(),
                '-vf', ','.join(vf_parts),
                '-f', 'rawvideo',
                '-pix_fmt', output_format,
                'pipe:1',
            ]

        return [
            'ffmpeg',
            *self._global_ffmpeg_args(),
            *self._input_args(
                demuxer,
                *(['-skip_frame', 'nokey'] if self.keyframes_only else []),
                '-c:v', decoder,
            ),
            *self._direct_output_selection_args(),
            *self._filter_thread_args(),
            *self._output_fps_filter_args(),
            '-f', 'rawvideo',
            '-pix_fmt', output_format,
            '-s', f'{self.width}x{self.height}',
            'pipe:1'
        ]

    def _read_loop(self):
        super()._read_loop()
        if (
            self.rga_scale_active
            and self.frames_decoded == 0
            and self.frames_dropped == 0
        ):
            logger.warning(
                f"RKMPP RGA 硬件缩放模式零帧退出 (codec={self._rga_input_format})，"
                "已为该编码自动标记降级回 CPU swscale"
            )
            mark_rkrga_codec_failed(self._rga_input_format)
