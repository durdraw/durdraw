import struct
from types import SimpleNamespace

import pytest

from durdraw.durdraw_ansiparse import (
    get_width_and_height_of_ansi_blob,
    parse_ansi_escape_codes,
)


def app_state():
    return SimpleNamespace(
        colorMode="16",
        debug=False,
        defaultFgColor=8,
        defaultBgColor=0,
        sauce=None,
        wrapWidth=80,
    )


def test_csi_h_uses_one_based_row_and_column():
    frame = parse_ansi_escape_codes("\x1b[2;3HX", appState=app_state())

    assert frame.content[1][2] == "X"
    assert frame.content[2][3] == " "


def test_csi_h_defaults_missing_row_and_column_to_one():
    frame = parse_ansi_escape_codes(
        "\x1b[HZ\x1b[2;HX\x1b[;3HY",
        appState=app_state(),
    )

    assert frame.content[0][0] == "Z"
    assert frame.content[1][0] == "X"
    assert frame.content[0][2] == "Y"


def test_csi_f_moves_cursor_like_csi_h():
    frame = parse_ansi_escape_codes("\x1b[3;4fX", appState=app_state())

    assert frame.content[2][3] == "X"


def test_csi_save_and_restore_cursor_position():
    frame = parse_ansi_escape_codes(
        "A\x1b[s\x1b[3CB\x1b[uZ",
        appState=app_state(),
    )

    assert frame.content[0][0] == "A"
    assert frame.content[0][1] == "Z"
    assert frame.content[0][4] == "B"


def test_csi_backward_and_up_clamp_to_origin():
    frame = parse_ansi_escape_codes(
        "\x1b[5D\x1b[5AX",
        appState=app_state(),
    )

    assert frame.content[0][0] == "X"


def test_incomplete_csi_at_eof_does_not_crash_width_scan():
    assert get_width_and_height_of_ansi_blob("abc\x1b[\x00\x00") == (0, 0)

def test_16_color_ansi_uses_16_color_defaults_on_first_load():
    state = app_state()
    state.colorMode = "256"
    state.defaultFgColor = 7

    def switch_to_16_colors():
        state.colorMode = "16"
        state.defaultFgColor = 8

    state.ui = SimpleNamespace(switchTo16ColorMode=switch_to_16_colors)
    text = "A\x1b[1mB\x1b[0;47mC\x1b[1mD\x1b[0;33mE\x1b[1;37mF\x1b[0mG\n"

    first_load = parse_ansi_escape_codes(text, appState=state)
    reload = parse_ansi_escape_codes(text, appState=state)

    assert state.colorMode == "16"
    assert first_load.content[0][:7] == list("ABCDEFG")
    assert first_load.newColorMap[0][:7] == [
        [8, 0], [16, 0], [8, 7], [16, 7], [7, 0], [16, 0], [8, 0]
    ]
    assert first_load.newColorMap == reload.newColorMap


def test_late_indexed_color_keeps_original_256_color_defaults():
    state = app_state()
    state.colorMode = "256"
    state.defaultFgColor = 7
    text = "A\x1b[1mB\x1b[0mC\x1b[38;5;201mD\x1b[0mE\n"

    frame = parse_ansi_escape_codes(text, appState=state)

    assert state.colorMode == "256"
    assert frame.newColorMap[0][:5] == [[7, 0], [15, 0], [7, 0], [201, 0], [7, 0]]


def test_palette_switch_reports_parse_diagnostics_once(capsys):
    state = app_state()
    state.colorMode = "256"
    state.defaultFgColor = 7
    state.debug = True
    notifications = []

    def switch_to_16_colors():
        state.colorMode = "16"
        state.defaultFgColor = 8

    state.ui = SimpleNamespace(switchTo16ColorMode=switch_to_16_colors)
    caller = SimpleNamespace(notify=notifications.append)

    parse_ansi_escape_codes(
        "\x1b[?25lA\n", appState=state, caller=caller, console=True,
    )

    assert capsys.readouterr().out.count("Lines:") == 1
    assert len(notifications) == 1


def sauce_file(tmp_path, art, height, comments=()):
    """ Write an 80 column ANSI file with a SAUCE record, return its text and
        file name """
    data = art.encode("cp437") + b"\x1a"
    if comments:
        data += b"COMNT" + b"".join(c.encode().ljust(64) for c in comments)
    data += b"SAUCE00" + b"Title".ljust(35) + b"Artist".ljust(20) + b"Group".ljust(20)
    data += b"19950101" + struct.pack("<IBBHHHHBB", len(art), 1, 1, 80, height, 0, 0, len(comments), 0)
    data += bytes(22)
    path = tmp_path / "test.ans"
    path.write_bytes(data)
    return data.decode("cp437"), str(path)


@pytest.mark.parametrize("height", [0, 25, 40])
def test_art_longer_than_sauce_height_is_loaded_completely(tmp_path, height):
    art = "".join(f"line {i}\r\n" for i in range(60))
    text, filename = sauce_file(tmp_path, art, height)

    frame = parse_ansi_escape_codes(text, filename=filename, appState=app_state())

    assert "".join(frame.content[59]).rstrip() == "line 59"


def test_sauce_height_is_used_when_the_art_is_shorter(tmp_path):
    text, filename = sauce_file(tmp_path, "one line\r\n", 60)

    frame = parse_ansi_escape_codes(text, filename=filename, appState=app_state())

    assert len(frame.content) == 62


def test_sauce_comments_are_not_drawn(tmp_path):
    art = "".join(f"line {i}\r\n" for i in range(30))
    text, filename = sauce_file(tmp_path, art, 30, ["first comment", "second"])
    state = app_state()

    frame = parse_ansi_escape_codes(text, filename=filename, appState=state)

    lines = ["".join(line).rstrip() for line in frame.content]
    assert lines[29] == "line 29"
    assert set(lines[30:]) == {""}
    assert "first comment" in state.sauce.comment


def test_size_scan_wraps_like_the_parser():
    # The cursor moves right after the last column, so the "B" is on the
    # next line. 40 of these need 80 lines.
    text = ("A" * 80 + "\x1b[5CB\r\n") * 40

    assert get_width_and_height_of_ansi_blob(text) == (6, 80)
    frame = parse_ansi_escape_codes(text, appState=app_state())

    assert len(frame.content[0]) == 80
    assert frame.content[79][5] == "B"


def test_size_scan_remembers_the_lowest_line():
    # The cursor does not have to be on the last line at the end
    text = "\r\n" * 50 + "bottom" + "\x1b[1;1H"

    frame = parse_ansi_escape_codes(text, appState=app_state())

    assert "".join(frame.content[50]).rstrip() == "bottom"


def test_null_byte_is_a_blank():
    frame = parse_ansi_escape_codes("A\x00\x00B", appState=app_state())

    assert "".join(frame.content[0]).rstrip() == "A  B"


def test_nothing_is_drawn_after_the_end_of_file_character():
    text = "\x1b[44mA\x1a\x00\x00\x00"

    frame = parse_ansi_escape_codes(text, appState=app_state())

    assert frame.newColorMap[0][:3] == [[8, 1], [8, 0], [8, 0]]
