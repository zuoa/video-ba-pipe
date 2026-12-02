from app import logger
from app.config import NVDEC_HW_RESIZE_ENABLED
from app.core.decoder.async_dec import AsyncFFmpegDecoder
from app.core.video_probe import elementary_stream_muxer, ffmpeg_codec_name


class FFmpegNVDECDecoder(AsyncFFmpegDecoder):
    """
    FFmpeg + NVDEC 硬件解码器
    优点: 易于集成，支持多种格式，GPU硬件加速
    """

    def _build_ffmpeg_command(self) -> list:
        """构建NVDEC硬件解码命令"""
        input_format = self.config.get('input_format', 'h264')
        decoder_name = f'{ffmpeg_codec_name(input_format)}_cuvid'
        demuxer = elementary_stream_muxer(input_format)
        self.keyframes_only = bool(self.config.get('keyframes_only', False))
        hw_resize = bool(self.config.get('hw_resize', NVDEC_HW_RESIZE_ENABLED)) and (
            self.width > 0 and self.height > 0
        )
        logger.info(
            f"构建 FFmpeg NVDEC 硬件解码命令: "
            f"demuxer={demuxer}, decoder={decoder_name}, device={self.device_id}, "
            f"keyframes_only={self.keyframes_only}, hw_resize={hw_resize}"
        )

        decoder_input_args = [
            *(['-skip_frame', 'nokey'] if self.keyframes_only else []),
            '-hwaccel', 'cuda',
            '-hwaccel_device', str(self.device_id),
            '-c:v', decoder_name,
        ]
        if hw_resize:
            decoder_input_args.extend(['-resize', f'{self.width}x{self.height}'])

        output_args = [
            *self._direct_output_selection_args(),
            *self._filter_thread_args(),
            *self._output_fps_filter_args(),
            '-f', 'rawvideo',
            '-pix_fmt', self.output_format,
        ]
        if not hw_resize:
            output_args.extend(['-s', f'{self.width}x{self.height}'])

        return [
            'ffmpeg',
            *self._global_ffmpeg_args(),
            *self._input_args(
                demuxer,
                *decoder_input_args,
            ),
            *output_args,
            'pipe:1'
        ]
