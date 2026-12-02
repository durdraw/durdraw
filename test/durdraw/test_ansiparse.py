from types import SimpleNamespace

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
