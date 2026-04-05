"""Tests for asciinema_edit.cli module."""

from __future__ import annotations

import textwrap

import pytest

from asciinema_edit.cli import main

SIMPLE_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "$ echo hello\\r\\n"]
    [0.5, "o", "hello\\r\\n"]
    [1.0, "o", "$ "]
""")

SECRET_CAST = textwrap.dedent("""\
    {"version": 2, "width": 80, "height": 24}
    [0.0, "o", "token=abc123\\r\\n"]
    [0.5, "o", "safe text\\r\\n"]
""")


@pytest.fixture()
def cast_file(tmp_path):
    p = tmp_path / "demo.cast"
    p.write_text(SIMPLE_CAST, encoding="utf-8")
    return p


@pytest.fixture()
def secret_file(tmp_path):
    p = tmp_path / "secret.cast"
    p.write_text(SECRET_CAST, encoding="utf-8")
    return p


class TestCliEmbed:
    def test_embed_stdout(self, cast_file, capsys):
        main(["embed", str(cast_file)])
        out = capsys.readouterr().out
        assert "AsciinemaPlayer.create" in out
        assert "asciinema-player.min.js" in out

    def test_embed_to_file(self, cast_file, tmp_path):
        out = tmp_path / "snippet.html"
        main(["embed", str(cast_file), "-o", str(out)])
        content = out.read_text()
        assert "AsciinemaPlayer.create" in content

    def test_embed_autoplay(self, cast_file, capsys):
        main(["embed", str(cast_file), "--autoplay"])
        assert "autoPlay: true" in capsys.readouterr().out

    def test_embed_custom_version(self, cast_file, capsys):
        main(["embed", str(cast_file), "--cdn-version", "3.8.0"])
        assert "asciinema-player@3.8.0" in capsys.readouterr().out

    def test_embed_offline(self, cast_file, capsys):
        main(["embed", str(cast_file), "--offline"])
        out = capsys.readouterr().out
        assert "<style>" in out
        assert "cdn.jsdelivr.net" not in out
        assert "AsciinemaPlayer.create" in out

    def test_embed_offline_to_file(self, cast_file, tmp_path):
        out = tmp_path / "offline.html"
        main(["embed", str(cast_file), "--offline", "-o", str(out)])
        content = out.read_text()
        assert "<style>" in content
        assert len(content) > 10000  # JS+CSS inlined, should be large


class TestCliRedact:
    def test_redact_stdout(self, secret_file, capsys):
        main(["redact", str(secret_file), "-p", "abc123"])
        out = capsys.readouterr().out
        assert "abc123" not in out
        assert "XXXXXX" in out

    def test_redact_to_file(self, secret_file, tmp_path):
        out = tmp_path / "redacted.cast"
        main(["redact", str(secret_file), "-p", "abc123", "-o", str(out)])
        content = out.read_text()
        assert "abc123" not in content

    def test_redact_custom_replacement(self, secret_file, capsys):
        main(["redact", str(secret_file), "-p", "abc123", "-r", "#"])
        out = capsys.readouterr().out
        assert "######" in out

    def test_redact_multiple_patterns(self, secret_file, capsys):
        main(["redact", str(secret_file), "-p", "abc123", "-p", "safe"])
        out = capsys.readouterr().out
        assert "abc123" not in out
        assert "safe" not in out


class TestCliInsertRelative:
    def test_insert_relative_stdout(self, cast_file, capsys):
        main([
            "insert-relative", str(cast_file),
            "--text", "DEMO",
            "--line", "1", "--col", "1",
            "--start", "0.0", "--end", "1.0",
        ])
        out = capsys.readouterr().out
        assert "DEMO" in out

    def test_insert_relative_with_color(self, cast_file, capsys):
        main([
            "insert-relative", str(cast_file),
            "--text", "HI",
            "--line", "1", "--col", "1",
            "--start", "0.0", "--end", "1.0",
            "--color", "red",
        ])
        out = capsys.readouterr().out
        assert "\\u001b[31m" in out


class TestCliInsertAbsolute:
    def test_insert_absolute_stdout(self, cast_file, capsys):
        main([
            "insert-absolute", str(cast_file),
            "--text", "DEMO",
            "--line", "1", "--col", "1",
            "--start", "0.0", "--end", "1.0",
        ])
        out = capsys.readouterr().out
        assert "DEMO" in out
        # Should contain DECSTBM scroll margin (height=24)
        assert "\\u001b[2;24r" in out

    def test_insert_absolute_with_color(self, cast_file, capsys):
        main([
            "insert-absolute", str(cast_file),
            "--text", "HI",
            "--line", "1", "--col", "1",
            "--start", "0.0", "--end", "1.0",
            "--color", "red",
        ])
        out = capsys.readouterr().out
        assert "\\u001b[31m" in out

    def test_insert_absolute_teardown(self, cast_file, capsys):
        main([
            "insert-absolute", str(cast_file),
            "--text", "X",
            "--line", "1", "--col", "1",
            "--start", "0.0", "--end", "0.5",
        ])
        out = capsys.readouterr().out
        # Teardown resets margins
        assert "\\u001b[1;24r" in out


class TestCliCut:
    def test_cut_stdout(self, cast_file, capsys):
        main(["cut", str(cast_file), "--start", "0.3", "--end", "0.8"])
        out = capsys.readouterr().out
        from asciinema_edit.cast import Cast
        result = Cast.loads(out)
        # Event at 0.5 should be removed, leaving 2 events
        assert len(result.events) == 2
        # No event should have "hello\r\n" as its data
        assert all("hello\\r\\n" != e.data for e in result.events)

    def test_cut_to_file(self, cast_file, tmp_path):
        out = tmp_path / "cut.cast"
        main(["cut", str(cast_file), "--start", "0.3", "--end", "0.8", "-o", str(out)])
        from asciinema_edit.cast import Cast
        result = Cast.load(out)
        assert len(result.events) == 2


class TestCliJoin:
    def test_join_stdout(self, tmp_path, capsys):
        a = tmp_path / "a.cast"
        b = tmp_path / "b.cast"
        a.write_text(SIMPLE_CAST, encoding="utf-8")
        b.write_text(SIMPLE_CAST, encoding="utf-8")
        main(["join", str(a), str(b)])
        out = capsys.readouterr().out
        assert "\\u001b[2J" in out  # clear screen between (JSON-escaped)

    def test_join_custom_pause(self, tmp_path, capsys):
        a = tmp_path / "a.cast"
        b = tmp_path / "b.cast"
        a.write_text(SIMPLE_CAST, encoding="utf-8")
        b.write_text(SIMPLE_CAST, encoding="utf-8")
        main(["join", str(a), str(b), "--pause", "3.0"])
        out = capsys.readouterr().out
        # Verify it parses correctly
        from asciinema_edit.cast import Cast
        merged = Cast.loads(out)
        # Last event of first cast is at 1.0, so second starts at 4.0
        assert merged.events[3].time == pytest.approx(4.0)  # clear screen
