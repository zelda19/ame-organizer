"""Frame extraction and on-demand previews using local FFmpeg tools."""

from dataclasses import dataclass
from decimal import Decimal, DecimalException
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
from struct import Struct
from tempfile import TemporaryDirectory
from time import monotonic

from .jobs import Job
from .pdftools import OutputExists, _require_tool, _run_tool, publish_new, require_output_dir, require_regular_file


VIDEO_EXTENSIONS = frozenset((".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"))
FRAME_FORMATS = ("png", "jpg", "webp")
DISK_RESERVE = 16 * 1024 * 1024
_DEMUX = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi,m4v"]
_TIMESTAMP = Struct("<q")
_SHOWINFO = re.compile(r"\bn:\s*\d+\s+pts:\s*(-?\d+|NOPTS)")
_MICROSECOND = 1_000_000


class SourceChanged(ValueError):
    def __init__(self):
        super().__init__("The video changed or is unavailable. Reload the video before continuing.")


def _source_identity(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    except OSError:
        pass
    raise SourceChanged()


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    stream: int
    width: int
    height: int
    duration: float | None
    rate: float | None
    frame_count: int | None
    identity: tuple[int, int, int, int]
    seekable: bool

    @property
    def size(self):
        return self.identity[2]

    def check_source(self):
        if _source_identity(self.path) != self.identity:
            raise SourceChanged()


@dataclass(frozen=True)
class FrameOptions:
    fmt: str = "png"
    at: float | None = None
    index: int | None = None
    every_frame: int | None = None
    interval: float | None = None
    start: float | None = None
    end: float | None = None
    width: int | None = None
    height: int | None = None
    keep_aspect: bool = True
    quality: int = 85
    lossless: bool = False
    prefix: str = "frame"
    timestamps: bool = False

    def __post_init__(self):
        if self.fmt not in FRAME_FORMATS:
            raise ValueError("Choose PNG, JPEG, or WebP.")
        if sum(value is not None for value in (self.at, self.index, self.every_frame, self.interval)) > 1:
            raise ValueError("Choose one sampling method.")
        if self.single and (self.start is not None or self.end is not None):
            raise ValueError("A single frame does not use a timestamp range.")
        if self.index is not None and self.index < 0:
            raise ValueError("The frame index must be non-negative.")
        if self.every_frame is not None and self.every_frame < 1:
            raise ValueError("Frame step must be at least 1.")
        for value in (self.at, self.interval, self.start, self.end):
            if value is not None and (not math.isfinite(value) or not 0 <= value < 2**53 / _MICROSECOND):
                raise ValueError("Enter a finite, non-negative time within the supported range.")
        if self.interval is not None and self.interval < 1 / _MICROSECOND:
            raise ValueError("Time interval must be at least one microsecond.")
        if self.end is not None and self.end <= (self.start or 0):
            raise ValueError("End time must be later than start time.")
        if self.width is not None or self.height is not None:
            if not (1 <= (self.width or 0) <= 16384 and 1 <= (self.height or 0) <= 16384):
                raise ValueError("Enter both output dimensions between 1 and 16384.")
        if not 1 <= self.quality <= 100:
            raise ValueError("Quality must be between 1 and 100.")
        if not self.prefix.strip() or self.prefix in (".", "..") or any(c in self.prefix for c in "/\x00"):
            raise ValueError("Enter a filename prefix without directory separators.")
        if len(self.prefix.encode()) > 180:
            raise ValueError("The filename prefix is too long.")

    @property
    def single(self):
        return self.at is not None or self.index is not None


@dataclass(frozen=True)
class FrameEstimate:
    count: int | None
    size: int | None
    available: int
    exact: bool = False

    @property
    def count_label(self):
        return "Images" if self.exact else "Estimated images"

    @property
    def large(self):
        return (self.count is None or self.count >= 1000
                or self.size is None or self.size >= min(1024**3, self.available // 2))


@dataclass(frozen=True)
class FrameProgress:
    count: int
    rate: float


@dataclass(frozen=True)
class FrameResult:
    directory: Path
    count: int
    size: int
    elapsed: float


def parse_timestamp(value: str) -> float:
    try:
        parts = [Decimal(part) for part in value.strip().split(":")]
        if not 1 <= len(parts) <= 3 or any(not part.is_finite() or part < 0 for part in parts):
            raise ValueError
        if len(parts) > 1 and (any(part != part.to_integral_value() for part in parts[:-1])
                               or any(part >= 60 for part in parts[1:])):
            raise ValueError
        seconds = float(sum(part * 60**index for index, part in enumerate(reversed(parts))))
        if not math.isfinite(seconds) or seconds >= 2**53 / _MICROSECOND:
            raise ValueError
        return seconds
    except (DecimalException, ValueError, OverflowError):
        raise ValueError("Enter seconds or a timestamp such as 00:00:05.500.") from None


def format_timestamp(seconds: float) -> str:
    total = max(0, round(seconds * 1000))
    minutes, rest = divmod(total, 60_000)
    hours, minutes = divmod(minutes, 60)
    whole, ms = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{whole:02}.{ms:03}"


def _number(value, parse):
    try:
        result = parse(value)
        return result if result > 0 and math.isfinite(result) else None
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None


def probe_video(source: Path, job: Job | None = None) -> VideoInfo:
    src = require_regular_file(source, "video file")
    identity = _source_identity(src)
    ffprobe = _require_tool("ffprobe", "ffmpeg")
    stdout, _ = _run_tool(
        [ffprobe, "-v", "error", *_DEMUX, "-select_streams", "V:0", "-show_entries",
         "stream=index,width,height,duration,avg_frame_rate,nb_frames:stream_side_data=rotation:format=duration,format_name",
         "-of", "json", str(src)],
        "ffprobe", "ffmpeg", job or Job(), ro_paths=(src,),
    )
    try:
        data = json.loads(stdout)
        stream = data["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError):
        raise ValueError("No readable video stream was found.") from None
    side_data = stream.get("side_data_list", ())
    if any(abs(int(side.get("rotation", 0))) % 180 == 90 for side in side_data):
        width, height = height, width
    duration = _number(stream.get("duration"), float) or _number(data.get("format", {}).get("duration"), float)
    containers = set(data.get("format", {}).get("format_name", "").split(","))
    info = VideoInfo(src, stream["index"], width, height, duration,
                     _number(stream.get("avg_frame_rate"), lambda v: float(Fraction(v))),
                     _number(stream.get("nb_frames"), int), identity,
                     bool(containers & {"mov", "matroska", "webm"}))
    info.check_source()
    return info


def destination_space(directory: Path) -> int:
    parent = directory if directory.exists() else directory.parent
    return shutil.disk_usage(require_output_dir(parent)).free


def estimate_frames(info: VideoInfo, options: FrameOptions, directory: Path,
                    *, index=None, available: int | None = None) -> FrameEstimate:
    count = index.count if index is not None else None
    bounded = options.start is not None or options.end is not None
    exact = count is not None and not bounded
    if options.single:
        count = 1
        exact = options.index is not None
    elif index is not None and index.timing_exact:
        start = index.lower_bound(options.start or 0) if bounded else 0
        end = index.lower_bound(options.end) if options.end is not None else index.count
        count = max(0, end - start)
        exact = True
        if options.interval:
            # Sparse periods can leave empty buckets. The endpoints bound occupied buckets.
            if count:
                origin = _micros(options.start or 0)
                step = _micros(options.interval)
                first = (_micros(index.time(start)) - origin) // step
                last = (_micros(index.time(end - 1)) - origin) // step
                count = min(count, last - first + 1)
            exact = count <= 1 and end - start <= 1
    elif options.interval:
        exact = False
    if count is not None and options.every_frame:
        count = (count + options.every_frame - 1) // options.every_frame
    width, height = options.width or info.width, options.height or info.height
    bytes_per_pixel = 8 if options.fmt == "png" else 4
    size = count * max(4096, width * height * bytes_per_pixel) if count is not None else None
    return FrameEstimate(count, size, destination_space(directory) if available is None else available, exact)


def _micros(seconds):
    return round(seconds * _MICROSECOND)


def _ffmpeg(src: Path, *, seek: float | None = None):
    command = [_require_tool("ffmpeg", "ffmpeg"), "-nostdin", "-hide_banner", "-nostats",
               "-filter_threads", "2", *_DEMUX, "-threads", "2"]
    if seek is not None:
        command.extend(["-copyts", "-seek_timestamp", "1", "-ss", f"{seek:.6f}"])
    return [*command, "-i", str(src)]


def _video_map(info):
    return ["-map", f"0:{info.stream}", "-an", "-sn", "-dn"]


def _filters(options: FrameOptions):
    filters = ["settb=AVTB", "setpts=PTS-STARTPTS"]
    start = options.start or 0
    if options.start is not None or options.end is not None:
        trim = f"trim=start={start:.6f}"
        if options.end is not None:
            trim += f":end={options.end:.6f}"
        filters.append(trim)
    if options.index is not None:
        filters.append(f"select='eq(n,{options.index})'")
    elif options.at is not None:
        filters.append(f"select='gte(pts,{_micros(options.at)})'")
    elif options.every_frame:
        filters.append(f"select='not(mod(n,{options.every_frame}))'")
    elif options.interval:
        origin = _micros(start)
        step = _micros(options.interval)
        bucket = f"floor((pts-{origin})/{step})"
        previous = f"floor((prev_selected_pts-{origin})/{step})"
        filters.append(f"select='isnan(prev_selected_pts)+gt({bucket},{previous})'")
    if options.width and options.height:
        aspect = ":force_original_aspect_ratio=decrease" if options.keep_aspect else ""
        filters.extend([f"scale={options.width}:{options.height}{aspect}:flags=lanczos", "setsar=1"])
    return filters


def _codec(options):
    if options.fmt == "png":
        return ["-c:v", "png"]
    if options.fmt == "jpg":
        qscale = round(31 - (options.quality - 1) * 29 / 99)
        return ["-c:v", "mjpeg", "-q:v", str(qscale), "-pix_fmt", "yuvj444p"]
    return ["-c:v", "libwebp", "-lossless", str(int(options.lossless)), "-quality", str(options.quality)]


def _read_progress(reader, count):
    while True:
        position = reader.tell()
        line = reader.readline()
        if not line.endswith(b"\n"):
            reader.seek(position)
            return count
        if line.startswith(b"frame="):
            try:
                count = int(line.partition(b"=")[2])
            except ValueError:
                continue


def _timestamps(log_file):
    for line in log_file:
        if "Parsed_showinfo" in line and (match := _SHOWINFO.search(line)):
            yield None if match[1] == "NOPTS" else int(match[1])


def _publish_frame(temporary, output, prefix, ext):
    destination = output / f"{prefix}.{ext}"
    index = 2
    while True:
        try:
            return publish_new(temporary, destination)
        except OutputExists:
            destination = output / f"{prefix}-{index}.{ext}"
            index += 1


def extract_frames(source: Path, directory: Path, options: FrameOptions = FrameOptions(),
                   *, info: VideoInfo | None = None, job: Job | None = None, progress=None) -> FrameResult:
    job = job or Job()
    job.check()
    started = monotonic()
    current = probe_video(source, job) if info is None else info
    src = Path(os.path.abspath(source.expanduser()))
    if src != current.path:
        raise SourceChanged()
    current.check_source()
    command = _ffmpeg(src)
    output = directory.expanduser().absolute()
    require_output_dir(output.parent)
    output.mkdir(exist_ok=True)
    output = require_output_dir(output)
    if shutil.disk_usage(output).free < DISK_RESERVE:
        raise ValueError("The output folder has less than 16 MiB free.")
    with TemporaryDirectory(prefix=".ame-frames-", dir=output) as temporary:
        stage = Path(temporary)
        progress_file = stage / "progress"
        log_file = stage / "ffmpeg.log"
        filters = _filters(options)
        if options.timestamps:
            filters.append("showinfo=checksum=0")
        count = 0
        last = started

        with progress_file.open("w+b") as feed, progress_file.open("rb") as reader, log_file.open("w+b") as log:
            def poll():
                nonlocal count, last
                now = monotonic()
                if now - last < 0.2:
                    return
                last = now
                current.check_source()
                if shutil.disk_usage(output).free < DISK_RESERVE:
                    raise ValueError("Extraction stopped because the output folder is low on space.")
                emitted = _read_progress(reader, count)
                if emitted != count and progress:
                    progress(FrameProgress(emitted, emitted / max(now - started, 0.001)))
                count = emitted

            current.check_source()
            try:
                _run_tool(
                    [*command, *_video_map(current), "-loglevel", "info" if options.timestamps else "error",
                     "-vf", ",".join(filters), "-fps_mode", "passthrough", "-threads", "2", *_codec(options),
                     *(["-frames:v", "1"] if options.single else []), "-progress", "pipe:1", "-start_number", "1",
                     "-f", "image2", str(stage).replace("%", "%%") + f"/%09d.{options.fmt}"],
                    "ffmpeg", "ffmpeg", job, timeout=3600, ro_paths=(src,), rw_dirs=(stage,),
                    stdout_file=feed, stderr_file=log, poll=poll,
                )
            finally:
                current.check_source()
            count = _read_progress(reader, count)
        if not count:
            raise ValueError("No decoded frames matched the selection.")
        if progress:
            progress(FrameProgress(count, count / max(monotonic() - started, 0.001)))

        size = 0
        with log_file.open(encoding="utf-8", errors="replace") as log:
            times = _timestamps(log)
            step = max(1, _micros(1 / (current.rate or 30)))
            previous_pts = -step
            for index in range(1, count + 1):
                job.check()
                frame = stage / f"{index:09d}.{options.fmt}"
                suffix = f"{index:06d}"
                if options.timestamps:
                    pts = next(times, None)
                    if pts is None:
                        pts = previous_pts + step
                    previous_pts = pts
                    # Microseconds keep high-frame-rate inputs distinct even when milliseconds repeat.
                    suffix = f"{max(0, pts):012d}us"
                frame_info = frame.stat()
                size += frame_info.st_size
                os.chmod(frame, stat.S_IMODE(frame_info.st_mode) & 0o644)
                current.check_source()
                _publish_frame(frame, output, f"{options.prefix}_{suffix}", options.fmt)
    return FrameResult(output, count, size, monotonic() - started)


@dataclass(frozen=True)
class FrameIndex:
    path: Path
    count: int
    origin: int
    timing_exact: bool
    seekable: bool

    def pts(self, index):
        if not 0 <= index < self.count:
            raise IndexError(index)
        with self.path.open("rb") as handle:
            handle.seek(index * _TIMESTAMP.size)
            return _TIMESTAMP.unpack(handle.read(_TIMESTAMP.size))[0]

    def time(self, index):
        return (self.pts(index) - self.origin) / _MICROSECOND

    def lower_bound(self, seconds, *, after=False):
        offset = math.floor(seconds * _MICROSECOND) + 1 if after else _micros(seconds)
        target = self.origin + offset
        low, high = 0, self.count
        with self.path.open("rb") as handle:
            while low < high:
                mid = (low + high) // 2
                handle.seek(mid * _TIMESTAMP.size)
                if _TIMESTAMP.unpack(handle.read(_TIMESTAMP.size))[0] < target:
                    low = mid + 1
                else:
                    high = mid
        return low

    def nearest(self, seconds):
        """Find the first frame at or after the manual seek position."""
        return min(self.lower_bound(seconds), self.count - 1)

    def presented(self, seconds):
        """Find the most recent frame whose presentation time has elapsed."""
        return max(0, self.lower_bound(seconds, after=True) - 1)

    def seek_pts(self, number):
        if not self.seekable or self.time(number) < 2:
            return None
        pts = self.pts(number)
        if ((number > 0 and self.pts(number - 1) == pts)
                or (number + 1 < self.count and self.pts(number + 1) == pts)):
            return None
        return pts if pts >= _MICROSECOND else None


def _parse_pts(value):
    try:
        return round(Decimal(value) * _MICROSECOND)
    except (DecimalException, ValueError, OverflowError):
        return None


def build_frame_index(info: VideoInfo, directory: Path, job: Job) -> FrameIndex:
    info.check_source()
    ffprobe = _require_tool("ffprobe", "ffmpeg")
    raw = directory / "timestamps.txt"
    indexed = directory / "timestamps.bin"
    log = directory / "ffprobe.log"
    last_check = monotonic()

    def poll():
        nonlocal last_check
        now = monotonic()
        if now - last_check >= 0.5:
            last_check = now
            info.check_source()
            if shutil.disk_usage(directory).free < DISK_RESERVE:
                raise ValueError("The temporary folder is low on space.")

    with raw.open("wb") as handle, log.open("w+b") as errors:
        _run_tool(
            [ffprobe, "-v", "error", *_DEMUX, "-select_streams", str(info.stream),
             "-show_entries", "frame=pts_time,best_effort_timestamp_time",
             "-of", "compact=p=1:nk=0", str(info.path)],
            "ffprobe", "ffmpeg", job, timeout=3600, ro_paths=(info.path,),
            stdout_file=handle, stderr_file=errors, poll=poll,
        )
    info.check_source()
    count = 0
    origin = None
    last = None
    timing_exact = True
    seekable = info.seekable
    step = max(1, _micros(1 / (info.rate or 30)))
    with raw.open() as reader, indexed.open("wb") as target:
        for line in reader:
            if not line.startswith("frame|"):
                continue
            job.check()
            if count % 1024 == 0:
                poll()
            fields = dict(field.split("=", 1) for field in line.strip().split("|")[1:] if "=" in field)
            pts = _parse_pts(fields.get("best_effort_timestamp_time", "N/A"))
            seekable = seekable and pts is not None and _parse_pts(fields.get("pts_time", "N/A")) == pts
            if pts is None or (last is not None and pts < last):
                timing_exact = False
                pts = last + step if pts is None and last is not None else last or 0
            if origin is None:
                origin = pts
            last = pts
            target.write(_TIMESTAMP.pack(pts))
            count += 1
    raw.unlink()
    log.unlink()
    info.check_source()
    if origin is None:
        raise ValueError("No decoded video frames were found.")
    return FrameIndex(indexed, count, origin, timing_exact, seekable and timing_exact)


def preview_frame(info: VideoInfo, index: FrameIndex | None, number: int, timestamp: float,
                  job: Job) -> tuple[bytes, float]:
    info.check_source()
    seek_pts = index.seek_pts(number) if index is not None else None
    elapsed = index.time(number) if index is not None else timestamp
    with TemporaryDirectory(prefix="ame-preview-") as temporary:
        directory = Path(temporary)
        destination = directory / "preview.png"
        log_path = directory / "preview.log"

        def decode(filters, seek=None):
            destination.unlink(missing_ok=True)
            info.check_source()
            try:
                with log_path.open("w+b") as log_file:
                    _run_tool(
                        [*_ffmpeg(info.path, seek=seek), *_video_map(info), "-loglevel", "info",
                         "-vf", ",".join([*filters, "showinfo=checksum=0",
                                          "scale='min(iw,960)':'min(ih,540)':force_original_aspect_ratio=decrease"]),
                         "-frames:v", "1", "-threads", "2", "-c:v", "png", "-f", "image2", "-update", "1",
                         str(destination)],
                        "ffmpeg", "ffmpeg", job, ro_paths=(info.path,), rw_dirs=(directory,), stderr_file=log_file,
                    )
            finally:
                info.check_source()
            with log_path.open(encoding="utf-8", errors="replace") as log:
                return next(_timestamps(log), None)

        if seek_pts is not None:
            try:
                pts = decode(["settb=AVTB", f"trim=end_pts={seek_pts + 1}",
                              f"select='eq(pts,{seek_pts})'"], (seek_pts - _MICROSECOND) / _MICROSECOND)
            except SourceChanged:
                raise
            except ValueError:
                pts = None
            if pts == seek_pts and destination.exists():
                return destination.read_bytes(), elapsed
        options = FrameOptions(index=number) if index is not None or timestamp == 0 else FrameOptions(at=timestamp)
        pts = decode(_filters(options))
        if not destination.exists():
            raise ValueError("No frame exists at this timestamp.")
        if index is None and pts is not None:
            elapsed = pts / _MICROSECOND
        return destination.read_bytes(), elapsed
