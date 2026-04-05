"""Tests for asciinema_edit.cast module."""

from __future__ import annotations

import json
import re
import textwrap

import pytest

from asciinema_edit.cast import (
    Cast,
    Event,
    Header,
    _VirtualScreen,
    _build_replacement,
    _color_to_ansi,
    _redact_data,
    _redact_events_cross,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SIMPLE_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "$ echo hello\\r\\n"]
    [0.5, "o", "hello\\r\\n"]
    [1.0, "o", "$ "]
""")

SECRET_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "token=abc123secret\\r\\n"]
    [0.5, "o", "password: s3cret!\\r\\n"]
    [1.0, "o", "done\\r\\n"]
""")

CAST_A = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "A-start\\r\\n"]
    [1.0, "o", "A-end\\r\\n"]
""")

CAST_B = textwrap.dedent("""\
    {"version": 2, "width": 120, "height": 30}
    [0.0, "o", "B-start\\r\\n"]
    [2.0, "o", "B-end\\r\\n"]
""")


# ---------------------------------------------------------------------------
# Event
# ---------------------------------------------------------------------------

class TestEvent:
    def test_roundtrip(self):
        ev = Event(time=1.5, type="o", data="hello\r\n")
        restored = Event.from_json(ev.to_json_v2())
        assert restored.time == ev.time
        assert restored.type == ev.type
        assert restored.data == ev.data

    def test_from_json(self):
        ev = Event.from_json('[0.123, "o", "test"]')
        assert ev.time == pytest.approx(0.123)
        assert ev.type == "o"
        assert ev.data == "test"


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

class TestHeader:
    def test_roundtrip(self):
        h = Header(version=2, width=120, height=40, title="demo")
        restored = Header.from_json(h.to_json())
        assert restored.width == 120
        assert restored.height == 40
        assert restored.title == "demo"

    def test_minimal(self):
        h = Header.from_json('{"version": 2, "width": 80, "height": 24}')
        assert h.timestamp is None
        assert h.env is None

    def test_optional_fields(self):
        h = Header(version=2, width=80, height=24, env={"SHELL": "/bin/bash"})
        d = json.loads(h.to_json())
        assert d["env"]["SHELL"] == "/bin/bash"
        assert "timestamp" not in d


# ---------------------------------------------------------------------------
# Cast load / save
# ---------------------------------------------------------------------------

class TestCastIO:
    def test_loads_dumps_roundtrip(self):
        cast = Cast.loads(SIMPLE_CAST)
        assert cast.header.width == 80
        assert len(cast.events) == 3
        assert cast.events[0].data == "$ echo hello\r\n"
        # Roundtrip
        reloaded = Cast.loads(cast.dumps())
        assert len(reloaded.events) == 3
        assert reloaded.events[1].data == "hello\r\n"

    def test_load_save_file(self, tmp_path):
        p = tmp_path / "test.cast"
        p.write_text(SIMPLE_CAST, encoding="utf-8")
        cast = Cast.load(p)
        out = tmp_path / "out.cast"
        cast.save(out)
        reloaded = Cast.load(out)
        assert len(reloaded.events) == 3

    def test_empty_cast(self):
        cast = Cast.loads("")
        assert cast.events == []

    def test_header_only(self):
        cast = Cast.loads('{"version": 2, "width": 80, "height": 24}')
        assert cast.events == []
        assert cast.header.version == 2


# ---------------------------------------------------------------------------
# Redact
# ---------------------------------------------------------------------------

class TestBuildReplacement:
    def test_single_char(self):
        assert _build_replacement("X", 5) == "XXXXX"

    def test_multi_char(self):
        assert _build_replacement("AB", 5) == "ABABA"

    def test_zero_length(self):
        assert _build_replacement("X", 0) == ""

    def test_empty_replacement(self):
        assert _build_replacement("", 3) == "   "


class TestRedactData:
    def test_simple(self):
        result = _redact_data("hello secret world", re.compile(r"secret"), "X")
        assert result == "hello XXXXXX world"

    def test_preserves_ansi(self):
        data = "pre\x1b[31msecret\x1b[0mpost"
        result = _redact_data(data, re.compile(r"secret"), "X")
        assert result == "pre\x1b[31mXXXXXX\x1b[0mpost"

    def test_ansi_spanning_match(self):
        # ANSI escape in the middle of the match region
        data = "ab\x1b[1mcd"
        result = _redact_data(data, re.compile(r"abcd"), "*")
        assert result == "**\x1b[1m**"

    def test_no_match(self):
        data = "nothing here"
        result = _redact_data(data, re.compile(r"missing"), "X")
        assert result == "nothing here"

    def test_multiple_matches(self):
        data = "foo bar foo"
        result = _redact_data(data, re.compile(r"foo"), "#")
        assert result == "### bar ###"

    def test_replacement_string(self):
        result = _redact_data("secret", re.compile(r"secret"), "REDACTED")
        assert result == "REDACT"  # truncated to length 6


class TestCastRedact:
    def test_basic_redaction(self):
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(pattern=r"abc123secret", replacement="X")
        assert "abc123secret" not in result.events[0].data
        assert "XXXXXXXXXXXX" in result.events[0].data

    def test_regex_pattern(self):
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(pattern=r"s\w+!", replacement="*")
        assert "s3cret!" not in result.events[1].data

    def test_multiple_patterns(self):
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(r"abc123secret")
        result = result.redact(r"s3cret!")
        assert "abc123secret" not in result.dumps()
        assert "s3cret!" not in result.dumps()

    def test_does_not_alter_non_output(self):
        text = '{"version": 2, "width": 80, "height": 24}\n[0.0, "i", "secret"]\n'
        cast = Cast.loads(text)
        result = cast.redact(r"secret")
        assert result.events[0].data == "secret"  # input events untouched

    def test_replacement_custom(self):
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(r"hello", replacement=" ")
        # No match, data unchanged
        assert result.events[0].data == cast.events[0].data

    def test_returns_new_cast(self):
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(r"abc123secret")
        assert result is not cast
        # Original unchanged
        assert "abc123secret" in cast.events[0].data


# ---------------------------------------------------------------------------
# Insert
# ---------------------------------------------------------------------------

class TestCastInsertRelative:
    def test_basic_insert(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="DEMO", line=1, col=1, start=0.0, end=2.0)
        # One standalone overlay event added at start
        assert len(result.events) == len(cast.events) + 1
        overlay = [e for e in result.events if "DEMO" in e.data]
        assert len(overlay) == 1
        assert overlay[0].time == 0.0

    def test_standalone_event_when_no_event_at_start(self):
        """A standalone overlay event is always added at start time."""
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="DEMO", line=1, col=1, start=0.25, end=0.75)
        assert len(result.events) == len(cast.events) + 1
        standalone = [e for e in result.events if e.time == 0.25]
        assert len(standalone) == 1
        assert "DEMO" in standalone[0].data

    def test_insert_events_sorted(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="HI", line=1, col=1, start=0.25, end=0.75)
        times = [e.time for e in result.events]
        assert times == sorted(times)

    def test_overlay_event_content(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="OVERLAY", line=5, col=10, start=0.0, end=1.0)
        show = [e for e in result.events if "OVERLAY" in e.data][0]
        assert "\x1b[5;10H" in show.data
        assert "\x1b[s" in show.data  # save cursor
        assert "\x1b[u" in show.data  # restore cursor

    def test_no_overlay_after_end(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="AB", line=1, col=1, start=0.0, end=0.5)
        after = [e for e in result.events if e.time >= 0.5]
        for ev in after:
            assert "AB" not in ev.data

    def test_reinject_after_screen_clear(self):
        """Overlay is re-injected after events that clear the screen."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "hello"]
            [0.5, "o", "\\u001b[2Jcleared"]
            [1.0, "o", "more"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_relative(text="PIN", line=1, col=1, start=0.0, end=2.0)
        # Standalone overlay at t=0.0 + overlay appended to clear event at t=0.5
        overlay_events = [e for e in result.events if "PIN" in e.data]
        assert len(overlay_events) == 2
        # The clear event should have overlay appended
        clear_ev = [e for e in result.events if "cleared" in e.data][0]
        assert "PIN" in clear_ev.data

    def test_no_reinject_on_normal_output(self):
        """Normal output events are NOT modified (avoids scroll duplication)."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "hello"]
            [0.5, "o", "world"]
            [1.0, "o", "end"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_relative(text="OVR", line=1, col=1, start=0.0, end=2.0)
        # Only the standalone overlay event should contain the overlay text
        overlay_events = [e for e in result.events if "OVR" in e.data]
        assert len(overlay_events) == 1

    def test_color(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="RED", line=1, col=1, start=0.0, end=1.0, color="red")
        show = [e for e in result.events if "RED" in e.data][0]
        assert "\x1b[31m" in show.data
        assert "\x1b[0m" in show.data

    def test_color_hex(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="X", line=1, col=1, start=0.0, end=1.0, color="#ff0000")
        show = [e for e in result.events if "\x1b[38;2;" in e.data][0]
        assert "\x1b[38;2;255;0;0m" in show.data

    def test_color_sgr_number(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="X", line=1, col=1, start=0.0, end=1.0, color="32")
        show = [e for e in result.events if "\x1b[32m" in e.data]
        assert len(show) >= 1

    def test_no_color(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="PLAIN", line=1, col=1, start=0.0, end=1.0)
        show = [e for e in result.events if "PLAIN" in e.data][0]
        assert "\x1b[0m" not in show.data

    def test_returns_new_cast(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="X", line=1, col=1, start=0.0, end=1.0)
        assert result is not cast

    def test_exit_event_preserved(self):
        """Exit events are not modified and stay in order."""
        cast_text = textwrap.dedent("""\
            {"version": 3, "term": {"cols": 80, "rows": 24}}
            [0.5, "o", "hello"]
            [0.0, "x", "0"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_relative(text="OVR", line=1, col=1, start=0.1, end=1.0)
        types = [e.type for e in result.events]
        assert types[-1] == "x"
        exit_ev = [e for e in result.events if e.type == "x"][0]
        assert exit_ev.data == "0"


# ---------------------------------------------------------------------------
# Cut
# ---------------------------------------------------------------------------

class TestCastCut:
    def test_basic_cut(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=0.3, end=0.8)
        # Event at 0.5 removed; events at 0.0 and 1.0 remain
        assert len(result.events) == 2

    def test_time_shift(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=0.3, end=0.8)
        # Event originally at 1.0 should shift by 0.5 → 0.5
        assert result.events[-1].time == pytest.approx(0.5)

    def test_events_before_cut_unchanged(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=0.3, end=0.8)
        assert result.events[0].time == pytest.approx(0.0)
        assert result.events[0].data == "$ echo hello\r\n"

    def test_cut_nothing(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=5.0, end=10.0)
        assert len(result.events) == 3

    def test_cut_all(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=0.0, end=2.0)
        assert len(result.events) == 0

    def test_cut_boundary_inclusive_start(self):
        cast = Cast.loads(SIMPLE_CAST)
        # Event at exactly 0.5 with start=0.5 should be removed
        result = cast.cut(start=0.5, end=0.8)
        remaining_times = [e.time for e in result.events]
        assert 0.5 not in remaining_times
        assert len(result.events) == 2

    def test_cut_boundary_exclusive_end(self):
        cast = Cast.loads(SIMPLE_CAST)
        # Event at exactly 1.0 with end=1.0 should NOT be removed
        result = cast.cut(start=0.3, end=1.0)
        assert len(result.events) == 2  # 0.0 and 1.0 (shifted to 0.3)

    def test_returns_new_cast(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.cut(start=0.3, end=0.8)
        assert result is not cast
        assert len(cast.events) == 3  # original unchanged


# ---------------------------------------------------------------------------
# Join
# ---------------------------------------------------------------------------

class TestCastJoin:
    def test_basic_join(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        merged = Cast.join([a, b], pause=1.0)
        # a has 2 events, b has 2 events, plus 1 clear-screen
        assert len(merged.events) == 5

    def test_dimensions_max(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        merged = Cast.join([a, b])
        assert merged.header.width == 120
        assert merged.header.height == 30

    def test_time_offsets(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        merged = Cast.join([a, b], pause=0.5)
        # a events: 0.0, 1.0
        # b offset = 1.0 + 0.5 = 1.5
        # clear-screen at 1.5, b events at 1.5 and 3.5
        assert merged.events[0].time == pytest.approx(0.0)
        assert merged.events[1].time == pytest.approx(1.0)
        assert merged.events[2].time == pytest.approx(1.5)  # clear screen
        assert merged.events[3].time == pytest.approx(1.5)  # B-start
        assert merged.events[4].time == pytest.approx(3.5)  # B-end

    def test_clear_screen_between(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        merged = Cast.join([a, b])
        clear_events = [e for e in merged.events if "\x1b[2J" in e.data]
        assert len(clear_events) == 1

    def test_single_cast(self):
        a = Cast.loads(CAST_A)
        merged = Cast.join([a])
        assert len(merged.events) == 2
        assert merged.events[0].time == pytest.approx(0.0)

    def test_empty_list(self):
        merged = Cast.join([])
        assert merged.events == []

    def test_custom_pause(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        merged = Cast.join([a, b], pause=5.0)
        # Last event of a is at 1.0 → b starts at 1.0 + 5.0 = 6.0
        assert merged.events[3].time == pytest.approx(6.0)

    def test_three_casts(self):
        a = Cast.loads(CAST_A)
        b = Cast.loads(CAST_B)
        c = Cast.loads(CAST_A)
        merged = Cast.join([a, b, c], pause=0.0)
        # a(2) + clear + b(2) + clear + c(2) = 8
        assert len(merged.events) == 8


# ---------------------------------------------------------------------------
# Embed
# ---------------------------------------------------------------------------

class TestCastEmbed:
    def test_contains_player_resources(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed()
        assert "asciinema-player.css" in html
        assert "asciinema-player.min.js" in html
        assert "AsciinemaPlayer.create" in html

    def test_contains_base64_data(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed()
        assert "data:application/json;base64," in html

    def test_cdn_version(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(cdn_version="3.8.0")
        assert "asciinema-player@3.8.0" in html

    def test_autoplay(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(autoplay=True)
        assert "autoPlay: true" in html

    def test_loop(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(loop=True)
        assert "loop: true" in html

    def test_theme(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(theme="monokai")
        assert 'theme: "monokai"' in html

    def test_custom_dimensions(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(cols=120, rows=40)
        assert "cols: 120" in html
        assert "rows: 40" in html

    def test_default_dimensions_from_header(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed()
        assert "cols: 80" in html
        assert "rows: 24" in html

    def test_poster(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(poster="npt:0:03")
        assert 'poster: "npt:0:03"' in html

    def test_self_contained(self):
        """Embed output should be a single pasteable HTML block."""
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed()
        assert html.startswith("<link")
        assert html.strip().endswith("</script>")

    def test_offline_inlines_js_and_css(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(offline=True)
        assert "<style>" in html
        assert "AsciinemaPlayer" in html
        # No CDN references
        assert "cdn.jsdelivr.net" not in html
        # Player code is inlined
        assert "var AsciinemaPlayer" in html or "AsciinemaPlayer.create" in html

    def test_offline_contains_cast_data(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(offline=True)
        assert "data:application/json;base64," in html

    def test_offline_respects_options(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(offline=True, autoplay=True, loop=True, cols=120, rows=40)
        assert "autoPlay: true" in html
        assert "loop: true" in html
        assert "cols: 120" in html
        assert "rows: 40" in html

    def test_offline_starts_with_style(self):
        cast = Cast.loads(SIMPLE_CAST)
        html = cast.embed(offline=True)
        assert html.startswith("<style>")


# ---------------------------------------------------------------------------
# Color helper
# ---------------------------------------------------------------------------

class TestColorToAnsi:
    def test_named_colors(self):
        assert _color_to_ansi("red") == "\x1b[31m"
        assert _color_to_ansi("green") == "\x1b[32m"
        assert _color_to_ansi("bright_cyan") == "\x1b[96m"

    def test_sgr_number(self):
        assert _color_to_ansi("33") == "\x1b[33m"

    def test_hex_color(self):
        assert _color_to_ansi("#00ff00") == "\x1b[38;2;0;255;0m"

    def test_none(self):
        assert _color_to_ansi(None) == ""

    def test_empty(self):
        assert _color_to_ansi("") == ""

    def test_invalid(self):
        assert _color_to_ansi("not-a-color") == ""


# ---------------------------------------------------------------------------
# Unicode edge cases
# ---------------------------------------------------------------------------

class TestUnicode:
    def test_redact_unicode(self):
        cast_text = '{"version": 2, "width": 80, "height": 24}\n[0.0, "o", "hello \u4e16\u754c secret"]\n'
        cast = Cast.loads(cast_text)
        result = cast.redact(r"secret", replacement="*")
        assert "\u4e16\u754c" in result.events[0].data
        assert "secret" not in result.events[0].data

    def test_insert_unicode(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_relative(text="\u2605\u2606", line=1, col=1, start=0.0, end=1.0)
        show = [e for e in result.events if "\u2605" in e.data]
        assert len(show) == 1


# ---------------------------------------------------------------------------
# v3 format support
# ---------------------------------------------------------------------------

V3_SIMPLE = textwrap.dedent("""\
    {"version": 3, "term": {"cols": 100, "rows": 30, "type": "xterm-256color"}, "timestamp": 1504467315, "title": "Demo"}
    [0.5, "o", "$ echo hello\\r\\n"]
    [0.3, "o", "hello\\r\\n"]
    [0.2, "o", "$ "]
""")

V3_WITH_COMMENTS = textwrap.dedent("""\
    {"version": 3, "term": {"cols": 80, "rows": 24}}
    # This is a comment
    [0.5, "o", "line1\\r\\n"]
    # Another comment
    [0.3, "o", "line2\\r\\n"]
""")

V3_WITH_MARKERS = textwrap.dedent("""\
    {"version": 3, "term": {"cols": 80, "rows": 24}}
    [0.5, "o", "start\\r\\n"]
    [1.0, "m", "checkpoint"]
    [0.5, "o", "end\\r\\n"]
    [0.1, "x", "0"]
""")

V3_CAST_A = textwrap.dedent("""\
    {"version": 3, "term": {"cols": 80, "rows": 24}}
    [0.0, "o", "A-start\\r\\n"]
    [1.0, "o", "A-end\\r\\n"]
""")

V3_CAST_B = textwrap.dedent("""\
    {"version": 3, "term": {"cols": 120, "rows": 30}}
    [0.0, "o", "B-start\\r\\n"]
    [2.0, "o", "B-end\\r\\n"]
""")


class TestV3Header:
    def test_parse_v3_header(self):
        cast = Cast.loads(V3_SIMPLE)
        assert cast.header.version == 3
        assert cast.header.width == 100
        assert cast.header.height == 30
        assert cast.header.term_type == "xterm-256color"
        assert cast.header.title == "Demo"
        assert cast.header.timestamp == 1504467315

    def test_v3_header_roundtrip(self):
        cast = Cast.loads(V3_SIMPLE)
        text = cast.dumps()
        reloaded = Cast.loads(text)
        assert reloaded.header.version == 3
        assert reloaded.header.width == 100
        assert reloaded.header.height == 30
        assert reloaded.header.term_type == "xterm-256color"

    def test_v3_header_serialization(self):
        cast = Cast.loads(V3_SIMPLE)
        header_json = json.loads(cast.header.to_json())
        assert header_json["version"] == 3
        assert header_json["term"]["cols"] == 100
        assert header_json["term"]["rows"] == 30
        assert header_json["term"]["type"] == "xterm-256color"
        assert "width" not in header_json  # v3 uses term.cols, not width

    def test_v3_tags(self):
        text = '{"version": 3, "term": {"cols": 80, "rows": 24}, "tags": ["demo", "test"]}\n'
        cast = Cast.loads(text)
        assert cast.header.tags == ["demo", "test"]
        header_json = json.loads(cast.header.to_json())
        assert header_json["tags"] == ["demo", "test"]


class TestV3DeltaTiming:
    def test_delta_to_absolute(self):
        """v3 delta times should be converted to absolute on load."""
        cast = Cast.loads(V3_SIMPLE)
        assert cast.events[0].time == pytest.approx(0.5)
        assert cast.events[1].time == pytest.approx(0.8)  # 0.5 + 0.3
        assert cast.events[2].time == pytest.approx(1.0)  # 0.8 + 0.2

    def test_absolute_to_delta_on_save(self):
        """v3 dumps should convert absolute back to delta."""
        cast = Cast.loads(V3_SIMPLE)
        text = cast.dumps()
        lines = text.strip().splitlines()
        ev0 = json.loads(lines[1])
        ev1 = json.loads(lines[2])
        ev2 = json.loads(lines[3])
        assert ev0[0] == pytest.approx(0.5)
        assert ev1[0] == pytest.approx(0.3)
        assert ev2[0] == pytest.approx(0.2)

    def test_roundtrip_preserves_timing(self):
        cast = Cast.loads(V3_SIMPLE)
        text = cast.dumps()
        reloaded = Cast.loads(text)
        for orig, reloaded_ev in zip(cast.events, reloaded.events):
            assert orig.time == pytest.approx(reloaded_ev.time, abs=1e-4)


class TestV3Comments:
    def test_comments_skipped(self):
        cast = Cast.loads(V3_WITH_COMMENTS)
        assert len(cast.events) == 2
        assert cast.events[0].data == "line1\r\n"
        assert cast.events[1].data == "line2\r\n"


class TestV3EventTypes:
    def test_marker_and_exit(self):
        cast = Cast.loads(V3_WITH_MARKERS)
        assert len(cast.events) == 4
        assert cast.events[1].type == "m"
        assert cast.events[1].data == "checkpoint"
        assert cast.events[3].type == "x"
        assert cast.events[3].data == "0"

    def test_marker_preserved_through_operations(self):
        cast = Cast.loads(V3_WITH_MARKERS)
        result = cast.redact(r"start", replacement="*")
        assert result.events[1].type == "m"
        assert result.events[1].data == "checkpoint"


class TestV3Redact:
    def test_redact_v3(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.redact(r"hello", replacement="*")
        assert "hello" not in result.events[1].data
        assert "*****" in result.events[1].data
        assert result.header.version == 3

    def test_redact_v3_roundtrip(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.redact(r"hello", replacement="#")
        text = result.dumps()
        reloaded = Cast.loads(text)
        assert reloaded.header.version == 3
        assert "hello" not in reloaded.events[1].data


class TestV3InsertRelative:
    def test_insert_v3(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.insert_relative(text="OVERLAY", line=1, col=1, start=0.0, end=2.0)
        # One standalone overlay event added
        assert len(result.events) == len(cast.events) + 1
        assert result.header.version == 3
        overlay = [e for e in result.events if "OVERLAY" in e.data]
        assert len(overlay) == 1

    def test_insert_v3_dumps_delta(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.insert_relative(text="HI", line=1, col=1, start=0.25, end=0.75)
        text = result.dumps()
        reloaded = Cast.loads(text)
        times = [e.time for e in reloaded.events]
        assert times == sorted(times)


class TestCastInsertAbsolute:
    def test_basic_insert_absolute(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_absolute(text="DEMO", line=1, col=1, start=0.0, end=2.0)
        # Two new events: setup at start, teardown at end
        assert len(result.events) == len(cast.events) + 2

    def test_setup_contains_margin_and_overlay(self):
        cast = Cast.loads(SIMPLE_CAST)  # height=24
        result = cast.insert_absolute(text="DEMO", line=1, col=1, start=0.0, end=2.0)
        setup = [e for e in result.events if "DEMO" in e.data][0]
        assert "\x1b[2;24r" in setup.data  # scroll margin excluding line 1
        assert "\x1b[1;1H" in setup.data   # cursor to overlay position
        assert "DEMO" in setup.data

    def test_teardown_resets_margins(self):
        cast = Cast.loads(SIMPLE_CAST)  # height=24
        result = cast.insert_absolute(text="DEMO", line=1, col=1, start=0.0, end=2.0)
        teardown = [e for e in result.events if e.time == 2.0][0]
        assert "\x1b[1;24r" in teardown.data  # full-screen reset
        assert "\x1b[2K" in teardown.data     # erase overlay line

    def test_scroll_margins_bottom_line(self):
        cast = Cast.loads(SIMPLE_CAST)  # height=24
        result = cast.insert_absolute(text="X", line=24, col=1, start=0.0, end=1.0)
        setup = [e for e in result.events if "X" in e.data and "\x1b[" in e.data][0]
        assert "\x1b[1;23r" in setup.data  # scroll region above overlay

    def test_scroll_margins_middle_line(self):
        cast = Cast.loads(SIMPLE_CAST)  # height=24
        result = cast.insert_absolute(text="X", line=5, col=1, start=0.0, end=1.0)
        setup = [e for e in result.events if "\x1b[6;24r" in e.data]
        assert len(setup) == 1  # line 5 in upper half → region [6, 24]

    def test_reinject_after_screen_clear(self):
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "hello"]
            [0.5, "o", "\\u001b[2Jcleared"]
            [1.0, "o", "more"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_absolute(text="PIN", line=1, col=1, start=0.0, end=2.0)
        # Setup at start + re-inject after clear
        overlay_events = [e for e in result.events if "PIN" in e.data]
        assert len(overlay_events) == 2
        clear_ev = [e for e in result.events if "cleared" in e.data][0]
        assert "PIN" in clear_ev.data
        assert "\x1b[2;24r" in clear_ev.data  # margins also re-set

    def test_no_reinject_on_normal_output(self):
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "hello"]
            [0.5, "o", "world"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_absolute(text="OVR", line=1, col=1, start=0.0, end=2.0)
        overlay_events = [e for e in result.events if "OVR" in e.data]
        assert len(overlay_events) == 1  # only the setup event

    def test_events_sorted(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_absolute(text="HI", line=1, col=1, start=0.25, end=0.75)
        times = [e.time for e in result.events]
        assert times == sorted(times)

    def test_color(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_absolute(text="RED", line=1, col=1, start=0.0, end=1.0, color="red")
        setup = [e for e in result.events if "RED" in e.data][0]
        assert "\x1b[31m" in setup.data
        assert "\x1b[0m" in setup.data

    def test_exit_event_preserved(self):
        cast_text = textwrap.dedent("""\
            {"version": 3, "term": {"cols": 80, "rows": 24}}
            [0.5, "o", "hello"]
            [0.0, "x", "0"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.insert_absolute(text="OVR", line=1, col=1, start=0.1, end=1.0)
        types = [e.type for e in result.events]
        assert types[-1] == "x"

    def test_returns_new_cast(self):
        cast = Cast.loads(SIMPLE_CAST)
        result = cast.insert_absolute(text="X", line=1, col=1, start=0.0, end=1.0)
        assert result is not cast


class TestV3InsertAbsolute:
    def test_insert_absolute_v3(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.insert_absolute(text="OVERLAY", line=1, col=1, start=0.0, end=2.0)
        assert len(result.events) == len(cast.events) + 2
        assert result.header.version == 3

    def test_insert_absolute_v3_dumps_delta(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.insert_absolute(text="HI", line=1, col=1, start=0.25, end=0.75)
        text = result.dumps()
        reloaded = Cast.loads(text)
        times = [e.time for e in reloaded.events]
        assert times == sorted(times)


class TestV3Cut:
    def test_cut_v3(self):
        cast = Cast.loads(V3_SIMPLE)
        # Events at absolute times: 0.5, 0.8, 1.0
        # Cut [0.6, 0.9) removes event at 0.8
        result = cast.cut(start=0.6, end=0.9)
        assert len(result.events) == 2
        assert result.header.version == 3

    def test_cut_v3_time_shift(self):
        cast = Cast.loads(V3_SIMPLE)
        result = cast.cut(start=0.6, end=0.9)
        # Event at 1.0 shifts back by 0.3 → 0.7
        assert result.events[-1].time == pytest.approx(0.7)


class TestV3Join:
    def test_join_v3(self):
        a = Cast.loads(V3_CAST_A)
        b = Cast.loads(V3_CAST_B)
        merged = Cast.join([a, b], pause=1.0)
        assert len(merged.events) == 5
        assert merged.header.version == 3
        assert merged.header.width == 120
        assert merged.header.height == 30

    def test_join_v3_dumps_delta(self):
        a = Cast.loads(V3_CAST_A)
        b = Cast.loads(V3_CAST_B)
        merged = Cast.join([a, b], pause=0.5)
        text = merged.dumps()
        reloaded = Cast.loads(text)
        times = [e.time for e in reloaded.events]
        assert times == sorted(times)


class TestV3Embed:
    def test_embed_v3(self):
        cast = Cast.loads(V3_SIMPLE)
        html = cast.embed()
        assert "AsciinemaPlayer.create" in html
        assert "cols: 100" in html
        assert "rows: 30" in html


class TestMixedVersionJoin:
    def test_join_v2_and_v3(self):
        """Joining v2 and v3 casts should work, output uses first cast's version."""
        v2 = Cast.loads(CAST_A)
        v3 = Cast.loads(V3_CAST_B)
        merged = Cast.join([v2, v3])
        assert merged.header.version == 2  # takes first cast's version
        assert merged.header.width == 120

    def test_join_v3_and_v2(self):
        v3 = Cast.loads(V3_CAST_A)
        v2 = Cast.loads(CAST_B)
        merged = Cast.join([v3, v2])
        assert merged.header.version == 3


# ---------------------------------------------------------------------------
# Cross-event (progressive typing) redaction
# ---------------------------------------------------------------------------

TYPED_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "$ "]
    [0.3, "o", "e"]
    [0.4, "o", "c"]
    [0.5, "o", "h"]
    [0.6, "o", "o"]
    [0.7, "o", " "]
    [0.8, "o", "s"]
    [0.9, "o", "e"]
    [1.0, "o", "c"]
    [1.1, "o", "r"]
    [1.2, "o", "e"]
    [1.3, "o", "t"]
    [1.4, "o", "1"]
    [1.5, "o", "2"]
    [1.6, "o", "3"]
    [1.7, "o", "\\r\\n"]
    [1.8, "o", "secret123\\r\\n"]
    [2.0, "o", "$ "]
""")


class TestCrossEventRedact:
    def test_typed_char_by_char(self):
        """secret123 typed one char at a time should be redacted."""
        cast = Cast.loads(TYPED_CAST)
        result = cast.redact(r"secret123", replacement="X")
        # The single-event occurrence at 1.8 must be redacted
        assert "secret123" not in result.events[-2].data
        assert "XXXXXXXXX" in result.events[-2].data
        # The char-by-char events (indices 6-14) must also be redacted
        typed_chars = "".join(e.data for e in result.events[6:15])
        assert "s" not in typed_chars or typed_chars == "XXXXXXXXX"
        assert typed_chars == "XXXXXXXXX"

    def test_typed_preserves_surrounding(self):
        """Events before/after the match should be untouched."""
        cast = Cast.loads(TYPED_CAST)
        result = cast.redact(r"secret123", replacement="*")
        assert result.events[0].data == "$ "     # prompt
        assert result.events[1].data == "e"       # 'e' of 'echo'
        assert result.events[5].data == " "       # space between echo and secret
        assert result.events[-1].data == "$ "     # final prompt

    def test_typed_with_multi_char_events(self):
        """Match spanning events of varying lengths."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "ab"]
            [0.1, "o", "cd"]
            [0.2, "o", "ef"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"bcde", replacement="#")
        assert result.events[0].data == "a#"
        assert result.events[1].data == "##"
        assert result.events[2].data == "#f"

    def test_typed_multiple_matches(self):
        """Multiple occurrences across events."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "tok"]
            [0.1, "o", "en"]
            [0.2, "o", " tok"]
            [0.3, "o", "en"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"token", replacement="X")
        all_data = "".join(e.data for e in result.events)
        assert "token" not in all_data
        assert "XXXXX XXXXX" == all_data

    def test_typed_with_ansi_in_middle(self):
        """ANSI escape inside a cross-event match is preserved."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "sec"]
            [0.1, "o", "\\u001b[31m"]
            [0.2, "o", "ret"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"secret", replacement="*")
        all_data = "".join(e.data for e in result.events)
        assert "secret" not in all_data
        assert "\x1b[31m" in all_data  # ANSI preserved
        # visible chars should all be *
        visible = all_data.replace("\x1b[31m", "")
        assert visible == "******"

    def test_typed_non_output_events_skipped(self):
        """Input events should not participate in cross-event matching."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "sec"]
            [0.1, "i", "ret"]
            [0.2, "o", "xyz"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"secret", replacement="*")
        # "sec" + "xyz" visible = "secxyz", no match for "secret"
        assert result.events[0].data == "sec"
        assert result.events[1].data == "ret"  # input untouched
        assert result.events[2].data == "xyz"

    def test_typed_regex_pattern(self):
        """Regex patterns work across event boundaries."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "key="]
            [0.1, "o", "abc"]
            [0.2, "o", "123"]
            [0.3, "o", " done"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"key=[a-z0-9]+", replacement="X")
        all_data = "".join(e.data for e in result.events)
        assert "abc" not in all_data
        assert "123" not in all_data
        assert all_data.endswith(" done")

    def test_single_event_still_works(self):
        """Single-event matches still work with the new cross-event code."""
        cast = Cast.loads(SECRET_CAST)
        result = cast.redact(r"abc123secret", replacement="X")
        assert "abc123secret" not in result.events[0].data
        assert "XXXXXXXXXXXX" in result.events[0].data

    def test_typed_v3_cross_event(self):
        """Cross-event redaction works on v3 (delta timing) casts."""
        cast_text = textwrap.dedent("""\
            {"version": 3, "term": {"cols": 80, "rows": 24}}
            [0.1, "o", "pass"]
            [0.1, "o", "word"]
            [0.1, "o", "="]
            [0.1, "o", "s"]
            [0.05, "o", "3"]
            [0.05, "o", "c"]
            [0.05, "o", "r"]
            [0.05, "o", "3"]
            [0.05, "o", "t"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"s3cr3t", replacement="*")
        all_data = "".join(e.data for e in result.events)
        assert "s3cr3t" not in all_data
        assert "password=******" == all_data


# ---------------------------------------------------------------------------
# Backspace / erase redaction (terminal simulation)
# ---------------------------------------------------------------------------

BACKSPACE_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.206, "o", "t"]
    [0.234, "o", "t"]
    [0.149, "o", "o"]
    [0.637, "o", "\\b\\u001b[K"]
    [0.207, "o", "\\b\\u001b[K"]
    [0.307, "o", "o"]
    [0.107, "o", "t"]
    [0.083, "o", "o"]
    [0.069, "o", "t"]
    [0.498, "o", "\\b\\u001b[K"]
""")


class TestVirtualScreen:
    def test_simple_text(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "hello")
        text, _ = s.screen_text_and_map()
        assert text == "hello"

    def test_backspace(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "abc\bd")
        text, _ = s.screen_text_and_map()
        assert text == "abd"  # \b moves cursor back, 'd' overwrites 'c'

    def test_backspace_erase(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "abc\b\x1b[K")
        text, _ = s.screen_text_and_map()
        assert text == "ab"

    def test_carriage_return(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "abc\rXY")
        text, _ = s.screen_text_and_map()
        assert text == "XYc"

    def test_newline(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "ab\r\ncd")
        text, cmap = s.screen_text_and_map()
        assert text == "ab\ncd"

    def test_multi_event(self):
        s = _VirtualScreen(80, 24)
        s.feed(0, "to")
        s.feed(1, "to")
        text, cmap = s.screen_text_and_map()
        assert text == "toto"
        assert cmap[0].event_idx == 0
        assert cmap[2].event_idx == 1

    def test_backspace_across_events(self):
        """User types 'tto', backspaces twice, types 'oto' — screen='toto'."""
        s = _VirtualScreen(80, 24)
        s.feed(0, "t")
        s.feed(1, "t")
        s.feed(2, "o")
        s.feed(3, "\b\x1b[K")  # erase 'o', cursor on col 2
        s.feed(4, "\b\x1b[K")  # erase second 't', cursor on col 1
        s.feed(5, "o")
        s.feed(6, "t")
        s.feed(7, "o")
        text, cmap = s.screen_text_and_map()
        assert text == "toto"
        # 't' from event 0, 'o' from event 5, 't' from event 6, 'o' from event 7
        assert cmap[0].event_idx == 0
        assert cmap[1].event_idx == 5
        assert cmap[2].event_idx == 6
        assert cmap[3].event_idx == 7


class TestBackspaceRedact:
    def test_backspace_cast(self):
        """The exact sequence from the user's bug report."""
        cast = Cast.loads(BACKSPACE_CAST)
        result = cast.redact(r"toto", replacement="X")
        # Simulate the screen to check visible result
        s = _VirtualScreen(80, 24)
        for ev in result.events:
            if ev.type == "o":
                s.feed(0, ev.data)
        text, _ = s.screen_text_and_map()
        assert "toto" not in text
        assert text.replace(" ", "") == "XXXX"  # 'toto' visible (last \b\x1b[K only erased the 5th char)

    def test_backspace_simple(self):
        """Type 'abc', backspace, type 'd' → screen='abd'. Redact 'abd'."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "a"]
            [0.1, "o", "b"]
            [0.2, "o", "c"]
            [0.3, "o", "\\b\\u001b[K"]
            [0.4, "o", "d"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"abd", replacement="*")
        s = _VirtualScreen(80, 24)
        for ev in result.events:
            if ev.type == "o":
                s.feed(0, ev.data)
        text, _ = s.screen_text_and_map()
        assert text == "***"

    def test_backspace_with_bulk_occurrence(self):
        """Same word appears typed-with-backspaces AND in bulk output."""
        cast_text = textwrap.dedent("""\
            {"version": 2, "width": 80, "height": 24}
            [0.0, "o", "x"]
            [0.1, "o", "\\b"]
            [0.2, "o", "s"]
            [0.3, "o", "e"]
            [0.4, "o", "c"]
            [0.5, "o", "\\r\\n"]
            [0.6, "o", "sec again"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"sec", replacement="#")
        # Check bulk event
        assert "sec" not in result.events[-1].data
        assert "###" in result.events[-1].data
        # Check screen
        s = _VirtualScreen(80, 24)
        for ev in result.events:
            if ev.type == "o":
                s.feed(0, ev.data)
        text, _ = s.screen_text_and_map()
        assert "sec" not in text

    def test_real_asciinema_backspace_sequence(self):
        """Full sequence from user's report with \b\x1b[K patterns."""
        cast_text = textwrap.dedent("""\
            {"version": 3, "term": {"cols": 80, "rows": 24}}
            [0.206, "o", "t"]
            [0.234, "o", "t"]
            [0.149, "o", "o"]
            [0.637, "o", "\\b\\u001b[K"]
            [0.207, "o", "\\b\\u001b[K"]
            [0.307, "o", "o"]
            [0.107, "o", "t"]
            [0.083, "o", "o"]
            [0.069, "o", "t"]
            [0.498, "o", "\\b\\u001b[K"]
        """)
        cast = Cast.loads(cast_text)
        result = cast.redact(r"toto", replacement="*")
        # After all events, visible screen should not contain "toto"
        s = _VirtualScreen(80, 24)
        for ev in result.events:
            if ev.type == "o":
                s.feed(0, ev.data)
        text, _ = s.screen_text_and_map()
        assert "toto" not in text
