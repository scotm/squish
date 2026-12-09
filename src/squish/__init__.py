"""Batch-recompress video files to AV1 with ffmpeg."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

type FfmpegEncoder = Literal["libsvtav1", "libopus"]
type SkipReason = Literal["exists", "already av1", "no video", "codec"]
type OpusChannelLayout = Literal["5.1", "7.1"]
type StaleStatisticsKey = Literal[
    "BPS", "DURATION", "NUMBER_OF_FRAMES", "NUMBER_OF_BYTES"
]

SKIP_SUFFIX = ".av1.mkv"
REQUIRED_FFMPEG_ENCODERS: Final[tuple[FfmpegEncoder, ...]] = (
    "libsvtav1",
    "libopus",
)
STALE_STATISTICS_KEYS: Final[frozenset[StaleStatisticsKey]] = frozenset(
    {"BPS", "DURATION", "NUMBER_OF_FRAMES", "NUMBER_OF_BYTES"}
)
DEFAULT_PRESET: Final[int] = 2
DEFAULT_CRF: Final[int] = 30
VIDEO_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".3gp",
        ".asf",
        ".avi",
        ".f4v",
        ".flv",
        ".m2ts",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".mts",
        ".mxf",
        ".ogv",
        ".ts",
        ".vob",
        ".webm",
        ".wmv",
    }
)
CODEC_ALIASES: Final[dict[str, str]] = {
    "avc": "h264",
    "h.264": "h264",
    "x264": "h264",
    "h.265": "hevc",
    "h265": "hevc",
    "x265": "hevc",
    "mpeg-4": "mpeg4",
    "xvid": "mpeg4",
    "divx": "mpeg4",
    "mpeg-2": "mpeg2video",
    "mpeg2": "mpeg2video",
    "vc-1": "vc1",
}


def normalize_codec(value: str) -> str:
    """Normalize a user-supplied codec name to ffprobe's name for it."""
    name = value.strip().lower()
    return CODEC_ALIASES.get(name, name)


def parse_codecs(values: list[str]) -> frozenset[str]:
    """Parse repeatable and comma-separated ``--codec`` values.

    Returns an empty set when no filter was requested, which means "every
    non-AV1 source".
    """
    return frozenset(
        normalize_codec(part)
        for value in values
        for part in value.split(",")
        if part.strip()
    )


@dataclass(frozen=True, slots=True)
class SquishArgs:
    directory: Path
    preset: int
    crf: int
    force: bool
    dry_run: bool
    ffmpeg: str
    ffprobe: str
    codecs: frozenset[str]


@dataclass(frozen=True, slots=True)
class ToolPaths:
    """Resolved ffmpeg and ffprobe executables."""

    ffmpeg: str
    ffprobe: str


def ffmpeg_encoders(ffmpeg: str) -> set[str]:
    """Return encoder names reported by ``ffmpeg -encoders``.

    Args:
        ffmpeg: Path to the ffmpeg executable.

    Returns:
        Set of encoder names (e.g. ``libsvtav1``, ``libopus``).

    Raises:
        subprocess.CalledProcessError: If ffmpeg exits with a non-zero status.
    """
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        check=True,
    )
    encoders: set[str] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0][0] in "VAS":
            encoders.add(parts[1])
    return encoders


def missing_ffmpeg_encoders(
    ffmpeg: str, required: tuple[FfmpegEncoder, ...] = REQUIRED_FFMPEG_ENCODERS
) -> list[FfmpegEncoder]:
    """Return required encoders that are absent from the given ffmpeg build.

    Args:
        ffmpeg: Path to the ffmpeg executable.
        required: Encoder names that must be present.

    Returns:
        Names of required encoders not found in ``ffmpeg -encoders`` output.
    """
    return [name for name in required if name not in ffmpeg_encoders(ffmpeg)]


def resolve_executable(value: str) -> str | None:
    """Resolve *value* to an executable path, or ``None`` when it is missing.

    A bare name such as ``ffmpeg`` is looked up on ``PATH``. A value containing
    a path separator (absolute or relative) is checked directly and must be an
    executable file.
    """
    path = Path(value).expanduser()
    if path.is_absolute() or os.sep in value:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
        return None
    return shutil.which(value)


def ensure_ffmpeg_ready(ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> ToolPaths:
    """Verify ffmpeg/ffprobe exist and expose the encoders squish needs.

    Args:
        ffmpeg: ffmpeg executable name or path.
        ffprobe: ffprobe executable name or path.

    Returns:
        Resolved paths for both binaries.

    Exits with a message on stderr if binaries or encoders are missing.
    """
    ffmpeg_path = resolve_executable(ffmpeg)
    ffprobe_path = resolve_executable(ffprobe)
    if not ffmpeg_path or not ffprobe_path:
        sys.exit(
            "ffmpeg and ffprobe must be installed (or passed with --ffmpeg/--ffprobe)"
        )

    try:
        missing = missing_ffmpeg_encoders(ffmpeg_path)
    except subprocess.CalledProcessError:
        sys.exit("failed to query ffmpeg encoders")

    if missing:
        names = ", ".join(missing)
        sys.exit(
            f"ffmpeg is missing required encoders: {names}\n"
            f"Checked: {ffmpeg_path}\n"
            "Use --ffmpeg to point at a build with libsvtav1 and libopus enabled."
        )

    return ToolPaths(ffmpeg=ffmpeg_path, ffprobe=ffprobe_path)


def probe_audio_channels(path: Path, *, ffprobe: str = "ffprobe") -> list[int]:
    """Return the channel count for each audio stream in *path*.

    Args:
        path: Media file to probe.
        ffprobe: ffprobe executable name or path.

    Returns:
        Channel counts in stream order; defaults to ``2`` when ffprobe omits
        the field.

    Raises:
        subprocess.CalledProcessError: If ffprobe fails.
    """
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=channels",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(result.stdout).get("streams", [])
    return [s.get("channels", 2) for s in streams]


def probe_video_codec(path: Path, *, ffprobe: str = "ffprobe") -> str | None:
    """Return the codec name of the first video stream in *path*.

    Args:
        path: Media file to probe.
        ffprobe: ffprobe executable name or path.

    Returns:
        Codec name (e.g. ``av1``, ``hevc``), or ``None`` if no video stream
        exists.

    Raises:
        subprocess.CalledProcessError: If ffprobe fails.
    """
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(result.stdout).get("streams", [])
    if not streams:
        return None
    return streams[0].get("codec_name")


def probe_duration(path: Path, *, ffprobe: str = "ffprobe") -> float | None:
    """Return the container duration of *path* in seconds.

    Args:
        path: Media file to probe.
        ffprobe: ffprobe executable name or path.

    Returns:
        Duration in seconds, or ``None`` when ffprobe does not report one.

    Raises:
        subprocess.CalledProcessError: If ffprobe fails.
    """
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    duration = json.loads(result.stdout).get("format", {}).get("duration")
    if duration is None:
        return None
    return float(duration)


def validate_output(
    src: Path,
    dst: Path,
    *,
    duration_tolerance: float = 2.0,
    ffprobe: str = "ffprobe",
) -> bool:
    """Check that an encoded output looks usable.

    Args:
        src: Original source file (used for duration comparison).
        dst: Encoded output file to validate.
        duration_tolerance: Maximum allowed absolute duration difference in
            seconds between *src* and *dst*.
        ffprobe: ffprobe executable name or path.

    Returns:
        ``True`` when *dst* is a non-empty AV1 file whose duration matches
        *src* within *duration_tolerance*; ``False`` otherwise.
    """
    if not dst.is_file() or dst.stat().st_size == 0:
        return False
    try:
        if probe_video_codec(dst, ffprobe=ffprobe) != "av1":
            return False
        src_duration = probe_duration(src, ffprobe=ffprobe)
        dst_duration = probe_duration(dst, ffprobe=ffprobe)
        if src_duration is not None and dst_duration is not None:
            if abs(src_duration - dst_duration) > duration_tolerance:
                return False
    except (subprocess.CalledProcessError, ValueError, json.JSONDecodeError):
        return False
    return True


def skip_reason(
    src: Path,
    dst: Path,
    *,
    force: bool,
    ffprobe: str = "ffprobe",
    codecs: frozenset[str] = frozenset(),
) -> SkipReason | None:
    """Return why *src* should be skipped, or ``None`` to encode it.

    Args:
        src: Source video file.
        dst: Expected output path (``*.av1.mkv``).
        force: When ``True``, skip checks for existing output and AV1 source.
            Audio-only ``.mp4`` files are still skipped. The codec filter is
            always applied.
        ffprobe: ffprobe executable name or path.
        codecs: Source codecs to process. An empty set means every non-AV1
            source.

    Returns:
        ``"exists"`` if *dst* already exists, ``"already av1"`` if *src* is
        already AV1, ``"no video"`` if *src* is an audio-only ``.mp4``,
        ``"codec"`` if *src* is not in the requested codec set, or ``None``
        if encoding should proceed. Probe failures when checking the source
        codec return ``None`` so the encode can surface the error.
    """
    if not force and dst.exists():
        return "exists"
    try:
        codec = probe_video_codec(src, ffprobe=ffprobe)
    except subprocess.CalledProcessError:
        return None
    if codec is None and src.suffix.lower() == ".mp4":
        return "no video"
    if codecs and codec not in codecs:
        return "codec"
    if not force and codec == "av1":
        return "already av1"
    return None


def audio_bitrate_kbps(channels: int) -> int:
    """Return the Opus target bitrate in kbps for *channels*."""
    if channels <= 2:
        return 80
    return max(96, round(channels * 28))


def opus_channel_layout(channels: int) -> OpusChannelLayout | None:
    """Return a standard Opus channel layout name, or ``None`` for stereo."""
    if channels <= 2:
        return None
    if channels <= 6:
        return "5.1"
    return "7.1"


def append_audio_encoding_options(cmd: list[str], channels_list: list[int]) -> None:
    """Append per-stream Opus bitrate and layout filters to an ffmpeg command.

    Mutates *cmd* in place. Single-track sources use global ``-b:a`` and
    ``-af`` options; multi-track sources use indexed ``-b:a:N`` and
    ``-filter:a:N`` options.

    Args:
        cmd: ffmpeg argument list under construction.
        channels_list: Channel count for each audio stream in the source.
    """
    if len(channels_list) == 1:
        channels = channels_list[0]
        cmd += ["-b:a", f"{audio_bitrate_kbps(channels)}k"]
        layout = opus_channel_layout(channels)
        if layout:
            cmd += ["-af", f"aformat=channel_layouts={layout}"]
        return

    for index, channels in enumerate(channels_list):
        cmd += [f"-b:a:{index}", f"{audio_bitrate_kbps(channels)}k"]
        layout = opus_channel_layout(channels)
        if layout:
            cmd += [f"-filter:a:{index}", f"aformat=channel_layouts={layout}"]


def is_stale_statistics_key(key: str) -> bool:
    """Return whether *key* is an mkvmerge statistics tag to strip on re-encode."""
    if key in STALE_STATISTICS_KEYS:
        return True
    for base in STALE_STATISTICS_KEYS:
        if key.startswith(f"{base}-"):
            return True
    return key.startswith("_STATISTICS_")


def stale_metadata_strip_args(src: Path, *, ffprobe: str = "ffprobe") -> list[str]:
    """Build ffmpeg ``-metadata`` arguments that clear stale statistics tags.

    mkvmerge statistics tags describe the original streams and become incorrect
    after re-encoding. Useful tags such as title and language are left intact.

    Args:
        src: Source file to inspect with ffprobe.
        ffprobe: ffprobe executable name or path.

    Returns:
        Flat list of ``-metadata`` / ``-metadata:s:N`` argument pairs.

    Raises:
        subprocess.CalledProcessError: If ffprobe fails.
    """
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=tags:stream=index,tags",
            "-of",
            "json",
            str(src),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(result.stdout)
    args: list[str] = []

    format_tags = payload.get("format", {}).get("tags") or {}
    for key in sorted(k for k in format_tags if is_stale_statistics_key(k)):
        args += ["-metadata", f"{key}="]

    for stream in payload.get("streams", []):
        tags = stream.get("tags") or {}
        stale = sorted(k for k in tags if is_stale_statistics_key(k))
        if not stale:
            continue
        index = stream["index"]
        for key in stale:
            args += [f"-metadata:s:{index}", f"{key}="]

    return args


def build_command(
    src: Path,
    dst: Path,
    *,
    preset: int,
    crf: int,
    overwrite: bool = False,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> list[str]:
    """Assemble the ffmpeg command to re-encode *src* to AV1/Opus at *dst*.

    Maps all streams except data streams, copies subtitles and attachments,
    preserves chapters and metadata, and strips stale statistics tags from the
    source. Matroska cannot carry arbitrary data streams (for example MP4
    ``bin_data``/``text``), so they are dropped rather than copied.

    Args:
        src: Input video file.
        dst: Output path for the re-encoded file.
        preset: SVT-AV1 preset (lower is slower).
        crf: SVT-AV1 constant rate factor.
        overwrite: When ``True``, pass ``-y`` instead of ``-n``.
        ffmpeg: ffmpeg executable name or path.
        ffprobe: ffprobe executable name or path.

    Returns:
        Complete ffmpeg argument list.

    Raises:
        subprocess.CalledProcessError: If probing audio channels or metadata
            fails.
    """
    cmd = [
        ffmpeg,
        "-y" if overwrite else "-n",
        "-i",
        str(src),
        "-map",
        "0",
        "-map",
        "-0:d",
        "-map_chapters",
        "0",
        "-map_metadata",
        "0",
        "-c:v",
        "libsvtav1",
        "-preset",
        str(preset),
        "-crf",
        str(crf),
        "-c:a",
        "libopus",
    ]
    channels_list = probe_audio_channels(src, ffprobe=ffprobe)
    append_audio_encoding_options(cmd, channels_list)
    cmd += stale_metadata_strip_args(src, ffprobe=ffprobe)
    cmd += ["-c:s", "copy", "-c:t", "copy", str(dst)]
    return cmd


def find_sources(root: Path) -> list[Path]:
    """Recursively find video files to encode under *root*.

    Collects common ffmpeg video containers and skips files whose names
    already end with ``.av1.mkv`` (existing outputs).

    Args:
        root: Directory to search.

    Returns:
        Sorted list of source video paths.
    """
    sources = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() in VIDEO_EXTENSIONS and not path.name.lower().endswith(
            SKIP_SUFFIX
        ):
            sources.append(path)
    return sorted(sources)


def squish_file(
    src: Path, dst: Path, cmd: list[str], *, ffprobe: str = "ffprobe"
) -> bool:
    """Run ffmpeg for *src* and validate the resulting *dst*.

    Args:
        src: Source file (for logging and validation).
        dst: Expected output path.
        cmd: ffmpeg command from :func:`build_command`.
        ffprobe: ffprobe executable name or path.

    Returns:
        ``True`` on successful encode and validation; ``False`` otherwise.
        Partial or invalid outputs are removed.
    """
    print(f"encoding: {src}")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"FAILED ({result.returncode}): {src}", file=sys.stderr)
        dst.unlink(missing_ok=True)
        return False
    if not validate_output(src, dst, ffprobe=ffprobe):
        print(f"FAILED (validation): {src}", file=sys.stderr)
        dst.unlink(missing_ok=True)
        return False
    return True


def parse_args(argv: list[str] | None = None) -> SquishArgs:
    """Parse command-line arguments for the squish CLI."""
    parser = argparse.ArgumentParser(
        prog="squish", description="Recompress videos to AV1."
    )
    parser.add_argument("directory", nargs="?", default=".", type=Path)
    parser.add_argument(
        "--preset",
        type=int,
        default=DEFAULT_PRESET,
        help=f"SVT-AV1 preset (default {DEFAULT_PRESET})",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=DEFAULT_CRF,
        help=f"SVT-AV1 CRF (default {DEFAULT_CRF})",
    )
    parser.add_argument(
        "--codec",
        action="append",
        default=[],
        metavar="CODEC",
        help=(
            "Only process sources with this video codec (repeatable or "
            "comma-separated), e.g. --codec h264 --codec mpeg4. "
            "Default: every non-AV1 source"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-encode even when the output file already exists",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the ffmpeg commands instead of running them",
    )
    parser.add_argument(
        "--ffmpeg",
        default="ffmpeg",
        metavar="PATH",
        help="ffmpeg executable to use (default: ffmpeg on PATH)",
    )
    parser.add_argument(
        "--ffprobe",
        default="ffprobe",
        metavar="PATH",
        help="ffprobe executable to use (default: ffprobe on PATH)",
    )
    namespace = parser.parse_args(argv)
    return SquishArgs(
        directory=namespace.directory,
        preset=namespace.preset,
        crf=namespace.crf,
        force=namespace.force,
        dry_run=namespace.dry_run,
        ffmpeg=namespace.ffmpeg,
        ffprobe=namespace.ffprobe,
        codecs=parse_codecs(namespace.codec),
    )


def main(argv: list[str] | None = None) -> None:
    """Entry point: encode all eligible video files under the target directory.

    Args:
        argv: Argument vector; defaults to ``sys.argv[1:]`` when ``None``.

    Raises:
        SystemExit: With status ``1`` if any file failed to probe, encode, or
            validate.
    """
    args = parse_args(argv)
    tools = ensure_ffmpeg_ready(args.ffmpeg, args.ffprobe)
    root = args.directory.resolve()
    sources = find_sources(root)

    failures = []
    for src in sources:
        dst = src.with_name(src.stem + ".av1.mkv")
        reason = skip_reason(
            src,
            dst,
            force=args.force,
            ffprobe=tools.ffprobe,
            codecs=args.codecs,
        )
        if reason:
            match reason:
                case "exists":
                    print(f"skipping ({reason}): {dst}")
                case "codec":
                    print(f"skipping (codec not selected): {src}")
                case "already av1" | "no video":
                    print(f"skipping ({reason}): {src}")
            continue
        try:
            cmd = build_command(
                src,
                dst,
                preset=args.preset,
                crf=args.crf,
                overwrite=args.force,
                ffmpeg=tools.ffmpeg,
                ffprobe=tools.ffprobe,
            )
        except subprocess.CalledProcessError:
            print(f"FAILED (probe): {src}", file=sys.stderr)
            failures.append(src)
            continue
        if args.dry_run:
            print(shlex.join(cmd))
            continue
        if not squish_file(src, dst, cmd, ffprobe=tools.ffprobe):
            failures.append(src)

    if failures:
        print(f"\n{len(failures)} file(s) failed:", file=sys.stderr)
        for path in failures:
            print(f"  {path}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
