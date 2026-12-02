import queue
import subprocess
import threading
from abc import abstractmethod
from typing import Optional

import numpy as np

from app import logger
from app.config import FFMPEG_FILTER_THREADS, FFMPEG_SW_DECODER_THREADS
from app.core.decoder.base import BaseDecoder
from app.core.frame_utils import (
    get_frame_size_bytes,
    get_storage_shape,
    normalize_pixel_format,
    reshape_frame,
)
from app.core.video_probe import elementary_stream_muxer


# decoder worker 用该专用退出码通知 orchestrator：当前源的关键帧软解
# 已持续收到码流却无法产出帧，下一次应仅对该源切换为全帧解码。
SOFTWARE_DECODE_FALLBACK_EXIT_CODE = 75


class AsyncFFmpegDecoder(BaseDecoder):
    """
    一个真正异步的FFmpeg解码器，内部管理读写线程以避免死锁。
    """

    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        self._writer_thread: Optional[threading.Thread] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._running = False
        self._ffmpeg_process = None
        self.input_url = str(kwargs.get('input_url') or '').strip()
        self.rtsp_transport = str(kwargs.get('rtsp_transport') or 'tcp').strip().lower()
        self.direct_input = bool(self.input_url)
        self.output_format = normalize_pixel_format(kwargs.get('output_format', 'nv12'))
        self.frame_size = get_frame_size_bytes(width, height, self.output_format)
        self.storage_shape = get_storage_shape(width, height, self.output_format)

        super().__init__(decoder_id=decoder_id, width=width, height=height, **kwargs)

    @abstractmethod
    def _build_ffmpeg_command(self) -> list:
        """子类必须实现此方法来构建FFmpeg命令。"""
        pass

    def _initialize(self) -> bool:
        """重写初始化方法，以启动线程。"""
        command = self._build_ffmpeg_command()
        logger.info(f"启动FFmpeg解码器进程，命令: {' '.join(command)}")
        try:
            pipe_bufsize = max(self.frame_size * 2, 262144)
            self._ffmpeg_process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL if self.direct_input else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=pipe_bufsize,
            )
            self._running = True

            # 启动读取解码帧的线程
            self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
            self._reader_thread.start()

            # 启动监控ffmpeg错误输出的线程
            self._stderr_thread = threading.Thread(target=self._log_stderr, daemon=True)
            self._stderr_thread.start()

            return True
        except Exception as e:
            logger.error(f"启动FFmpeg进程失败: {e}")
            return False

    def _read_loop(self):
        """在独立线程中持续读取解码器的标准输出。"""
        logger.info("FFmpeg帧读取线程已启动。")
        while self._running:
            try:
                raw_frame = self._ffmpeg_process.stdout.read(self.frame_size)

                if len(raw_frame) != self.frame_size:
                    if self._running:
                        logger.warning("从FFmpeg读取到的数据不完整，可能已结束。")
                    break

                frame = reshape_frame(raw_frame, self.width, self.height, self.output_format)

                self._enqueue_decoded_frame(frame)

            except Exception as e:
                if self._running:  # 只有在还在运行时才报告错误
                    logger.error(f"FFmpeg帧读取线程异常: {e}")
                break
        self._running = False
        logger.info("FFmpeg帧读取线程已退出。")

    def _log_stderr(self):
        """读取并记录FFmpeg的错误输出。"""
        while self._running:
            try:
                line = self._ffmpeg_process.stderr.readline()
                if not line:
                    break
                text = line.decode('utf-8', errors='ignore').strip()
                if not text or ('frame=' in text or 'fps=' in text or 'bitrate=' in text):
                    continue
                logger.warning(f"[FFmpeg Decoder Log]: {text}")
            except Exception:
                break

    @staticmethod
    def _global_ffmpeg_args() -> list:
        """Suppress banner and per-frame progress stats on FFmpeg stderr."""
        return ['-hide_banner', '-loglevel', 'error', '-nostats']

    def _filter_thread_args(self) -> list:
        """Bound libavfilter / swscale worker threads per FFmpeg process."""
        filter_threads = max(
            1,
            int(self.config.get('filter_threads', FFMPEG_FILTER_THREADS)),
        )
        return ['-filter_threads', str(filter_threads)]

    def _output_fps_filter_args(self) -> list:
        """Build an FFmpeg output-rate filter from video-source configuration."""
        output_fps = max(0.0, float(self.config.get('output_fps') or 0.0))
        if output_fps <= 0:
            return []
        fps_value = int(output_fps) if output_fps.is_integer() else output_fps
        return ['-vf', f'fps={fps_value}']

    def _input_args(self, demuxer: str, *decoder_args: str) -> list:
        """Build either direct RTSP input or the legacy elementary-stream pipe."""
        if self.direct_input:
            return [
                '-rtsp_transport', self.rtsp_transport,
                '-fflags', 'nobuffer+discardcorrupt',
                '-analyzeduration', '0',
                '-probesize', '32768',
                '-max_delay', '0',
                *decoder_args,
                '-i', self.input_url,
            ]
        return [
            *decoder_args,
            '-fflags', '+genpts+discardcorrupt',
            '-f', demuxer,
            '-i', 'pipe:0',
        ]

    def _direct_output_selection_args(self) -> list:
        if not self.direct_input:
            return []
        return ['-map', '0:v:0', '-an', '-dn']

    def is_running(self) -> bool:
        process = self._ffmpeg_process
        if not self._running or process is None:
            return False
        if process.poll() is not None:
            self._running = False
            return False
        return True

    @property
    def returncode(self):
        process = self._ffmpeg_process
        return None if process is None else process.poll()

    def send_packet(self, data: bytes):
        """向解码器进程写入数据包。"""
        if self.direct_input:
            raise RuntimeError("直连 RTSP 解码器不接受外部编码数据包")
        if self._running and self._ffmpeg_process and self._ffmpeg_process.stdin:
            try:
                self._ffmpeg_process.stdin.write(data)
                self._ffmpeg_process.stdin.flush()
                self.bytes_processed += len(data)
            except (IOError, ValueError, BrokenPipeError) as e:
                logger.error(f"向FFmpeg写入数据失败: {e}")
                self.close()  # 写入失败，关闭解码器

    def get_frame(self, timeout=1.0) -> Optional[np.ndarray]:
        """从输出队列获取解码后的帧。"""
        try:
            item = self.output_queue.get(timeout=timeout)
            return self._unwrap_decoded_frame(item).image
        except queue.Empty:
            return None

    def _cleanup(self):
        """清理资源，停止线程和进程。"""
        self._running = False
        if self._ffmpeg_process:
            if self._ffmpeg_process.stdin:
                try:
                    self._ffmpeg_process.stdin.close()
                except Exception:
                    pass  # 忽略关闭时的错误
            try:
                self._ffmpeg_process.terminate()
                self._ffmpeg_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._ffmpeg_process.kill()
            self._ffmpeg_process = None

        # 等待线程结束
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1)


# --- 创建具体的软件解码器 ---
class AsyncSoftwareDecoder(AsyncFFmpegDecoder):
    def __init__(self, decoder_id: int, width: int, height: int, **kwargs):
        self.keyframes_only = bool(kwargs.get('keyframes_only', False))
        super().__init__(decoder_id, width, height, **kwargs)

    def _build_ffmpeg_command(self) -> list:
        decode_mode = '仅解码关键帧' if self.keyframes_only else '解码全部帧'
        self.logger.info(f"构建异步FFmpeg软件解码命令 ({decode_mode})...")
        threads = max(1, int(self.config.get('threads', FFMPEG_SW_DECODER_THREADS)))

        # 将输入参数放在 -i pipe:0 之前
        input_args = [
            '-threads', str(threads),
        ]
        if self.keyframes_only:
            input_args.extend(['-skip_frame', 'nokey'])
        input_args = self._input_args(
            elementary_stream_muxer(self.config.get('input_format', 'h264')),
            *input_args,
        )

        # 将输出参数放在 -i pipe:0 之后
        output_args = [
            *self._direct_output_selection_args(),
            *self._filter_thread_args(),
            *self._output_fps_filter_args(),
            '-f', 'rawvideo',
            '-pix_fmt', self.config.get('output_format', 'nv12'),
            '-s', f'{self.width}x{self.height}',
        ]

        return [
            'ffmpeg',
            *self._global_ffmpeg_args(),
            *input_args,
            *output_args,
            'pipe:1'
        ]
