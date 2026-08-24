import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from squish import audio_bitrate_kbps, build_command, find_sources, skip_reason, validate_output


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
