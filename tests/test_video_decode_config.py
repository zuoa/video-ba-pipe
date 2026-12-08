import json
from types import SimpleNamespace

import pytest

import app.core.video_decode_config as video_decode_config
from app.core.orchestrator import Orchestrator
from app.core.video_decode_config import (
    VideoDecodeConfig,
    load_video_decode_config,
    normalize_video_decode_config,
    save_video_decode_config,
)


def test_video_decode_config_defaults_to_environment(monkeypatch):
    monkeypatch.setattr(video_decode_config, "DECODE_KEYFRAMES_ONLY", False)
    monkeypatch.setattr(
        video_decode_config.SystemSetting,
        "get_or_none",
        lambda *_args, **_kwargs: None,
    )

    config, source, database_available = load_video_decode_config()

    assert config == VideoDecodeConfig(decode_keyframes_only=False)
    assert source == "environment"
    assert database_available is True


def test_video_decode_config_loads_database_value(monkeypatch):
    record = type(
        "Setting",
        (),
        {"value": json.dumps({"decode_keyframes_only": True})},
    )()
    monkeypatch.setattr(
        video_decode_config.SystemSetting,
        "get_or_none",
        lambda *_args, **_kwargs: record,
    )

    config, source, database_available = load_video_decode_config()

    assert config.decode_keyframes_only is True
    assert source == "database"
    assert database_available is True


def test_normalize_video_decode_config_parses_boolean_strings():
    assert normalize_video_decode_config(
        {"decode_keyframes_only": "true"}
    ).decode_keyframes_only is True
    assert normalize_video_decode_config(
        {"decode_keyframes_only": "false"}
    ).decode_keyframes_only is False


@pytest.mark.parametrize(
    "data",
    [{}, {"decode_keyframes_only": "true"}, {"decode_keyframes_only": 1}],
)
def test_save_video_decode_config_requires_boolean(data):
    with pytest.raises(ValueError, match="必须是布尔值"):
        save_video_decode_config(data)


def test_save_video_decode_config_requires_json_object():
    with pytest.raises(ValueError, match="必须是 JSON 对象"):
        save_video_decode_config(None)


def test_analysis_fps_resolves_default_custom_and_per_source_modes(monkeypatch):
    monkeypatch.setattr(video_decode_config, "ANALYSIS_TARGET_FPS", 2)

    assert VideoDecodeConfig().analysis_fps_for_source(25) == 2
    assert VideoDecodeConfig(analysis_target_fps=10).analysis_fps_for_source(25) == 10
    assert VideoDecodeConfig(analysis_target_fps=10).analysis_fps_for_source(5) == 5
    assert VideoDecodeConfig(analysis_target_fps=0).analysis_fps_for_source(25) == 25


def test_global_analysis_fps_reloads_only_sources_whose_effective_rate_changes():
    def source(source_id, fps):
        return SimpleNamespace(
            id=source_id,
            source_code=f"source-{source_id}",
            source_url=f"rtsp://camera-{source_id}/live",
            source_decode_width=640,
            source_decode_height=360,
            source_fps=fps,
        )

    limited, low_fps = source(1, 25), source(2, 2)
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.video_decode_config = VideoDecodeConfig(analysis_target_fps=2)
    orchestrator.running_processes = {
        entry.id: {"source_config_signature": orchestrator._runtime_source_config_signature(entry)}
        for entry in (limited, low_fps)
    }
    orchestrator.video_decode_config = VideoDecodeConfig(analysis_target_fps=0)

    assert orchestrator._source_config_requires_reload(limited)
    assert not orchestrator._source_config_requires_reload(low_fps)


def test_analysis_rate_restart_waits_for_first_frame_before_advancing():
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.desired_source_ids = {1, 2}
    orchestrator.source_backoff = {}
    orchestrator.buffers = {}
    orchestrator._analysis_rate_restarting_source = 1

    orchestrator._clear_completed_analysis_restart()
    assert orchestrator._analysis_rate_restarting_source == 1
    orchestrator.buffers[1] = SimpleNamespace(get_stats=lambda: {"count": 0})
    orchestrator._clear_completed_analysis_restart()
    assert orchestrator._analysis_rate_restarting_source == 1
    orchestrator.buffers[1] = SimpleNamespace(get_stats=lambda: {"count": 1})
    orchestrator._clear_completed_analysis_restart()
    assert orchestrator._analysis_rate_restarting_source is None


@pytest.mark.parametrize("fps", [True, -1, 4.5, "10"])
def test_save_video_decode_config_rejects_invalid_analysis_fps(fps):
    with pytest.raises(ValueError, match="分析帧率上限"):
        save_video_decode_config({"decode_keyframes_only": False, "analysis_target_fps": fps})


def test_save_video_decode_config_persists_value(monkeypatch):
    class FakeRecord:
        value = ""
        description = ""
        updated_at = None
        updated_by = ""

        def save(self):
            return 1

    record = FakeRecord()
    monkeypatch.setattr(
        video_decode_config.SystemSetting,
        "get_or_create",
        lambda **_kwargs: (record, True),
    )

    config = save_video_decode_config(
        {"decode_keyframes_only": True},
        updated_by="admin",
    )

    assert config.decode_keyframes_only is True
    assert json.loads(record.value) == {"decode_keyframes_only": True}
    assert record.updated_by == "admin"
    assert save_video_decode_config({
        "decode_keyframes_only": False,
        "analysis_target_fps": 0,
    }).analysis_target_fps == 0
    assert json.loads(record.value)["analysis_target_fps"] == 0
    assert save_video_decode_config({"decode_keyframes_only": True}).analysis_target_fps == 0
    assert save_video_decode_config({
        "decode_keyframes_only": True,
        "analysis_target_fps": None,
    }).analysis_target_fps is None
    assert json.loads(record.value) == {"decode_keyframes_only": True}
