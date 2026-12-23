import shutil
import subprocess
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome

from ame_toolkit.core import mediatools, sandbox


class MediaToolsTests(TemporaryHome):
    def test_missing_ffmpeg_raises_actionable_error(self):
        src = self.home / "clip.mp4"
        src.write_bytes(b"fake")
        with patch.object(shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "ffmpeg"):
                mediatools.extract_audio(src, self.home / "out.mp3")
            with self.assertRaisesRegex(ValueError, "ffmpeg"):
                mediatools.trim_or_compress_video(src, self.home / "out.mp4")
            with self.assertRaisesRegex(ValueError, "ffmpeg"):
                mediatools.video_to_gif(src, self.home / "out.gif")

    def test_validation_guards(self):
        src = self.home / "clip.mp4"
        src.write_bytes(b"fake")
        with self.assertRaisesRegex(ValueError, "mp3 or wav"):
            mediatools.extract_audio(src, self.home / "out.ogg", fmt="ogg")
        with self.assertRaisesRegex(ValueError, "CRF"):
            mediatools.trim_or_compress_video(src, self.home / "out.mp4", crf=99)
        with self.assertRaisesRegex(ValueError, "FPS"):
            mediatools.video_to_gif(src, self.home / "out.gif", fps=120)

    @unittest.skipUnless(
        sandbox.system_tool("ffmpeg") and sandbox.is_bwrap_available(),
        "ffmpeg and usable bubblewrap required",
    )
    def test_ffmpeg_extract_compress_and_gif(self):
        src = self.home / "synth.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(src),
            ],
            check=True,
        )
        wav = mediatools.extract_audio(src, self.home / "audio.wav", fmt="wav")
        self.assertTrue(wav.is_file())
        self.assertGreater(wav.stat().st_size, 0)

        comp, before, after = mediatools.trim_or_compress_video(
            src, self.home / "small.mp4", start="0", end="0.5", crf=32, max_height=80,
        )
        self.assertTrue(comp.is_file())
        self.assertEqual(before, src.stat().st_size)
        self.assertGreater(after, 0)

        gif = mediatools.video_to_gif(src, self.home / "clip.gif", duration="0.5", fps=6, width=120)
        self.assertTrue(gif.read_bytes().startswith(b"GIF"))


if __name__ == "__main__":
    unittest.main()
