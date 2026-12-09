# Repository Guide

## Commands

- Run the local verification sequence with `uv run ruff format --check .`, `uv run ruff check .`, `uv run ty check`, then `uv run python -m unittest discover -s tests`.
- Apply automatic style fixes with `uv run ruff check --fix .` followed by `uv run ruff format .`.
- Run all tests with `uv run python -m unittest discover -s tests`.
- Run one test with `uv run python -m unittest tests.test_squish.BuildCommandTests.test_multi_track_bitrates_follow_stream_order`.
- Do not use bare `uv run python -m unittest` or default discovery: both currently report zero tests.
- Build both distribution formats with `uv build`.
- Exercise the CLI without encoding via `uv run squish --dry-run <directory>`. This still requires `ffmpeg` and `ffprobe` (or `--ffmpeg`/`--ffprobe` paths), checks for `libsvtav1`/`libopus`, and probes each source file.

## Structure

- `src/squish/__init__.py` contains the entire application and the `squish:main` console entrypoint declared in `pyproject.toml`.
- `src/squish/py.typed` must ship in distributions so mypy recognizes the package's inline annotations.
- `tests/test_squish.py` uses stdlib `unittest`; there are no Python runtime or test dependencies.
- Ruff and ty are locked development dependencies; their Python 3.12 settings and checked paths are defined in `pyproject.toml`.
- Python 3.12 is the minimum supported version. The source intentionally uses Python 3.12 `type` alias statements.

## Encoding Invariants

- Preserve `-map 0`, chapter/metadata mapping, and stream-copy options for subtitles and attachments when changing ffmpeg command construction. Matroska cannot carry arbitrary data streams (e.g. MP4 `bin_data`/`text`), so `-map -0:d` removes them; do not add `-c:d copy`.
- Audio options must remain indexed in source stream order. Stereo uses 80 kbps; surround uses `max(96, channels * 28)` kbps and is normalized to standard 5.1/7.1 layouts for Opus.
- Keep useful source metadata, but strip stale mkvmerge statistics fields describing the pre-encode streams.
- Normal runs skip existing outputs and AV1 sources. `--force` deliberately bypasses both checks and changes ffmpeg from `-n` to `-y`.
- Successful ffmpeg exit is insufficient: outputs must remain non-empty AV1 files within two seconds of source duration. Failed, partial, or invalid outputs are deleted.
