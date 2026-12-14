"""ffmpeg encoder argument mapping and 'auto' resolution."""
from backend.services import encoders as enc


def test_codec_args_per_encoder():
    assert enc.codec_args("libx264", "high") == [
        "-c:v", "libx264", "-profile:v", "high", "-crf", "18", "-preset", "medium",
    ]
    assert enc.codec_args("h264_nvenc", "medium")[:4] == ["-c:v", "h264_nvenc", "-preset", "p5"]
    assert enc.codec_args("h264_vaapi", "low") == ["-c:v", "h264_vaapi", "-qp", "34"]
    assert enc.codec_args("h264_v4l2m2m", "high") == ["-c:v", "h264_v4l2m2m", "-b:v", "6M"]


def test_libx264_maximum_stays_firefox_compatible():
    """CRF 0 (lossless) makes x264 emit High 4:4:4 Predictive, which Firefox,
    Safari and phone hardware decoders refuse. 'maximum' must stay High."""
    args = enc.codec_args("libx264", "maximum")
    assert "0" not in args
    assert "-profile:v" in args and args[args.index("-profile:v") + 1] == "high"


def test_codec_args_unknown_quality_falls_back_to_medium():
    assert enc.codec_args("h264_qsv", "bogus") == enc.codec_args("h264_qsv", "medium")


def test_video_filters_upload_for_vaapi():
    assert enc.append_video_filters("libx264", "scale=1280:720") == "scale=1280:720"
    assert enc.append_video_filters("h264_vaapi", None) == "format=nv12,hwupload"
    assert enc.append_video_filters("h264_vaapi", "scale=1280:720") == (
        "scale=1280:720,format=nv12,hwupload"
    )


def test_needs_pixel_format():
    assert enc.needs_pixel_format("libx264")
    assert not enc.needs_pixel_format("h264_nvenc")


def test_resolve_prefers_hardware(monkeypatch):
    availability = {
        "libx264": True,
        "h264_nvenc": False,
        "h264_qsv": True,
        "h264_vaapi": False,
        "h264_v4l2m2m": False,
    }
    monkeypatch.setattr(enc, "is_supported", lambda name: (availability.get(name, False), "test"))

    assert enc.resolve("auto") == "h264_qsv"
    assert enc.resolve(None) == "h264_qsv"
    assert enc.resolve("libx264") == "libx264"
    # Requested encoder that is not usable falls back to the preference order
    assert enc.resolve("h264_nvenc") == "h264_qsv"


def test_resolve_falls_back_to_software(monkeypatch):
    monkeypatch.setattr(enc, "is_supported", lambda name: (name == "libx264", "test"))
    assert enc.resolve("h264_qsv") == "libx264"


def test_available_encoders_shape(monkeypatch):
    monkeypatch.setattr(enc, "is_supported", lambda name: (name == "libx264", "no device"))
    results = enc.available_encoders()

    assert len(results) == len(enc.ENCODERS)
    by_id = {item["id"]: item for item in results}
    assert by_id["libx264"]["available"] is True
    assert by_id["h264_nvenc"]["available"] is False
    assert by_id["h264_nvenc"]["reason"] == "no device"
