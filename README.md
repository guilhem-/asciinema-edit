# asciinema-edit

CLI tool and Python library for post-processing [asciinema](https://asciinema.org) recordings. Supports both v2 and v3 cast formats.

## Features

- **redact** - Hide sensitive text (passwords, tokens, keys) with regex pattern matching. Works on text typed character-by-character with backspaces, not just bulk output.
- **insert-relative** - Overlay text at a given position and time range. Drawn once; does not survive scrolling.
- **insert-absolute** - Overlay text pinned to a fixed screen position using scroll margins. Survives terminal scrolling.
- **cut** - Remove a time range and close the gap.
- **join** - Concatenate multiple recordings with configurable pause.
- **embed** - Generate a self-contained HTML snippet with inline player.

## Install

```bash
pip install -e .
```

## CLI

```
asciinema-edit <command> [options]
```

### redact

Replace text matching a regex pattern. Handles all cases: single-event output, character-by-character typing, and typing with backspaces/corrections.

```bash
# Hide API keys
asciinema-edit redact recording.cast -p "sk-[a-zA-Z0-9]+" -o clean.cast

# Multiple patterns, custom replacement
asciinema-edit redact recording.cast \
  -p "password=\S+" \
  -p "token=\S+" \
  -r "*" -o clean.cast
```

The replacement string is cycled to match the length of the matched text:

| `-r` | match | result |
|------|-------|--------|
| `X` | `secret` | `XXXXXX` |
| `*` | `toto` | `****` |
| `RED` | `secret` | `REDRED` |

### insert-relative

Add a text overlay drawn once at a specific screen position and time range. The overlay may scroll off screen with terminal output — best for short annotations or recordings without heavy scrolling.

```bash
asciinema-edit insert-relative recording.cast \
  --text "DEMO" --line 1 --col 30 \
  --color red --start 0.0 --end 5.0 \
  -o annotated.cast
```

### insert-absolute

Add a text overlay **pinned** to a fixed screen position using DECSTBM scroll margins. The terminal only scrolls within the remaining region, so the overlay stays in place regardless of output volume. At the end time, margins are reset and the overlay line is cleared.

```bash
asciinema-edit insert-absolute recording.cast \
  --text "DEMO" --line 1 --col 30 \
  --color red --start 0.0 --end 5.0 \
  -o annotated.cast
```

Colors (both insert commands): `red`, `green`, `blue`, `cyan`, `magenta`, `yellow`, `white`, `bright_*` variants, raw SGR codes (`32`), or hex (`#ff0000`).

### cut

Remove a time range and shift subsequent events back.

```bash
# Remove the segment from 3s to 7s
asciinema-edit cut recording.cast --start 3.0 --end 7.0 -o trimmed.cast
```

### join

Concatenate recordings with a clear screen and configurable pause between them.

```bash
asciinema-edit join part1.cast part2.cast part3.cast --pause 2.0 -o full.cast
```

Dimensions are set to the maximum across all files.

### embed

Generate a single HTML snippet ready to paste into a webpage. Cast data is inlined as base64.

```bash
# CDN mode (default) — references player JS/CSS from jsdelivr
asciinema-edit embed recording.cast --autoplay --loop > player.html

# Offline mode — inlines player JS/CSS, no network needed
asciinema-edit embed recording.cast --offline --autoplay -o player.html
```

The `--offline` flag bundles asciinema-player v3.15.1 directly into the HTML (~190 KB). The resulting file works without any network access.

Options: `--cdn-version`, `--cols`, `--rows`, `--theme`, `--poster`, `--autoplay`, `--loop`, `--offline`.

## Python API

```python
from asciinema_edit import Cast

cast = Cast.load("recording.cast")

# Redact secrets (handles backspaces and progressive typing)
clean = cast.redact(r"sk-[a-zA-Z0-9]+", replacement="X")

# Overlay text (relative — drawn once, may scroll away)
annotated = clean.insert_relative(
    text="DEMO", line=1, col=1,
    color="red", start=0.0, end=5.0,
)

# Overlay text (absolute — pinned with scroll margins)
annotated = clean.insert_absolute(
    text="DEMO", line=1, col=1,
    color="red", start=0.0, end=5.0,
)

# Cut dead time
trimmed = annotated.cut(start=12.0, end=18.0)

# Join multiple recordings
merged = Cast.join([cast1, cast2], pause=1.0)

# Save (preserves v2/v3 format)
trimmed.save("output.cast")

# Generate embeddable HTML
html = trimmed.embed(autoplay=True, loop=True)
```

All operations return a new `Cast` instance (immutable pattern).

## v2 / v3 format support

The format is auto-detected from the header and preserved on save:

- **v2**: absolute timestamps, flat header (`width`, `height`)
- **v3**: delta timing, nested header (`term.cols`, `term.rows`), comments (`#`), exit events (`x`)

## How redaction works

Redaction uses a built-in terminal simulator that tracks cursor position, backspaces (`\b`), and erase sequences (`\x1b[K`). This means it correctly handles:

1. Text appearing in a single event (`"secret123\r\n"`)
2. Text typed character-by-character across many events (`"s"`, `"e"`, `"c"`, ...)
3. Text typed with corrections/backspaces where the final screen content differs from the raw event stream

The pattern is matched against the actual screen content, and replacement characters are written back into the source events.

## Tests

```bash
python3 -m pytest tests/ -v
```

149 tests covering all commands, v2/v3 formats, cross-event redaction, backspace handling, ANSI preservation, Unicode, and CLI integration.
