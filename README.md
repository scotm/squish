# squish

Batch-recompress video files to AV1, preserving chapters, metadata, subtitles, attachments, and data streams.

Replaces a basic ffmpeg one-liner with smarter defaults and safer batch behaviour.

## Requirements

- Python 3.12+
- `ffmpeg` and `ffprobe` on `PATH`, with `libsvtav1` and `libopus` enabled,
  or their paths passed with `--ffmpeg` / `--ffprobe`

`squish` checks the configured ffmpeg for both encoders at startup and exits
early if either is missing. This matters on systems whose distro ffmpeg lacks
SVT-AV1; point squish at a build that has it, such as Jellyfin's bundled
`/opt/jellyfin-ffmpeg/ffmpeg`.

## Install

```bash
uv tool install .
# or: pip install .
```

## Usage

```bash
squish /path/to/videos
squish --dry-run .
squish --preset 6 /media/movies
squish --force /path/to/videos

# Use a specific ffmpeg/ffprobe build (e.g. Jellyfin's, which has libsvtav1)
squish --ffmpeg /opt/jellyfin-ffmpeg/ffmpeg \
       --ffprobe /opt/jellyfin-ffmpeg/ffprobe \
       /srv/media/Movies

# Only replace legacy H.264 and MPEG-4 sources
squish --codec h264,mpeg4 /srv/media/Movies
```

## Codec filter

By default every non-AV1 source is encoded. `--codec` restricts the run to
matching source codecs; it is repeatable and also accepts a comma-separated
list:

```bash
squish --codec h264 --codec mpeg4 /srv/media/Movies
squish --codec h264,mpeg4 /srv/media/Movies
```

Values are ffprobe codec names (`h264`, `mpeg4`, `mpeg2video`, `hevc`, `vc1`,
`wmv3`, …). A few common aliases are normalized: `avc`/`x264` → `h264`,
`h265`/`x265` → `hevc`, `xvid`/`divx` → `mpeg4`, `mpeg2` → `mpeg2video`,
`vc-1` → `vc1`.

The filter is independent of `--force`: `--force` re-encodes selected files
even when an output exists or the source is already AV1, but it does not widen
the codec selection.

`squish` walks the given directory recursively and encodes common ffmpeg video containers (`mkv`, `mp4`, `m4v`, `mov`, `avi`, `wmv`, `webm`, `ts`, and others), skipping existing `*.av1.mkv` outputs. Sources are written next to the original with the same stem: `movie.mkv` → `movie.av1.mkv`, `movie.mp4` → `movie.av1.mkv`.

Existing outputs and sources already encoded as AV1 are skipped unless `--force` is passed. Audio-only `.mp4` files (for example podcasts) are skipped even with `--force`. Encodes run one file at a time — SVT-AV1 already saturates available CPU cores.

`--dry-run` prints each ffmpeg command with POSIX shell quoting, so paths containing spaces or shell metacharacters can be copied and pasted directly.

## Defaults

| Setting | Default | Notes |
| --------- | --------- | ------- |
| Video codec | `libsvtav1` | |
| Preset | `2` | Lower is slower and usually more efficient at the same CRF |
| CRF | `30` | |
| Audio codec | `libopus` | |
| Stereo bitrate | `80k` | |
| Surround bitrate | `max(96, channels × 28)k` | e.g. 5.1 → `168k` |

Surround audio is normalized to standard `5.1`/`7.1` layouts before Opus encoding, so layouts like `5.1(side)` from E-AC3 sources work correctly.

mkvmerge statistics tags copied from the source (`BPS`, `DURATION`, `NUMBER_OF_FRAMES`, `NUMBER_OF_BYTES`, and related `_STATISTICS_*` fields) are stripped from the output, since they describe the original streams rather than the re-encoded file. Useful tags such as language and title are preserved.

Subtitles, attachments, chapters, and metadata are copied without re-encoding.
Matroska cannot carry arbitrary data streams (for example an MP4 `bin_data` or
`text` track), so those are dropped instead of copied; the output muxer would
otherwise reject the file.

After each encode, the output is checked for a non-empty AV1 video stream and a duration within 2 seconds of the source. Invalid outputs are deleted.

## Exit status

Exits `1` if any file failed to probe, encode, or validate; successful files are left on disk.

## Development

Install the project and its locked development tools:

```bash
uv sync --locked
```

Ruff handles formatting, import ordering, and linting. ty type-checks both `src` and `tests` against Python 3.12. Their configuration lives in `pyproject.toml`.

Run the complete local verification sequence:

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run python -m unittest discover -s tests
uv build
```

Apply automatic formatting and safe lint fixes with:

```bash
uv run ruff check --fix .
uv run ruff format .
```

Run a focused test by its dotted `unittest` name, for example:

```bash
uv run python -m unittest tests.test_squish.BuildCommandTests.test_multi_track_bitrates_follow_stream_order
```

Bare `python -m unittest` and default discovery currently find no tests; full discovery must use `-s tests`.
