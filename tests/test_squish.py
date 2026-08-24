import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import subprocess

from squish import (
    audio_bitrate_kbps,
    build_command,
    ensure_ffmpeg_ready,
    ffmpeg_encoders,
    find_sources,
    missing_ffmpeg_encoders,
    skip_reason,
    validate_output,
)


class FfmpegEncoderTests(unittest.TestCase):
    def test_parses_encoder_names(self) -> None:
        output = "\n".join(
            [
                "Encoders:",
                " V..... libsvtav1            SVT-AV1 encoder (codec av1)",
                " A....D libopus              libopus Opus (codec opus)",
                " V..... libx264              libx264 H.264 (codec h264)",
            ]
        )
        with patch(
            "squish.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr=""),
        ):
            self.assertEqual(
                ffmpeg_encoders("ffmpeg"), {"libsvtav1", "libopus", "libx264"}
            )

    def test_missing_encoders(self) -> None:
        with patch("squish.ffmpeg_encoders", return_value={"libopus"}):
            self.assertEqual(missing_ffmpeg_encoders("ffmpeg"), ["libsvtav1"])

    @patch("squish.shutil.which", side_effect=lambda name: name)
    @patch("squish.missing_ffmpeg_encoders", return_value=[])
    def test_ensure_ffmpeg_ready_passes(self, _missing: object, _which: object) -> None:
        ensure_ffmpeg_ready()

    @patch("squish.shutil.which", return_value=None)
    def test_ensure_ffmpeg_ready_requires_binaries(self, _which: object) -> None:
        with self.assertRaises(SystemExit) as ctx:
            ensure_ffmpeg_ready()
        self.assertIn("ffmpeg and ffprobe must be installed", str(ctx.exception))

    @patch("squish.shutil.which", side_effect=lambda name: name)
    @patch("squish.missing_ffmpeg_encoders", return_value=["libsvtav1"])
    def test_ensure_ffmpeg_ready_requires_encoders(
        self, _missing: object, _which: object
    ) -> None:
        with self.assertRaises(SystemExit) as ctx:
            ensure_ffmpeg_ready()
        self.assertIn("missing required encoders: libsvtav1", str(ctx.exception))


class AudioBitrateTests(unittest.TestCase):
    def test_stereo(self) -> None:
        self.assertEqual(audio_bitrate_kbps(2), 80)

    def test_mono(self) -> None:
        self.assertEqual(audio_bitrate_kbps(1), 80)

    def test_surround(self) -> None:
        self.assertEqual(audio_bitrate_kbps(6), 168)


class BuildCommandTests(unittest.TestCase):
    @patch("squish.probe_audio_channels", return_value=[2])
    def test_single_stereo_track(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertIn("-b:a", cmd)
        self.assertIn("80k", cmd)
        self.assertNotIn("-b:a:0", cmd)

    @patch("squish.probe_audio_channels", return_value=[2, 6])
    def test_multi_track_bitrates_follow_stream_order(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[cmd.index("-b:a:0") + 1], "80k")
        self.assertEqual(cmd[cmd.index("-b:a:1") + 1], "168k")

    @patch("squish.probe_audio_channels", return_value=[2, 6])
    def test_copies_non_av_streams(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[cmd.index("-c:s") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-c:t") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-c:d") + 1], "copy")

    @patch("squish.probe_audio_channels", return_value=[2])
    def test_overwrite_uses_y_flag(self, _mock_probe: object) -> None:
        cmd = build_command(
            Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30, overwrite=True
        )
        self.assertEqual(cmd[1], "-y")

    @patch("squish.probe_audio_channels", return_value=[2])
    def test_default_uses_n_flag(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[1], "-n")

    @patch("squish.probe_audio_channels", return_value=[6])
    def test_surround_normalizes_channel_layout(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertIn("-af", cmd)
        self.assertIn("aformat=channel_layouts=5.1", cmd)
        self.assertIn("168k", cmd)

    @patch("squish.probe_audio_channels", return_value=[2, 6])
    def test_multitrack_surround_filter_is_per_stream(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertNotIn("-af", cmd)
        self.assertEqual(cmd[cmd.index("-filter:a:1") + 1], "aformat=channel_layouts=5.1")


class SkipReasonTests(unittest.TestCase):
    def test_skips_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.touch()
            dst.touch()

            self.assertEqual(skip_reason(src, dst, force=False), "exists")

    def test_force_ignores_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.touch()
            dst.touch()

            self.assertIsNone(skip_reason(src, dst, force=True))

    @patch("squish.probe_video_codec", return_value="av1")
    def test_skips_av1_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertEqual(skip_reason(src, dst, force=False), "already av1")

    @patch("squish.probe_video_codec", return_value="av1")
    def test_force_reencodes_av1_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=True))

    @patch("squish.probe_video_codec", return_value="hevc")
    def test_encodes_non_av1_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=False))


class ValidateOutputTests(unittest.TestCase):
    def test_rejects_missing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.touch()
            self.assertFalse(validate_output(src, dst))

    def test_rejects_empty_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.touch()
            dst.touch()
            self.assertFalse(validate_output(src, dst))

    @patch("squish.probe_duration", side_effect=[3600.0, 3600.0])
    @patch("squish.probe_video_codec", return_value="av1")
    def test_accepts_valid_output(
        self, _mock_codec: object, _mock_duration: object
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.write_bytes(b"x")
            dst.write_bytes(b"x")
            self.assertTrue(validate_output(src, dst))

    @patch("squish.probe_duration", side_effect=[3600.0, 3600.0])
    @patch("squish.probe_video_codec", return_value="hevc")
    def test_rejects_non_av1_output(
        self, _mock_codec: object, _mock_duration: object
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.write_bytes(b"x")
            dst.write_bytes(b"x")
            self.assertFalse(validate_output(src, dst))

    @patch("squish.probe_duration", side_effect=[3600.0, 100.0])
    @patch("squish.probe_video_codec", return_value="av1")
    def test_rejects_duration_mismatch(
        self, _mock_codec: object, _mock_duration: object
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.write_bytes(b"x")
            dst.write_bytes(b"x")
            self.assertFalse(validate_output(src, dst))


class FindSourcesTests(unittest.TestCase):
    def test_finds_mkv_and_skips_av1_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "movie.mkv").touch()
            (root / "done.av1.mkv").touch()
            (root / "nested").mkdir(parents=True)
            (root / "nested" / "clip.mkv").touch()

            sources = find_sources(root)

            self.assertEqual(sources, [root / "movie.mkv", root / "nested" / "clip.mkv"])


if __name__ == "__main__":
    unittest.main()
