"""Core Cast model: load, manipulate, and save asciinema v2/v3 files."""

from __future__ import annotations

import copy
import json
import re
from base64 import b64encode
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO


@dataclass
class Event:
    """A single cast event. `time` is always stored as absolute seconds."""
    time: float
    type: str
    data: str

    def to_json_v2(self) -> str:
        return json.dumps([self.time, self.type, self.data])

    def to_json_v3(self, prev_time: float) -> str:
        delta = round(self.time - prev_time, 3)
        return json.dumps([delta, self.type, self.data])

    @classmethod
    def from_json(cls, line: str, *, absolute_time: float = 0.0, v3: bool = False) -> Event:
        raw = json.loads(line)
        if v3:
            # Delta timing: interval since previous event
            return cls(
                time=round(absolute_time + float(raw[0]), 6),
                type=str(raw[1]),
                data=str(raw[2]),
            )
        return cls(time=float(raw[0]), type=str(raw[1]), data=str(raw[2]))


@dataclass
class Header:
    version: int = 2
    width: int = 80
    height: int = 24
    timestamp: int | None = None
    title: str | None = None
    env: dict | None = None
    theme: dict | None = None
    # v3-specific fields
    term_type: str | None = None
    term_version: str | None = None
    idle_time_limit: float | None = None
    command: str | None = None
    tags: list[str] | None = None

    def to_json(self) -> str:
        if self.version >= 3:
            return self._to_json_v3()
        return self._to_json_v2()

    def _to_json_v2(self) -> str:
        d: dict = {"version": self.version, "width": self.width, "height": self.height}
        if self.timestamp is not None:
            d["timestamp"] = self.timestamp
        if self.title is not None:
            d["title"] = self.title
        if self.env is not None:
            d["env"] = self.env
        if self.theme is not None:
            d["theme"] = self.theme
        if self.idle_time_limit is not None:
            d["idle_time_limit"] = self.idle_time_limit
        if self.command is not None:
            d["command"] = self.command
        return json.dumps(d)

    def _to_json_v3(self) -> str:
        term: dict = {"cols": self.width, "rows": self.height}
        if self.term_type is not None:
            term["type"] = self.term_type
        if self.term_version is not None:
            term["version"] = self.term_version
        if self.theme is not None:
            term["theme"] = self.theme

        d: dict = {"version": self.version, "term": term}
        if self.timestamp is not None:
            d["timestamp"] = self.timestamp
        if self.title is not None:
            d["title"] = self.title
        if self.env is not None:
            d["env"] = self.env
        if self.idle_time_limit is not None:
            d["idle_time_limit"] = self.idle_time_limit
        if self.command is not None:
            d["command"] = self.command
        if self.tags is not None:
            d["tags"] = self.tags
        return json.dumps(d)

    @classmethod
    def from_json(cls, line: str) -> Header:
        d = json.loads(line)
        version = d.get("version", 2)
        if version >= 3:
            return cls._from_json_v3(d)
        return cls._from_json_v2(d)

    @classmethod
    def _from_json_v2(cls, d: dict) -> Header:
        return cls(
            version=d.get("version", 2),
            width=d.get("width", 80),
            height=d.get("height", 24),
            timestamp=d.get("timestamp"),
            title=d.get("title"),
            env=d.get("env"),
            theme=d.get("theme"),
            idle_time_limit=d.get("idle_time_limit"),
            command=d.get("command"),
        )

    @classmethod
    def _from_json_v3(cls, d: dict) -> Header:
        term = d.get("term", {})
        return cls(
            version=d.get("version", 3),
            width=term.get("cols", 80),
            height=term.get("rows", 24),
            term_type=term.get("type"),
            term_version=term.get("version"),
            theme=term.get("theme"),
            timestamp=d.get("timestamp"),
            title=d.get("title"),
            env=d.get("env"),
            idle_time_limit=d.get("idle_time_limit"),
            command=d.get("command"),
            tags=d.get("tags"),
        )


# Regex matching ANSI escape sequences (CSI, OSC, and single-char escapes)
_ANSI_RE = re.compile(r"(\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Za-z0-9])")


def _build_replacement(replacement: str, length: int) -> str:
    """Repeat/truncate *replacement* to exactly *length* visible characters."""
    if length == 0:
        return ""
    if len(replacement) == 0:
        return " " * length
    full, remainder = divmod(length, len(replacement))
    return replacement * full + replacement[:remainder]


def _redact_data(data: str, pattern: re.Pattern, replacement: str) -> str:
    """Replace regex matches in *data*, preserving embedded ANSI escapes."""
    parts = _ANSI_RE.split(data)
    visible_chars: list[tuple[int, int]] = []
    visible_str_parts: list[str] = []
    for i, part in enumerate(parts):
        if _ANSI_RE.fullmatch(part):
            continue
        for j, ch in enumerate(part):
            visible_chars.append((i, j))
        visible_str_parts.append(part)
    visible_str = "".join(visible_str_parts)

    replacements: list[tuple[int, int, str]] = []
    for m in pattern.finditer(visible_str):
        fill = _build_replacement(replacement, m.end() - m.start())
        replacements.append((m.start(), m.end(), fill))

    if not replacements:
        return data

    parts = list(parts)
    char_lists: dict[int, list[str]] = {}
    for vis_start, vis_end, fill in replacements:
        for k, fill_ch in enumerate(fill):
            vi = vis_start + k
            if vi >= len(visible_chars):
                break
            pi, ci = visible_chars[vi]
            if pi not in char_lists:
                char_lists[pi] = list(parts[pi])
            char_lists[pi][ci] = fill_ch

    for pi, cl in char_lists.items():
        parts[pi] = "".join(cl)

    return "".join(parts)


@dataclass
class _ScreenCell:
    """Tracks which event/offset produced a visible character on screen."""
    char: str
    event_idx: int
    data_offset: int  # character index within event.data


class _VirtualScreen:
    """Minimal terminal emulator that tracks the source of each screen cell."""

    def __init__(self, width: int = 80, height: int = 24) -> None:
        self.width = width
        self.height = height
        self.row = 0
        self.col = 0
        self.cells: dict[tuple[int, int], _ScreenCell] = {}
        self._saved: tuple[int, int] = (0, 0)

    def feed(self, event_idx: int, data: str) -> None:
        i = 0
        n = len(data)
        while i < n:
            c = data[i]

            if c == "\x1b":
                i = self._handle_escape(data, i)
                continue

            if c in ("\b", "\x7f"):
                self.col = max(0, self.col - 1)
                i += 1
                continue

            if c == "\r":
                self.col = 0
                i += 1
                continue

            if c == "\n":
                self.row += 1
                i += 1
                continue

            if c == "\t":
                self.col = min(self.col + (8 - self.col % 8), self.width - 1)
                i += 1
                continue

            if ord(c) < 32:  # other control chars (bell, etc.)
                i += 1
                continue

            # Printable character
            self.cells[(self.row, self.col)] = _ScreenCell(c, event_idx, i)
            self.col += 1
            if self.col >= self.width:
                self.col = 0
                self.row += 1
            i += 1

    def _handle_escape(self, data: str, i: int) -> int:
        if i + 1 >= len(data):
            return i + 1
        c1 = data[i + 1]
        if c1 == "[":
            return self._handle_csi(data, i + 2)
        if c1 == "]":  # OSC — skip until BEL or ST
            j = i + 2
            while j < len(data):
                if data[j] == "\x07":
                    return j + 1
                if data[j] == "\x1b" and j + 1 < len(data) and data[j + 1] == "\\":
                    return j + 2
                j += 1
            return j
        if c1 in "()":  # charset designation
            return min(i + 3, len(data))
        return i + 2  # other single-char escapes

    def _handle_csi(self, data: str, start: int) -> int:
        j = start
        while j < len(data) and (data[j].isdigit() or data[j] in ";?"):
            j += 1
        if j >= len(data):
            return j
        params_str = data[start:j]
        cmd = data[j]

        def _param(idx: int = 0, default: int = 1) -> int:
            parts = params_str.split(";") if params_str else []
            if idx < len(parts) and parts[idx]:
                return int(parts[idx])
            return default

        if cmd == "K":  # Erase in line
            n = _param(0, 0)
            if n == 0:
                for col in range(self.col, self.width):
                    self.cells.pop((self.row, col), None)
            elif n == 1:
                for col in range(self.col + 1):
                    self.cells.pop((self.row, col), None)
            elif n == 2:
                for col in range(self.width):
                    self.cells.pop((self.row, col), None)
        elif cmd == "J":  # Erase in display
            n = _param(0, 0)
            if n == 0:
                for col in range(self.col, self.width):
                    self.cells.pop((self.row, col), None)
                for r in range(self.row + 1, self.height):
                    for col in range(self.width):
                        self.cells.pop((r, col), None)
            elif n in (2, 3):
                self.cells.clear()
        elif cmd in ("H", "f"):
            self.row = _param(0, 1) - 1
            self.col = _param(1, 1) - 1
        elif cmd == "A":
            self.row = max(0, self.row - _param())
        elif cmd == "B":
            self.row += _param()
        elif cmd == "C":
            self.col = min(self.width - 1, self.col + _param())
        elif cmd == "D":
            self.col = max(0, self.col - _param())
        elif cmd == "s":
            self._saved = (self.row, self.col)
        elif cmd == "u":
            self.row, self.col = self._saved
        # Ignore colour/style (m) and others
        return j + 1

    def screen_text_and_map(self) -> tuple[str, list[_ScreenCell | None]]:
        """Return screen content as flat text and parallel source mapping."""
        if not self.cells:
            return "", []
        max_row = max(r for r, _ in self.cells)
        text_parts: list[str] = []
        cell_map: list[_ScreenCell | None] = []
        for row in range(max_row + 1):
            row_cols = [c for r, c in self.cells if r == row]
            if not row_cols:
                text_parts.append("\n")
                cell_map.append(None)
                continue
            for col in range(max(row_cols) + 1):
                cell = self.cells.get((row, col))
                if cell:
                    text_parts.append(cell.char)
                    cell_map.append(cell)
                else:
                    text_parts.append(" ")
                    cell_map.append(None)
            if row < max_row:
                text_parts.append("\n")
                cell_map.append(None)
        return "".join(text_parts), cell_map


def _redact_events_cross(
    events: list[Event],
    pattern: re.Pattern,
    replacement: str,
    width: int = 80,
    height: int = 24,
) -> list[Event]:
    """Redact across event boundaries using terminal simulation.

    A virtual screen tracks which event produced each visible cell.  The
    pattern is matched against the actual screen content so that backspaces,
    cursor moves, and erase sequences are handled correctly.  Matched cells
    are replaced in their source events.  A per-event pass also catches
    matches inside individual events (including text later erased).
    """
    # --- Phase 1: simulate terminal, find screen content ---
    screen = _VirtualScreen(width, height)
    for ev_idx, ev in enumerate(events):
        if ev.type == "o":
            screen.feed(ev_idx, ev.data)

    screen_text, cell_map = screen.screen_text_and_map()

    # Collect per-character replacements: event_idx -> {data_offset -> char}
    offset_replacements: dict[int, dict[int, str]] = {}
    for m in pattern.finditer(screen_text):
        fill = _build_replacement(replacement, m.end() - m.start())
        for k, fill_ch in enumerate(fill):
            pos = m.start() + k
            if pos < len(cell_map) and cell_map[pos] is not None:
                cell = cell_map[pos]
                offset_replacements.setdefault(cell.event_idx, {})[cell.data_offset] = fill_ch

    # --- Phase 2: apply screen-level replacements + per-event redaction ---
    new_events: list[Event] = []
    for ev_idx, ev in enumerate(events):
        if ev.type != "o":
            new_events.append(copy.copy(ev))
            continue

        data = ev.data

        # Apply screen-simulation replacements (character-level offsets)
        if ev_idx in offset_replacements:
            chars = list(data)
            for off, rch in offset_replacements[ev_idx].items():
                if off < len(chars):
                    chars[off] = rch
            data = "".join(chars)

        # Per-event pass: catch any remaining matches inside this event's
        # visible text (e.g. text that was typed then erased, which briefly
        # appeared on screen but isn't in the final screen state).
        data = _redact_data(data, pattern, replacement)

        new_events.append(Event(ev.time, ev.type, data))
    return new_events


def _color_to_ansi(color: str | None) -> str:
    """Convert a color spec to an ANSI SGR code string."""
    if not color:
        return ""
    color_map = {
        "black": "30", "red": "31", "green": "32", "yellow": "33",
        "blue": "34", "magenta": "35", "cyan": "36", "white": "37",
        "bright_black": "90", "bright_red": "91", "bright_green": "92",
        "bright_yellow": "93", "bright_blue": "94", "bright_magenta": "95",
        "bright_cyan": "96", "bright_white": "97",
    }
    if color in color_map:
        return f"\x1b[{color_map[color]}m"
    if color.isdigit():
        return f"\x1b[{color}m"
    if color.startswith("#") and len(color) == 7:
        r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
        return f"\x1b[38;2;{r};{g};{b}m"
    return ""


@dataclass
class Cast:
    header: Header = field(default_factory=Header)
    events: list[Event] = field(default_factory=list)

    @property
    def is_v3(self) -> bool:
        return self.header.version >= 3

    # -- I/O ----------------------------------------------------------------

    @classmethod
    def load(cls, path: str | Path) -> Cast:
        return cls.loads(Path(path).read_text(encoding="utf-8"))

    @classmethod
    def loads(cls, text: str) -> Cast:
        lines = text.strip().splitlines()
        if not lines:
            return cls()

        # Skip leading comments (v3 allows them, but first line must be header)
        header = Header.from_json(lines[0])
        v3 = header.version >= 3

        events: list[Event] = []
        abs_time = 0.0
        for line in lines[1:]:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            ev = Event.from_json(stripped, absolute_time=abs_time, v3=v3)
            abs_time = ev.time
            events.append(ev)

        return cls(header=header, events=events)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.dumps(), encoding="utf-8")

    def dumps(self) -> str:
        lines = [self.header.to_json()]
        if self.is_v3:
            prev = 0.0
            for ev in self.events:
                lines.append(ev.to_json_v3(prev))
                prev = ev.time
        else:
            lines.extend(ev.to_json_v2() for ev in self.events)
        return "\n".join(lines) + "\n"

    def write(self, fp: IO[str]) -> None:
        fp.write(self.dumps())

    # -- Operations ---------------------------------------------------------

    def redact(
        self,
        pattern: str | re.Pattern,
        replacement: str = "X",
    ) -> Cast:
        """Return a new Cast with matching text redacted in output events.

        Matches both within single events and across event boundaries
        (e.g. text typed character-by-character over multiple events).
        """
        if isinstance(pattern, str):
            pattern = re.compile(pattern)
        new_events = _redact_events_cross(
            self.events, pattern, replacement,
            width=self.header.width, height=self.header.height,
        )
        return Cast(header=copy.deepcopy(self.header), events=new_events)

    def insert_relative(
        self,
        text: str,
        line: int,
        col: int,
        start: float,
        end: float,
        color: str | None = None,
    ) -> Cast:
        """Return a new Cast with a text overlay visible between *start* and *end*.

        The overlay is drawn once at *start*.  It is only re-drawn after
        events that contain a screen clear (``\\x1b[2J`` / ``\\x1b[3J``)
        which would wipe it.  Normal scrolling does not trigger a re-draw,
        avoiding the duplication artefact that absolute positioning causes
        in a scrolling terminal.

        No restore event is emitted at *end*: subsequent output naturally
        repaints the screen.
        """
        color_on = _color_to_ansi(color)
        color_off = "\x1b[0m" if color_on else ""

        overlay_seq = (
            f"\x1b[s"
            f"\x1b[{line};{col}H"
            f"{color_on}{text}{color_off}"
            f"\x1b[u"
        )

        # Screen-clear sequences that would wipe the overlay.
        _CLEAR_SEQS = ("\x1b[2J", "\x1b[3J")

        new_events: list[Event] = []
        for ev in self.events:
            if ev.type == "o" and start <= ev.time < end:
                # Re-inject overlay only after screen clears.
                if any(seq in ev.data for seq in _CLEAR_SEQS):
                    new_events.append(Event(
                        time=ev.time, type=ev.type,
                        data=ev.data + overlay_seq,
                    ))
                else:
                    new_events.append(ev)
            else:
                new_events.append(ev)

        # Always inject the overlay at *start*.
        new_events.append(Event(time=start, type="o", data=overlay_seq))
        new_events.sort(key=lambda e: (e.type == "x", e.time, e.type != "o"))

        return Cast(header=copy.deepcopy(self.header), events=new_events)

    def insert_absolute(
        self,
        text: str,
        line: int,
        col: int,
        start: float,
        end: float,
        color: str | None = None,
    ) -> Cast:
        """Return a new Cast with a text overlay pinned to a fixed screen position.

        Uses DECSTBM scroll margins to protect the overlay line from
        scrolling.  The terminal only scrolls within the remaining region,
        so the overlay stays in place regardless of output volume.

        At *end* the scroll margins are reset to full screen and the
        overlay line is erased.
        """
        height = self.header.height
        color_on = _color_to_ansi(color)
        color_off = "\x1b[0m" if color_on else ""

        # Scroll region that excludes the overlay line.
        if line <= height // 2:
            scroll_top, scroll_bot = line + 1, height
        else:
            scroll_top, scroll_bot = 1, line - 1

        margin_seq = f"\x1b[{scroll_top};{scroll_bot}r"

        # Save cursor BEFORE setting margins (DECSTBM resets cursor to
        # home), draw the overlay, then restore cursor to its original
        # position so the recording continues from where it left off.
        setup_seq = (
            f"\x1b[s"                              # save cursor (recording position)
            f"{margin_seq}"                        # set scroll margins (resets cursor)
            f"\x1b[{line};{col}H"                  # move to overlay position
            f"{color_on}{text}{color_off}"         # draw overlay
            f"\x1b[u"                              # restore cursor to recording position
        )

        teardown_seq = (
            f"\x1b[s"                              # save cursor
            f"\x1b[1;{height}r"                    # reset margins to full screen
            f"\x1b[{line};1H"                      # move to overlay line
            f"\x1b[2K"                             # erase the overlay line
            f"\x1b[u"                              # restore cursor
        )

        _CLEAR_SEQS = ("\x1b[2J", "\x1b[3J")

        new_events: list[Event] = []
        for ev in self.events:
            if ev.type == "o" and start <= ev.time < end:
                if any(seq in ev.data for seq in _CLEAR_SEQS):
                    new_events.append(Event(
                        time=ev.time, type=ev.type,
                        data=ev.data + setup_seq,
                    ))
                else:
                    new_events.append(ev)
            else:
                new_events.append(ev)

        new_events.append(Event(time=start, type="o", data=setup_seq))
        new_events.append(Event(time=end, type="o", data=teardown_seq))
        new_events.sort(key=lambda e: (e.type == "x", e.time, e.type != "o"))

        return Cast(header=copy.deepcopy(self.header), events=new_events)

    def cut(self, start: float, end: float) -> Cast:
        """Return a new Cast with events in [start, end) removed and times adjusted."""
        duration = end - start
        new_events = []
        for ev in self.events:
            if start <= ev.time < end:
                continue
            t = ev.time - duration if ev.time >= end else ev.time
            new_events.append(Event(time=round(t, 6), type=ev.type, data=ev.data))
        return Cast(header=copy.deepcopy(self.header), events=new_events)

    @classmethod
    def join(cls, casts: list[Cast], pause: float = 1.0) -> Cast:
        """Concatenate multiple casts into one."""
        if not casts:
            return cls()

        width = max(c.header.width for c in casts)
        height = max(c.header.height for c in casts)
        header = copy.deepcopy(casts[0].header)
        header.width = width
        header.height = height

        merged_events: list[Event] = []
        offset = 0.0

        for i, cast in enumerate(casts):
            if i > 0:
                merged_events.append(
                    Event(time=round(offset, 6), type="o", data="\x1b[2J\x1b[H")
                )
            for ev in cast.events:
                merged_events.append(
                    Event(
                        time=round(ev.time + offset, 6),
                        type=ev.type,
                        data=ev.data,
                    )
                )
            if cast.events:
                offset = merged_events[-1].time + pause

        return cls(header=header, events=merged_events)

    def embed(
        self,
        cdn_version: str = "3.15.1",
        cols: int | None = None,
        rows: int | None = None,
        autoplay: bool = False,
        loop: bool = False,
        theme: str | None = None,
        poster: str | None = None,
        offline: bool = False,
    ) -> str:
        """Generate a self-contained HTML snippet with inline cast data.

        When *offline* is True, the player JS and CSS are inlined from the
        bundled vendor copy so the resulting HTML works without network access.
        """
        cast_json = self.dumps()
        cast_b64 = b64encode(cast_json.encode("utf-8")).decode("ascii")

        w = cols or self.header.width
        h = rows or self.header.height

        opts: list[str] = [
            f'cols: {w}',
            f'rows: {h}',
        ]
        if autoplay:
            opts.append("autoPlay: true")
        if loop:
            opts.append("loop: true")
        if theme:
            opts.append(f'theme: "{theme}"')
        if poster:
            opts.append(f'poster: "{poster}"')

        opts_str = ", ".join(opts)

        if offline:
            from asciinema_edit.vendor import player_css, player_js
            css = player_css()
            js = player_js()
            head = f"<style>\n{css}\n</style>\n<script>\n{js}\n</script>"
        else:
            head = (
                f'<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/asciinema-player@{cdn_version}/dist/bundle/asciinema-player.css" />\n'
                f'<script src="https://cdn.jsdelivr.net/npm/asciinema-player@{cdn_version}/dist/bundle/asciinema-player.min.js"></script>'
            )

        return f"""\
{head}
<div id="asciinema-container"></div>
<script>
  (function() {{
    var b64 = "{cast_b64}";
    AsciinemaPlayer.create(
      "data:application/json;base64," + b64,
      document.getElementById("asciinema-container"),
      {{ {opts_str} }}
    );
  }})();
</script>"""
