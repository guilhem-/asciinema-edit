# asciinema_edit - Specification

## Overview

A production-ready CLI tool and Python library for post-processing asciinema v2
and v3 cast files. Operates on the newline-delimited JSON format (`.cast`).

## Cast Format (v2)

```
{"version": 2, "width": 80, "height": 24, ...}   <- header (JSON object)
[0.0, "o", "$ echo hello\r\n"]                    <- event [abs_time, type, data]
[0.5, "o", "hello\r\n"]
[1.0, "o", "$ "]
```

- **Header**: JSON object with `version`, `width`, `height`, optional `timestamp`, `title`, `env`, `theme`.
- **Events**: `[float_seconds, event_type, data_string]`
  - `"o"` = stdout output, `"i"` = stdin input, `"m"` = marker, `"r"` = resize

## Cast Format (v3)

```
{"version": 3, "term": {"cols": 80, "rows": 24, "type": "xterm-256color"}}
# comments allowed
[0.5, "o", "$ echo hello\r\n"]                    <- event [delta_time, type, data]
[0.3, "o", "hello\r\n"]
[0.2, "o", "$ "]
```

- **Header**: `version: 3`, terminal info under `term` object (`cols`, `rows`,
  `type`, `version`, `theme`). Optional: `timestamp`, `title`, `env`,
  `idle_time_limit`, `command`, `tags`.
- **Events**: `[delta_seconds, event_type, data_string]` — delta timing (interval
  since previous event, not absolute).
  - Additional types: `"x"` = exit status, `"m"` = marker
- **Comments**: Lines starting with `#` are ignored (except first line).

The tool auto-detects the version on load and preserves the original format on
save (v2 uses absolute timestamps, v3 uses delta intervals).

## Features

### 1. Embed Snippet Generation (`embed`)

Generate a self-contained HTML snippet that includes both the asciinema-player
JS/CSS from CDN and the cast data inline (base64-encoded or JSON-embedded).

**Parameters:**
- `cast_file` (required): Path to .cast file
- `--cdn-version`: Player version (default: `3.15.1`)
- `--cols`, `--rows`: Override terminal dimensions
- `--autoplay`: Auto-start playback (default: false)
- `--loop`: Loop playback (default: false)
- `--theme`: Player theme
- `--poster`: Poster frame specification
- `--offline`: Inline player JS/CSS for offline use (no network needed)

**Output:** Single HTML `<div>` + `<script>` + `<link>` block ready to paste.

### 2. Redact (`redact`)

Find and replace sensitive text across all output events using pattern matching.

**Parameters:**
- `cast_file` (required): Input .cast file
- `--pattern` (required, repeatable): Regex pattern to match
- `--replacement` (default: `"X"`): Character or string used to fill the
  redacted span. Repeated/truncated to match the length of the original text.
- `--output` / `-o`: Output file (default: stdout)

**Behavior:**
- Each output event's data string is scanned for matches.
- Every match is replaced by `replacement` stretched or repeated to the exact
  length of the matched text.
- Supports regex groups — only group(0) is replaced.
- ANSI escape sequences inside matched regions are preserved (replacement only
  covers visible characters).

### 3a. Insert Text Overlay — Relative (`insert-relative`)

Overlay text drawn once at a specific screen position and time range. The
overlay may scroll off screen with terminal output — best for short annotations
or recordings without heavy scrolling.

**Parameters:**
- `cast_file` (required): Input .cast file
- `--text` (required): Text to insert
- `--line` (required): 1-based line number
- `--col` (required): 1-based column number
- `--color`: ANSI color name or code (e.g. `red`, `32`, `#ff0000`)
- `--start` (required): Start time in seconds
- `--end` (required): End time in seconds
- `--output` / `-o`: Output file (default: stdout)

**Behavior:**
- A new output event is injected at `start` time that moves the cursor to
  `(line, col)`, writes the styled text, and restores the cursor.
- The overlay is re-drawn after screen clears (`\033[2J`, `\033[3J`).
- No cleanup event at `end` — subsequent output naturally repaints the screen.
- Uses ANSI escape: `\033[s` (save cursor), `\033[<line>;<col>H` (move),
  `\033[<color>m` (style), text, `\033[0m` (reset style), `\033[u` (restore).

### 3b. Insert Text Overlay — Absolute (`insert-absolute`)

Overlay text pinned to a fixed screen position using DECSTBM scroll margins.
The terminal only scrolls within the remaining region, so the overlay stays in
place regardless of output volume.

**Parameters:**
- Same as `insert-relative`.

**Behavior:**
- Uses DECSTBM (`\033[<top>;<bot>r`) to set scroll margins that exclude the
  overlay line, keeping it fixed during scrolling.
- At `end` time, scroll margins are reset to full screen and the overlay line
  is erased.

### 4. Cut (`cut`)

Remove a time range from the recording, closing the gap.

**Parameters:**
- `cast_file` (required): Input .cast file
- `--start` (required): Start time in seconds
- `--end` (required): End time in seconds
- `--output` / `-o`: Output file (default: stdout)

**Behavior:**
- Events with `start <= t < end` are removed.
- Events with `t >= end` have their timestamp shifted back by `(end - start)`.

### 5. Join (`join`)

Concatenate multiple cast files into one.

**Parameters:**
- `cast_files` (required): Two or more .cast files
- `--pause` (default: `1.0`): Seconds of pause inserted between recordings
- `--output` / `-o`: Output file (default: stdout)

**Behavior:**
- Header is taken from the first file. `width` and `height` are set to the
  maximum across all files.
- Events from file N+1 are time-shifted to start `pause` seconds after the
  last event of file N.
- A clear-screen event (`\033[2J\033[H`) is inserted between recordings.

## CLI Interface

```
asciinema-edit <command> [options]
```

Commands: `embed`, `redact`, `insert-relative`, `insert-absolute`, `cut`, `join`

Global options:
- `--help`, `-h`: Show help
- `--version`: Show version

## Library API

```python
from asciinema_edit import Cast

cast = Cast.load("demo.cast")
cast.redact(pattern=r"secret-\w+", replacement="X")
cast.insert_relative(text="DEMO", line=1, col=1, color="red", start=0.0, end=5.0)
cast.insert_absolute(text="DEMO", line=1, col=1, color="red", start=0.0, end=5.0)
cast.cut(start=3.0, end=7.0)
merged = Cast.join([cast1, cast2], pause=1.0)
merged.save("output.cast")
snippet = cast.embed(autoplay=True)
```

## Non-Goals

- Real-time recording or playback
- Cast v1 format support
- Interactive TUI editor
- v2 <-> v3 conversion (format is preserved as-is)

## Testing

- Unit tests for each feature using pytest
- Fixtures: synthetic .cast files created in-memory
- Coverage targets: all public API methods, edge cases (empty cast, overlapping
  times, Unicode, ANSI sequences in redaction targets)
