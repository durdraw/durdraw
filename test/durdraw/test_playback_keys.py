import curses
from collections import deque
from unittest.mock import Mock, patch

import pytest

from durdraw.durdraw_appstate import AppState
from durdraw.durdraw_ui_curses import UserInterface


def play_keys(*keys):
    ui = Mock()
    ui.appState = AppState()
    ui.appState.colorMode = "16"
    ui.opts.framerate = 12
    ui.chMap = {f"f{i}": i for i in range(1, 11)}
    ui.xy = [0, 1]
    ui.realstdscr.getmaxyx.return_value = (24, 80)
    ui.mov.currentFrame.delay = 0
    ui.stopPlaying.side_effect = lambda: UserInterface.stopPlaying(ui)

    # An empty nonblocking read, then Esc-p to leave playback.
    pending = deque([*keys, curses.ERR, 27, ord('p')])
    ui.stdscr.getch.side_effect = pending.popleft
    with patch("curses.ungetch", pending.appendleft):
        UserInterface.startPlaying(ui)
    return ui


@pytest.mark.parametrize("keys", [
    (27, ord('[')),
    (27, curses.ERR, ord('[')),
    (27, curses.KEY_PPAGE),
])
def test_previous_character_set_in_playback(keys):
    ui = play_keys(*keys)
    ui.prevCharSet.assert_called_once_with()
    ui.insertChar.assert_not_called()


def test_playback_leaves_the_next_escape_command_intact():
    ui = play_keys(27, ord('['), 27, ord(']'))
    ui.prevCharSet.assert_called_once_with()
    ui.nextCharSet.assert_called_once_with()
    ui.insertChar.assert_not_called()


@pytest.mark.parametrize("key", [curses.KEY_F1, curses.KEY_F10])
def test_playback_keeps_a_queued_function_key(key):
    ui = play_keys(27, ord('['), key)
    ui.prevCharSet.assert_called_once_with()
    ui.insertChar.assert_called_once()
    assert ui.insertChar.call_args.args[0] == key - curses.KEY_F1 + 1


def test_playback_does_not_insert_the_raw_arrow_suffix():
    ui = play_keys(27, ord('['), ord('A'))
    ui.prevCharSet.assert_not_called()
    ui.insertChar.assert_not_called()


def test_playback_keeps_mrxvt_alt_arrow():
    ui = play_keys(27, ord('['), curses.KEY_LEFT)
    ui.prevBgColor.assert_called_once_with()
    ui.prevCharSet.assert_not_called()
