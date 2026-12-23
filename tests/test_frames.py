from dataclasses import replace
from itertools import count
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tracemalloc
from unittest import skipUnless
from unittest.mock import patch

from .support import TemporaryHome

from ame_toolkit.core import frames as frame_tools
from ame_toolkit.core.frames import (
    FrameIndex, FrameOptions, SourceChanged, build_frame_index, estimate_frames, extract_frames, format_timestamp,
    parse_timestamp, preview_frame, probe_video,
)
from ame_toolkit.core.jobs import Cancelled, Job


from ame_toolkit.core import sandbox

HAVE_VIDEO_TOOLS = bool(
    sandbox.system_tool("ffmpeg") and sandbox.system_tool("ffprobe") and sandbox.is_bwrap_available()
)


def make_video(path, *, rate=30, duration=10, frames=None, size="96x64", vfr=False,
               codec="mpeg4", filters=None, extra=()):
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
        "-i", f"testsrc2=size={size}:rate={rate}", "-t", str(duration), "-threads", "2",
        "-c:v", codec,
    ]
    if vfr:
        filters = "select='not(mod(n,3))+not(mod(n,7))'"
    if filters:
        command.extend(["-vf", filters, "-fps_mode", "passthrough"])
    if frames is not None:
        command.extend(["-frames:v", str(frames)])
    subprocess.run([*command, *extra, str(path)], check=True, capture_output=True, timeout=30)
    return path


def make_gap_video(path):
    return make_video(path, rate=100, duration=120, frames=1051, codec="libx264",
                      filters="setpts='PTS+if(gte(N,1050),100/TB,0)'", extra=("-bf", "0"))


class FrameOptionsTests(TemporaryHome):
    def test_timestamps_and_settings_validation(self):
        self.assertEqual(parse_timestamp("00:00:05.500"), 5.5)
        self.assertEqual(format_timestamp(59.9999), "00:01:00.000")
        for invalid in ("", "Inf", "-1", "1:60", "1e900000000"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_timestamp(invalid)
        for invalid in (dict(at=0, every_frame=5), dict(interval=0), dict(start=9, end=3),
                        dict(width=500), dict(quality=101), dict(prefix="../frame")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                FrameOptions(**invalid)

    def test_missing_ffprobe_is_actionable(self):
        path = self.home / "video.mp4"
        path.touch()
        with patch("ame_toolkit.core.pdftools.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "requires ffprobe"):
                probe_video(path)


class FrameErrorHandlingTests(TemporaryHome):
    def test_read_progress_skips_non_integer_frame_lines(self):
        import io

        reader = io.BytesIO(b"frame=3\nframe=N/A\nframe=7\nframe=9")
        self.assertEqual(frame_tools._read_progress(reader, 0), 7)
        self.assertEqual(reader.read(), b"frame=9")

    def test_preview_falls_back_to_ordinal_decode_when_exact_seek_fails(self):
        from unittest.mock import MagicMock

        info = MagicMock(path=self.home / "clip.mp4", stream=0)
        index = MagicMock()
        index.seek_pts.return_value = 2_000_000
        index.time.return_value = 2.0
        calls = []

        def fake_run(command, *_args, **_kwargs):
            calls.append(command)
            if len(calls) == 1:
                raise ValueError("ffmpeg failed")
            Path(command[-1]).write_bytes(b"png")
            return "", ""

        with patch.object(frame_tools, "_require_tool", return_value="/usr/bin/ffmpeg"), \
                patch.object(frame_tools, "_run_tool", side_effect=fake_run):
            data, elapsed = preview_frame(info, index, 60, 2.0, Job())
        self.assertEqual((data, elapsed), (b"png", 2.0))
        self.assertEqual(len(calls), 2)


@skipUnless(HAVE_VIDEO_TOOLS, "FFmpeg and FFprobe are required")
class FrameExtractionTests(TemporaryHome):
    def setUp(self):
        super().setUp()
        self.video = make_video(self.home / "Video with spaces.mp4")

    def test_exact_count_and_every_tenth_decoded_frame(self):
        info = probe_video(self.video)
        self.assertEqual((info.width, info.height, info.frame_count, info.rate), (96, 64, 300, 30))
        output = self.home / "all % frames"
        all_frames = extract_frames(self.video, output)
        self.assertEqual(all_frames.count, 300)
        self.assertEqual(len(list(output.glob("*.png"))), 300)
        every = extract_frames(self.video, self.home / "sampled", FrameOptions(every_frame=10))
        self.assertEqual(every.count, 30)
        for frame, sampled in ((1, 1), (11, 2), (291, 30)):
            self.assertEqual((output / f"frame_{frame:06d}.png").read_bytes(),
                             (every.directory / f"frame_{sampled:06d}.png").read_bytes())

    def test_single_frame_matches_preview_and_preserves_original_and_outputs(self):
        info = probe_video(self.video)
        index = build_frame_index(info, self.home, Job())
        self.assertEqual(index.count, 300)
        number = index.nearest(5.5)
        preview, timestamp = preview_frame(info, index, number, 0, Job())
        self.assertEqual(timestamp, 5.5)
        output = self.home / "frames"
        output.mkdir()
        occupied = output / "frame_000001.png"
        occupied.write_bytes(b"keep")
        original = self.video.read_bytes()
        result = extract_frames(self.video, output, FrameOptions(index=number))
        self.assertEqual(result.count, 1)
        self.assertEqual((output / "frame_000001-2.png").read_bytes(), preview)
        self.assertEqual(occupied.read_bytes(), b"keep")
        self.assertEqual(self.video.read_bytes(), original)

    def test_vfr_range_and_interval_follow_real_timestamps(self):
        video = make_video(self.home / "VFR.mkv", rate=10, frames=15, vfr=True)
        info = probe_video(video)
        table = build_frame_index(info, self.home, Job())
        self.assertEqual([table.time(n) for n in range(5)], [0, 0.3, 0.6, 0.7, 0.9])
        all_frames = extract_frames(video, self.home / "all_vfr")
        self.assertEqual(all_frames.count, 15)
        result = extract_frames(video, self.home / "range", FrameOptions(start=0.5, end=2.2, every_frame=2))
        self.assertEqual(result.count, 4)
        self.assertEqual((result.directory / "frame_000001.png").read_bytes(),
                         (all_frames.directory / "frame_000003.png").read_bytes())
        intervals = extract_frames(video, self.home / "intervals",
                                  FrameOptions(start=0.5, end=2.2, interval=0.5, timestamps=True))
        self.assertEqual(intervals.count, 4)
        self.assertEqual(sorted(path.name for path in intervals.directory.iterdir()), [
            f"frame_{pts:012d}us.png" for pts in (600000, 1200000, 1500000, 2100000)
        ])

    def test_readable_formats_aspect_ratio_and_quality(self):
        for fmt, codec in (("png", "png"), ("jpg", "mjpeg"), ("webp", "webp")):
            with self.subTest(fmt=fmt):
                result = extract_frames(self.video, self.home / fmt,
                                        FrameOptions(at=1, fmt=fmt, width=72, height=72, lossless=fmt == "webp"))
                path = result.directory / f"frame_000001.{fmt}"
                command = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height",
                           "-of", "csv=p=0", str(path)]
                self.assertEqual(subprocess.check_output(command, text=True).strip(), f"{codec},72,48")

    def test_cancel_cleans_staged_frames_and_keeps_unrelated_files(self):
        output = self.home / "output"
        output.mkdir()
        occupied = output / "frame_000001.png"
        occupied.write_bytes(b"existing")
        original = self.video.stat().st_size
        job = Job()
        with self.assertRaises(Cancelled):
            extract_frames(self.video, output, job=job, progress=lambda _: job.cancelled.set())
        self.assertEqual(list(output.iterdir()), [occupied])
        self.assertEqual(occupied.read_bytes(), b"existing")
        self.assertEqual(self.video.stat().st_size, original)

    def test_free_space_monitor_stops_active_extraction(self):
        output = self.home / "low"
        info = probe_video(self.video)
        real = shutil.disk_usage(self.home)
        # Trigger low space during decoding, before files can be published.
        with patch("ame_toolkit.core.frames.shutil.disk_usage",
                   side_effect=[real, real._replace(free=1024)]), \
                patch("ame_toolkit.core.frames.monotonic", side_effect=count()):
            with self.assertRaisesRegex(ValueError, r"low on space|scratch space is low"):
                extract_frames(self.video, output, info=info)
        self.assertEqual(list(output.iterdir()), [])

    def test_larger_video_uses_fixed_width_on_disk_index_and_bounded_python_memory(self):
        video = make_video(self.home / "long.mp4", duration=100, size="32x32")
        info = probe_video(video)
        tracemalloc.start()
        try:
            table = build_frame_index(info, self.home, Job())
            output = self.home / "long"
            result = extract_frames(video, output, FrameOptions(every_frame=2))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(table.count, 3000)
        self.assertEqual(table.path.stat().st_size, 8 * table.count)
        self.assertEqual(result.count, 1500)
        self.assertLess(peak, 8 * 1024 * 1024)

    def test_cli_display_free_and_large_estimate(self):
        output = self.home / "CLI output"
        result = subprocess.run(
            [sys.executable, "-m", "ame_toolkit", "media", "frames", str(self.video), str(output),
             "--at", "00:00:05.500", "--format", "jpg"],
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                 "DISPLAY": "", "WAYLAND_DISPLAY": ""},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Extracted 1 image", result.stdout)
        self.assertTrue((output / "frame_000001.jpg").is_file())
        info = probe_video(self.video)
        index = build_frame_index(info, self.home, Job())
        self.assertTrue(estimate_frames(info, FrameOptions(), output, index=replace(index, count=10000)).large)
        self.assertTrue(estimate_frames(info, FrameOptions(), output).large)

    def test_raw_m4v_preview_uses_decoded_ordinals_at_start_middle_and_end(self):
        video = make_video(self.home / "raw.m4v", duration=5, extra=("-f", "m4v"))
        info = probe_video(video)
        index = build_frame_index(info, self.home, Job())
        self.assertFalse(index.seekable)
        self.assertEqual(index.count, 150)
        output = extract_frames(video, self.home / "raw reference").directory
        for number in (0, 70, 100, 149):
            with self.subTest(frame=number + 1):
                preview, _ = preview_frame(info, index, number, 0, Job())
                self.assertEqual(preview, (output / f"frame_{number + 1:06d}.png").read_bytes())

    def test_fractional_rate_containers_and_avi_b_frame_with_missing_final_timestamp(self):
        formats = (
            (".mp4", "mpeg4", ()),
            (".mov", "mpeg4", ()),
            (".mkv", "ffv1", ()),
            (".webm", "libvpx-vp9", ()),
            (".avi", "mpeg4", ("-bf", "2")),
        )
        for ext, codec, extra in formats:
            with self.subTest(format=ext):
                video = make_video(self.home / f"clip{ext}", rate="30000/1001", duration=4,
                                   frames=100, codec=codec, extra=extra)
                info = probe_video(video)
                index = build_frame_index(info, self.home, Job())
                self.assertEqual(index.count, 100)
                if ext == ".avi":
                    self.assertFalse(index.timing_exact)
                    self.assertGreater(index.time(99), index.time(98))
                else:
                    self.assertTrue(index.timing_exact)
                    self.assertAlmostEqual(info.rate, 30000 / 1001, delta=0.04)
                output = extract_frames(video, self.home / f"ref{ext}").directory
                for number in (0, 68, 99):
                    preview, _ = preview_frame(info, index, number, 0, Job())
                    self.assertEqual(preview, (output / f"frame_{number + 1:06d}.png").read_bytes())

    def test_repeated_timestamps_keep_distinct_decoded_ordinals(self):
        video = make_video(self.home / "repeated.mkv", rate=10, frames=33, codec="ffv1",
                           filters="setpts='2*floor(N/2)'")
        info = probe_video(video)
        index = build_frame_index(info, self.home, Job())
        self.assertEqual(index.count, 33)
        self.assertEqual(index.time(20), index.time(21))
        self.assertEqual(index.nearest(2), 20)
        self.assertEqual(index.presented(2 - 0.00000025), 19)
        self.assertEqual(index.presented(2), 21)
        self.assertIsNone(index.seek_pts(20))
        self.assertIsNone(index.seek_pts(21))
        output = extract_frames(video, self.home / "duplicate timestamps", FrameOptions(timestamps=True))
        self.assertEqual(output.count, 33)
        first, _ = preview_frame(info, index, 20, 0, Job())
        second, _ = preview_frame(info, index, 21, 0, Job())
        self.assertEqual(first, (output.directory / "frame_000002000000us.png").read_bytes())
        self.assertEqual(second, (output.directory / "frame_000002000000us-2.png").read_bytes())
        self.assertNotEqual(first, second)

    def test_seek_uses_exact_pts_and_falls_back_to_the_ordinal(self):
        info = probe_video(self.video)
        index = build_frame_index(info, self.home, Job())
        target = 250
        output = extract_frames(self.video, self.home / "seek reference", FrameOptions(index=target)).directory
        expected = (output / "frame_000001.png").read_bytes()
        with patch.object(frame_tools, "_run_tool", wraps=frame_tools._run_tool) as run:
            preview, _ = preview_frame(info, index, target, 0, Job())
            self.assertEqual(run.call_count, 1)
            self.assertIn("-ss", run.call_args.args[0])
        self.assertEqual(preview, expected)

        with patch.object(FrameIndex, "seek_pts", return_value=index.pts(target) + 1), \
                patch.object(frame_tools, "_run_tool", wraps=frame_tools._run_tool) as run:
            preview, _ = preview_frame(info, index, target, 0, Job())
            self.assertEqual(run.call_count, 2)
            self.assertNotIn("-ss", run.call_args.args[0])
        self.assertEqual(preview, expected)

    def test_long_gap_counts_actual_frames_and_cli_requires_confirmation(self):
        video = make_gap_video(self.home / "gap.mp4")
        info = probe_video(video)
        index = build_frame_index(info, self.home, Job())
        options = FrameOptions(start=0, end=10.5)
        self.assertLess(info.rate * 10.5, 1000)
        self.assertEqual(index.presented(15), 1049)
        self.assertEqual(index.nearest(15), 1050)
        estimate = estimate_frames(info, options, self.home, index=index)
        self.assertTrue(estimate.exact)
        self.assertEqual(estimate.count, 1050)
        self.assertTrue(estimate.large)
        sampled = estimate_frames(info, replace(options, every_frame=10), self.home, index=index)
        self.assertEqual(sampled.count, 105)
        interval = estimate_frames(info, FrameOptions(interval=0.001), self.home, index=index)
        self.assertLessEqual(interval.count, index.count)
        self.assertTrue(estimate_frames(info, options, self.home).large)
        output = self.home / "confirmation"
        command = [sys.executable, "-m", "ame_toolkit", "media", "frames", str(video), str(output),
                   "--start", "0", "--end", "10.5"]
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        declined = subprocess.run(command, input="", text=True, capture_output=True, env=env)
        self.assertNotEqual(declined.returncode, 0)
        self.assertIn("Images: 1050", declined.stderr)
        self.assertIn("Use --yes", declined.stderr)
        self.assertFalse(output.exists())
        approved = subprocess.run([*command, "--yes"], input="", text=True, capture_output=True, env=env)
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertEqual(len(list(output.glob("*.png"))), 1050)

    def test_replaced_modified_and_deleted_sources_abort_before_publication(self):
        output = self.home / "stale"
        info = probe_video(self.video)
        # Same size and timestamp deliberately isolate the inode check.
        twin = self.home / "twin.mp4"
        shutil.copy2(self.video, twin)
        twin.replace(self.video)
        with self.assertRaisesRegex(SourceChanged, "Reload"):
            extract_frames(self.video, output, info=info)
        self.assertFalse(output.exists())

        info = probe_video(self.video)
        with self.video.open("ab") as handle:
            handle.write(b"changed")
        with self.assertRaises(SourceChanged):
            preview_frame(info, None, 0, 0, Job())
        self.video.unlink()
        with self.assertRaises(SourceChanged):
            build_frame_index(info, self.home, Job())

    def test_source_changed_during_extraction_cleans_stage(self):
        info = probe_video(self.video)
        twin = self.home / "twin.mp4"
        shutil.copy2(self.video, twin)
        output = self.home / "midstream"

        def replaced(_):
            twin.replace(self.video)

        with self.assertRaises(SourceChanged):
            extract_frames(self.video, output, info=info, progress=replaced)
        self.assertEqual(list(output.iterdir()), [])

    def test_high_resolution_preview_is_bounded_export_keeps_resolution(self):
        video = make_video(self.home / "HD.mp4", rate=5, frames=12, size="1920x1080")
        info = probe_video(video)
        index = build_frame_index(info, self.home, Job())
        frame, _ = preview_frame(info, index, 11, 0, Job())
        self.assertEqual(int.from_bytes(frame[16:20], "big"), 960)
        self.assertEqual(int.from_bytes(frame[20:24], "big"), 540)
        result = extract_frames(video, self.home / "HD frames", FrameOptions(index=11))
        with (result.directory / "frame_000001.png").open("rb") as handle:
            header = handle.read(24)
        self.assertEqual(int.from_bytes(header[16:20], "big"), 1920)
        self.assertEqual(int.from_bytes(header[20:24], "big"), 1080)

    def test_output_permissions_apply_umask_without_widening(self):
        for mask, expected in ((0o000, 0o644), (0o027, 0o640), (0o077, 0o600)):
            output = self.home / f"mode-{mask}"
            command = [sys.executable, "-m", "ame_toolkit", "media", "frames", str(self.video),
                       str(output), "--at", "0"]
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
            result = subprocess.run(command, capture_output=True, text=True, env=env, umask=mask)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stat.S_IMODE((output / "frame_000001.png").stat().st_mode), expected)
