import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

SKIP_SUFFIX = ".av1.mkv"
REQUIRED_FFMPEG_ENCODERS = ("libsvtav1", "libopus")
STALE_STATISTICS_KEYS = frozenset(
    {"BPS", "DURATION", "NUMBER_OF_FRAMES", "NUMBER_OF_BYTES"}
)


def ffmpeg_encoders(ffmpeg: str) -> set[str]:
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
    ffmpeg: str, required: tuple[str, ...] = REQUIRED_FFMPEG_ENCODERS
) -> list[str]:
    return [name for name in required if name not in ffmpeg_encoders(ffmpeg)]


def ensure_ffmpeg_ready() -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        sys.exit("ffmpeg and ffprobe must be installed")

    try:
        missing = missing_ffmpeg_encoders(ffmpeg)
    except subprocess.CalledProcessError:
        sys.exit("failed to query ffmpeg encoders")

    if missing:
        names = ", ".join(missing)
        sys.exit(
            f"ffmpeg is missing required encoders: {names}\n"
            "Install an ffmpeg build with libsvtav1 and libopus enabled."
        )


def probe_audio_channels(path: Path) -> list[int]:
    result = subprocess.run(
        [
            "ffprobe",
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


def probe_video_codec(path: Path) -> str | None:
    result = subprocess.run(
        [
            "ffprobe",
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


def probe_duration(path: Path) -> float | None:
    result = subprocess.run(
        [
            "ffprobe",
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


def validate_output(src: Path, dst: Path, *, duration_tolerance: float = 2.0) -> bool:
    if not dst.is_file() or dst.stat().st_size == 0:
        return False
    try:
        if probe_video_codec(dst) != "av1":
            return False
        src_duration = probe_duration(src)
        dst_duration = probe_duration(dst)
        if src_duration is not None and dst_duration is not None:
            if abs(src_duration - dst_duration) > duration_tolerance:
                return False
    except (subprocess.CalledProcessError, ValueError, json.JSONDecodeError):
        return False
    return True


def skip_reason(src: Path, dst: Path, *, force: bool) -> str | None:
    if not force:
        if dst.exists():
            return "exists"
        try:
            if probe_video_codec(src) == "av1":
                return "already av1"
        except subprocess.CalledProcessError:
            return None
    return None


def audio_bitrate_kbps(channels: int) -> int:
    if channels <= 2:
        return 80
    return max(96, round(channels * 28))


def opus_channel_layout(channels: int) -> str | None:
    if channels <= 2:
        return None
    if channels <= 6:
        return "5.1"
    return "7.1"


def append_audio_encoding_options(cmd: list[str], channels_list: list[int]) -> None:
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
    if key in STALE_STATISTICS_KEYS:
        return True
    for base in STALE_STATISTICS_KEYS:
        if key.startswith(f"{base}-"):
            return True
    return key.startswith("_STATISTICS_")


def stale_metadata_strip_args(src: Path) -> list[str]:
    result = subprocess.run(
        [
            "ffprobe",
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
    src: Path, dst: Path, *, preset: int, crf: int, overwrite: bool = False
) -> list[str]:
    cmd = [
        "ffmpeg",
        "-y" if overwrite else "-n",
        "-i",
        str(src),
        "-map",
        "0",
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
    channels_list = probe_audio_channels(src)
    append_audio_encoding_options(cmd, channels_list)
    cmd += stale_metadata_strip_args(src)
    cmd += ["-c:s", "copy", "-c:t", "copy", "-c:d", "copy", str(dst)]
    return cmd


def find_sources(root: Path) -> list[Path]:
    sources = []
    for path in root.rglob("*"):
        if path.suffix.lower() == ".mkv" and not path.name.lower().endswith(SKIP_SUFFIX):
            sources.append(path)
    return sorted(sources)


def squish_file(src: Path, dst: Path, cmd: list[str]) -> bool:
    print(f"encoding: {src}")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"FAILED ({result.returncode}): {src}", file=sys.stderr)
        dst.unlink(missing_ok=True)
        return False
    if not validate_output(src, dst):
        print(f"FAILED (validation): {src}", file=sys.stderr)
        dst.unlink(missing_ok=True)
        return False
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="squish", description="Recompress videos to AV1.")
    parser.add_argument("directory", nargs="?", default=".", type=Path)
    parser.add_argument("--preset", type=int, default=6, help="SVT-AV1 preset (default 6)")
    parser.add_argument("--crf", type=int, default=30, help="SVT-AV1 CRF (default 30)")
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
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    ensure_ffmpeg_ready()
    root = args.directory.resolve()
    sources = find_sources(root)

    failures = []
    for src in sources:
        dst = src.with_name(src.stem + ".av1.mkv")
        reason = skip_reason(src, dst, force=args.force)
        if reason:
            print(f"skipping ({reason}): {src if reason == 'already av1' else dst}")
            continue
        try:
            cmd = build_command(
                src, dst, preset=args.preset, crf=args.crf, overwrite=args.force
            )
        except subprocess.CalledProcessError:
            print(f"FAILED (probe): {src}", file=sys.stderr)
            failures.append(src)
            continue
        if args.dry_run:
            print(" ".join(cmd))
            continue
        if not squish_file(src, dst, cmd):
            failures.append(src)

    if failures:
        print(f"\n{len(failures)} file(s) failed:", file=sys.stderr)
        for path in failures:
            print(f"  {path}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
