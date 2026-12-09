import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from squish import (
    DEFAULT_CRF,
    DEFAULT_PRESET,
    ToolPaths,
    audio_bitrate_kbps,
    build_command,
    ensure_ffmpeg_ready,
    ffmpeg_encoders,
    find_sources,
    is_stale_statistics_key,
    main,
    missing_ffmpeg_encoders,
    parse_args,
    probe_video_codec,
    skip_reason,
    stale_metadata_strip_args,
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

    def test_accepts_explicit_binary_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ffmpeg = Path(tmp) / "ffmpeg"
            ffprobe = Path(tmp) / "ffprobe"
            ffmpeg.touch()
            ffprobe.touch()
            ffmpeg.chmod(0o755)
            ffprobe.chmod(0o755)
            with patch("squish.missing_ffmpeg_encoders", return_value=[]):
                tools = ensure_ffmpeg_ready(str(ffmpeg), str(ffprobe))
            self.assertEqual(tools.ffmpeg, str(ffmpeg.resolve()))
            self.assertEqual(tools.ffprobe, str(ffprobe.resolve()))

    def test_rejects_missing_explicit_path(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            ensure_ffmpeg_ready("/no/such/ffmpeg", "/no/such/ffprobe")
        self.assertIn("ffmpeg and ffprobe must be installed", str(ctx.exception))


class ParseArgsTests(unittest.TestCase):
    def test_default_preset_and_crf(self) -> None:
        args = parse_args([])
        self.assertEqual(args.preset, DEFAULT_PRESET)
        self.assertEqual(args.crf, DEFAULT_CRF)
        self.assertEqual(args.ffmpeg, "ffmpeg")
        self.assertEqual(args.ffprobe, "ffprobe")

    def test_custom_binary_paths(self) -> None:
        args = parse_args(
            [
                "--ffmpeg",
                "/opt/jellyfin-ffmpeg/ffmpeg",
                "--ffprobe",
                "/opt/jellyfin-ffmpeg/ffprobe",
                ".",
            ]
        )
        self.assertEqual(args.ffmpeg, "/opt/jellyfin-ffmpeg/ffmpeg")
        self.assertEqual(args.ffprobe, "/opt/jellyfin-ffmpeg/ffprobe")

    def test_codec_filter_is_repeatable(self) -> None:
        args = parse_args(["--codec", "h264", "--codec", "mpeg4", "."])
        self.assertEqual(args.codecs, frozenset({"h264", "mpeg4"}))

    def test_codec_filter_accepts_comma_separated_aliases(self) -> None:
        args = parse_args(["--codec", "H.264,xvid,mpeg2", "."])
        self.assertEqual(args.codecs, frozenset({"h264", "mpeg4", "mpeg2video"}))


class ProbePathTests(unittest.TestCase):
    @patch("squish.subprocess.run")
    def test_probe_uses_configured_ffprobe(self, run: MagicMock) -> None:
        run.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"streams": [{"codec_name": "h264"}]}), stderr=""
        )
        probe_video_codec(Path("movie.mkv"), ffprobe="/opt/jellyfin-ffmpeg/ffprobe")
        self.assertEqual(run.call_args.args[0][0], "/opt/jellyfin-ffmpeg/ffprobe")


class DryRunTests(unittest.TestCase):
    @patch("squish.ensure_ffmpeg_ready")
    @patch("squish.skip_reason", return_value=None)
    @patch("squish.find_sources")
    @patch("squish.build_command")
    def test_command_is_safe_to_paste_into_a_posix_shell(
        self,
        build_command_mock: MagicMock,
        find_sources_mock: MagicMock,
        _skip_reason_mock: MagicMock,
        _ensure_ffmpeg_ready_mock: MagicMock,
    ) -> None:
        src = Path("/tmp/Austin Powers' Movie (1997).mkv")
        dst = Path("/tmp/Austin Powers' Movie (1997).av1.mkv")
        command = ["ffmpeg", "-n", "-i", str(src), "-map", "0", str(dst)]
        find_sources_mock.return_value = [src]
        build_command_mock.return_value = command

        with patch("builtins.print") as print_mock:
            main(["--dry-run", "."])

        rendered = print_mock.call_args.args[0]
        self.assertEqual(shlex.split(rendered), command)


class SkipPrintTests(unittest.TestCase):
    @patch("squish.ensure_ffmpeg_ready")
    @patch("squish.skip_reason", return_value="no video")
    @patch("squish.find_sources")
    def test_prints_no_video_skip(
        self,
        find_sources_mock: MagicMock,
        _skip_reason_mock: MagicMock,
        _ensure_ffmpeg_ready_mock: MagicMock,
    ) -> None:
        src = Path("/tmp/podcast.mp4")
        find_sources_mock.return_value = [src]

        with patch("builtins.print") as print_mock:
            main(["--dry-run", "."])

        print_mock.assert_called_with(f"skipping (no video): {src}")

    @patch("squish.ensure_ffmpeg_ready")
    @patch("squish.skip_reason", return_value="already av1")
    @patch("squish.find_sources")
    def test_prints_already_av1_skip_for_mp4(
        self,
        find_sources_mock: MagicMock,
        _skip_reason_mock: MagicMock,
        _ensure_ffmpeg_ready_mock: MagicMock,
    ) -> None:
        src = Path("/tmp/movie.mp4")
        find_sources_mock.return_value = [src]

        with patch("builtins.print") as print_mock:
            main(["--dry-run", "."])

        print_mock.assert_called_with(f"skipping (already av1): {src}")

    @patch("squish.ensure_ffmpeg_ready")
    @patch("squish.skip_reason", return_value="codec")
    @patch("squish.find_sources")
    def test_prints_codec_skip(
        self,
        find_sources_mock: MagicMock,
        _skip_reason_mock: MagicMock,
        _ensure_ffmpeg_ready_mock: MagicMock,
    ) -> None:
        src = Path("/tmp/movie.mkv")
        find_sources_mock.return_value = [src]

        with patch("builtins.print") as print_mock:
            main(["--dry-run", "."])

        print_mock.assert_called_with(f"skipping (codec not selected): {src}")


class ToolPathWiringTests(unittest.TestCase):
    @patch("squish.squish_file", return_value=True)
    @patch("squish.build_command", return_value=["ffmpeg"])
    @patch("squish.skip_reason", return_value=None)
    @patch("squish.find_sources")
    @patch(
        "squish.ensure_ffmpeg_ready",
        return_value=ToolPaths(
            ffmpeg="/opt/jellyfin-ffmpeg/ffmpeg",
            ffprobe="/opt/jellyfin-ffmpeg/ffprobe",
        ),
    )
    def test_main_passes_tools_everywhere(
        self,
        ensure_mock: MagicMock,
        find_mock: MagicMock,
        skip_mock: MagicMock,
        build_mock: MagicMock,
        squish_mock: MagicMock,
    ) -> None:
        find_mock.return_value = [Path("/tmp/movie.mkv")]
        main(
            [
                "--ffmpeg",
                "/opt/jellyfin-ffmpeg/ffmpeg",
                "--ffprobe",
                "/opt/jellyfin-ffmpeg/ffprobe",
                "--codec",
                "h264",
                ".",
            ]
        )
        ensure_mock.assert_called_once_with(
            "/opt/jellyfin-ffmpeg/ffmpeg", "/opt/jellyfin-ffmpeg/ffprobe"
        )
        self.assertEqual(
            skip_mock.call_args.kwargs["ffprobe"], "/opt/jellyfin-ffmpeg/ffprobe"
        )
        self.assertEqual(skip_mock.call_args.kwargs["codecs"], frozenset({"h264"}))
        self.assertEqual(
            build_mock.call_args.kwargs["ffmpeg"], "/opt/jellyfin-ffmpeg/ffmpeg"
        )
        self.assertEqual(
            build_mock.call_args.kwargs["ffprobe"], "/opt/jellyfin-ffmpeg/ffprobe"
        )
        self.assertEqual(
            squish_mock.call_args.kwargs["ffprobe"], "/opt/jellyfin-ffmpeg/ffprobe"
        )


class AudioBitrateTests(unittest.TestCase):
    def test_stereo(self) -> None:
        self.assertEqual(audio_bitrate_kbps(2), 80)

    def test_mono(self) -> None:
        self.assertEqual(audio_bitrate_kbps(1), 80)

    def test_surround(self) -> None:
        self.assertEqual(audio_bitrate_kbps(6), 168)


class BuildCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch("squish.stale_metadata_strip_args", return_value=[])
        self.addCleanup(patcher.stop)
        patcher.start()

    @patch("squish.probe_audio_channels", return_value=[2])
    def test_single_stereo_track(self, _mock_probe: object) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertIn("-b:a", cmd)
        self.assertIn("80k", cmd)
        self.assertNotIn("-b:a:0", cmd)

    @patch("squish.probe_audio_channels", return_value=[2, 6])
    def test_multi_track_bitrates_follow_stream_order(
        self, _mock_probe: object
    ) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[cmd.index("-b:a:0") + 1], "80k")
        self.assertEqual(cmd[cmd.index("-b:a:1") + 1], "168k")

    @patch("squish.probe_audio_channels", return_value=[2, 6])
    def test_copies_subtitles_and_attachments_but_drops_data(
        self, _mock_probe: object
    ) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[cmd.index("-c:s") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-c:t") + 1], "copy")
        self.assertNotIn("-c:d", cmd)
        maps = [cmd[index + 1] for index, arg in enumerate(cmd) if arg == "-map"]
        self.assertEqual(maps, ["0", "-0:d"])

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
    def test_multitrack_surround_filter_is_per_stream(
        self, _mock_probe: object
    ) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertNotIn("-af", cmd)
        self.assertEqual(
            cmd[cmd.index("-filter:a:1") + 1], "aformat=channel_layouts=5.1"
        )

    @patch("squish.probe_audio_channels", return_value=[2])
    def test_uses_configured_binary_paths(self, probe: MagicMock) -> None:
        cmd = build_command(
            Path("movie.mkv"),
            Path("movie.av1.mkv"),
            preset=6,
            crf=30,
            ffmpeg="/opt/jellyfin-ffmpeg/ffmpeg",
            ffprobe="/opt/jellyfin-ffmpeg/ffprobe",
        )
        self.assertEqual(cmd[0], "/opt/jellyfin-ffmpeg/ffmpeg")
        probe.assert_called_once_with(
            Path("movie.mkv"), ffprobe="/opt/jellyfin-ffmpeg/ffprobe"
        )


class StaleMetadataTests(unittest.TestCase):
    def test_detects_mkvmerge_statistics_keys(self) -> None:
        self.assertTrue(is_stale_statistics_key("BPS-eng"))
        self.assertTrue(is_stale_statistics_key("NUMBER_OF_BYTES"))
        self.assertTrue(is_stale_statistics_key("_STATISTICS_TAGS-eng"))
        self.assertFalse(is_stale_statistics_key("title"))
        self.assertFalse(is_stale_statistics_key("ENCODER"))

    @patch("squish.probe_audio_channels", return_value=[2])
    @patch(
        "squish.stale_metadata_strip_args",
        return_value=["-metadata:s:0", "BPS-eng=", "-metadata:s:1", "DURATION-eng="],
    )
    def test_build_command_includes_strip_args(
        self, _strip: object, _audio: object
    ) -> None:
        cmd = build_command(Path("movie.mkv"), Path("movie.av1.mkv"), preset=6, crf=30)
        self.assertEqual(cmd[cmd.index("-metadata:s:0") + 1], "BPS-eng=")
        self.assertEqual(cmd[cmd.index("-metadata:s:1") + 1], "DURATION-eng=")

    def test_stale_metadata_strip_args_from_probe(self) -> None:
        payload = {
            "format": {"tags": {"_STATISTICS_TAGS-eng": "BPS DURATION"}},
            "streams": [
                {"index": 0, "tags": {"BPS-eng": "4500000", "title": "Video"}},
                {"index": 2, "tags": {"NUMBER_OF_FRAMES-eng": "1000"}},
            ],
        }
        with patch(
            "squish.subprocess.run",
            return_value=subprocess.CompletedProcess(
                [], 0, stdout=json.dumps(payload), stderr=""
            ),
        ):
            self.assertEqual(
                stale_metadata_strip_args(Path("movie.mkv")),
                [
                    "-metadata",
                    "_STATISTICS_TAGS-eng=",
                    "-metadata:s:0",
                    "BPS-eng=",
                    "-metadata:s:2",
                    "NUMBER_OF_FRAMES-eng=",
                ],
            )


class SkipReasonTests(unittest.TestCase):
    def test_skips_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "movie.mkv"
            dst = root / "movie.av1.mkv"
            src.touch()
            dst.touch()

            self.assertEqual(skip_reason(src, dst, force=False), "exists")

    @patch("squish.probe_video_codec", return_value="hevc")
    def test_force_ignores_existing_output(self, _mock_probe: object) -> None:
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

    @patch("squish.probe_video_codec", return_value=None)
    def test_skips_audio_only_mp4(self, _mock_probe: object) -> None:
        src = Path("podcast.mp4")
        dst = Path("podcast.av1.mkv")
        self.assertEqual(skip_reason(src, dst, force=False), "no video")

    @patch("squish.probe_video_codec", return_value=None)
    def test_force_still_skips_audio_only_mp4(self, _mock_probe: object) -> None:
        src = Path("podcast.mp4")
        dst = Path("podcast.av1.mkv")
        self.assertEqual(skip_reason(src, dst, force=True), "no video")

    @patch("squish.probe_video_codec", return_value="av1")
    def test_skips_av1_mp4_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mp4")
        dst = Path("movie.av1.mkv")
        self.assertEqual(skip_reason(src, dst, force=False), "already av1")

    @patch("squish.probe_video_codec", return_value="av1")
    def test_force_reencodes_av1_mp4_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mp4")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=True))

    @patch("squish.probe_video_codec", return_value="h264")
    def test_encodes_h264_mp4_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mp4")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=False))

    @patch("squish.probe_video_codec", return_value=None)
    def test_does_not_skip_audio_only_non_mp4(self, _mock_probe: object) -> None:
        src = Path("clip.avi")
        dst = Path("clip.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=False))

    @patch("squish.probe_video_codec", return_value="h264")
    def test_codec_filter_selects_matching_source(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(
            skip_reason(src, dst, force=False, codecs=frozenset({"h264"}))
        )

    @patch("squish.probe_video_codec", return_value="hevc")
    def test_codec_filter_skips_other_sources(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertEqual(
            skip_reason(src, dst, force=False, codecs=frozenset({"h264"})), "codec"
        )

    @patch("squish.probe_video_codec", return_value="hevc")
    def test_force_does_not_bypass_codec_filter(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertEqual(
            skip_reason(src, dst, force=True, codecs=frozenset({"h264"})), "codec"
        )

    @patch("squish.probe_video_codec", return_value="av1")
    def test_force_encodes_selected_av1_source(self, _mock_probe: object) -> None:
        src = Path("movie.mkv")
        dst = Path("movie.av1.mkv")
        self.assertIsNone(skip_reason(src, dst, force=True, codecs=frozenset({"av1"})))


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
    def test_finds_allowlisted_containers_and_skips_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "movie.mkv").touch()
            (root / "film.mp4").touch()
            (root / "clip.avi").touch()
            (root / "old.wmv").touch()
            (root / "video.MP4").touch()
            (root / "done.av1.mkv").touch()
            (root / "notes.txt").touch()
            (root / "poster.jpg").touch()
            (root / "folder.mkv").mkdir()
            (root / "nested").mkdir(parents=True)
            (root / "nested" / "show.mkv").touch()

            sources = find_sources(root)

            self.assertEqual(
                sources,
                [
                    root / "clip.avi",
                    root / "film.mp4",
                    root / "movie.mkv",
                    root / "nested" / "show.mkv",
                    root / "old.wmv",
                    root / "video.MP4",
                ],
            )


if __name__ == "__main__":
    unittest.main()
