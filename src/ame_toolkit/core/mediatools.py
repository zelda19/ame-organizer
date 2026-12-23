from pathlib import Path

from .jobs import Job
from .pdftools import (
    _require_tool,
    _run_tool,
    ensure_new_output,
    publish_parsed_file,
    require_regular_file,
    staging_directory,
)
from .sandbox import system_tool

AUDIO_FORMATS = ("mp3", "wav")


def check_media_tools() -> bool:
    return system_tool("ffmpeg") is not None


def _time_args(start: str | None, end: str | None, duration: str | None = None) -> list[str]:
    args: list[str] = []
    if start and str(start).strip():
        args.extend(["-ss", str(start).strip()])
    if end and str(end).strip():
        args.extend(["-to", str(end).strip()])
    elif duration and str(duration).strip():
        args.extend(["-t", str(duration).strip()])
    return args


def extract_audio(
    source: Path,
    output: Path,
    *,
    fmt: str = "mp3",
    job: Job | None = None,
) -> Path:
    job = job or Job()
    job.check()
    key = fmt.strip().lower().lstrip(".")
    if key not in AUDIO_FORMATS:
        raise ValueError(f"Unsupported audio format '{fmt}'. Choose mp3 or wav.")
    src = require_regular_file(Path(source), "video file")
    out = ensure_new_output(Path(output))
    ffmpeg = _require_tool("ffmpeg", "ffmpeg")
    codec_args = (
        ["-vn", "-acodec", "libmp3lame", "-q:a", "2"]
        if key == "mp3"
        else ["-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1"]
    )
    with staging_directory(out.parent, prefix=".ame-media-") as stage:
        temp_path = stage / f"output.{key}"
        _run_tool(
            [ffmpeg, "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-hide_banner",
             "-loglevel", "error", "-i", str(src), *codec_args, str(temp_path)],
            "ffmpeg",
            "ffmpeg",
            job,
            timeout=300,
            ro_paths=(src,),
            rw_dirs=(stage,),
        )
        return publish_parsed_file(temp_path, stage, out, job)


def trim_or_compress_video(
    source: Path,
    output: Path,
    *,
    start: str | None = None,
    end: str | None = None,
    crf: int = 28,
    max_height: int | None = None,
    job: Job | None = None,
) -> tuple[Path, int, int]:
    job = job or Job()
    job.check()
    if not 0 <= crf <= 51:
        raise ValueError("CRF must be between 0 and 51.")
    if max_height is not None and max_height <= 0:
        raise ValueError("Max height must be positive.")
    src = require_regular_file(Path(source), "video file")
    out = ensure_new_output(Path(output))
    ffmpeg = _require_tool("ffmpeg", "ffmpeg")
    before = src.stat().st_size
    with staging_directory(out.parent, prefix=".ame-media-") as stage:
        temp_path = stage / "output.mp4"
        cmd = [ffmpeg, "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-hide_banner",
               "-loglevel", "error", "-i", str(src)]
        cmd.extend(_time_args(start, end))
        if max_height is not None:
            cmd.extend(["-vf", f"scale=-2:'min({max_height},ih)'"])
        cmd.extend(["-c:v", "libx264", "-crf", str(crf), "-preset", "fast", "-c:a", "aac", str(temp_path)])
        _run_tool(cmd, "ffmpeg", "ffmpeg", job, timeout=600, ro_paths=(src,), rw_dirs=(stage,))
        publish_parsed_file(temp_path, stage, out, job)
    return out, before, out.stat().st_size


def video_to_gif(
    source: Path,
    output: Path,
    *,
    start: str | None = None,
    duration: str | None = None,
    fps: int = 12,
    width: int = 640,
    job: Job | None = None,
) -> Path:
    job = job or Job()
    job.check()
    if fps <= 0 or fps > 60:
        raise ValueError("FPS must be between 1 and 60.")
    if width <= 0:
        raise ValueError("Width must be positive.")
    src = require_regular_file(Path(source), "video file")
    out = ensure_new_output(Path(output))
    ffmpeg = _require_tool("ffmpeg", "ffmpeg")
    timing = _time_args(start, None, duration)
    vf_base = f"fps={fps},scale={width}:-1:flags=lanczos"
    with staging_directory(out.parent, prefix=".ame-media-") as stage:
        palette = stage / "palette.png"
        temp_gif = stage / "output.gif"
        _run_tool(
            [ffmpeg, "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-hide_banner",
             "-loglevel", "error", *timing, "-i", str(src),
             "-vf", f"{vf_base},palettegen", str(palette)],
            "ffmpeg",
            "ffmpeg",
            job,
            timeout=300,
            ro_paths=(src,),
            rw_dirs=(stage,),
        )
        _run_tool(
            [ffmpeg, "-nostdin", "-protocol_whitelist", "file,pipe", "-y", "-hide_banner",
             "-loglevel", "error", *timing, "-i", str(src),
             "-i", str(palette), "-lavfi", f"{vf_base}[x];[x][1:v]paletteuse", str(temp_gif)],
            "ffmpeg",
            "ffmpeg",
            job,
            timeout=300,
            ro_paths=(src, palette),
            rw_dirs=(stage,),
        )
        return publish_parsed_file(temp_gif, stage, out, job)
