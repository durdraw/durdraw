from types import SimpleNamespace
from unittest import mock

import pytest

import durdraw.durdraw_color_curses as color_curses


def make_ansi():
    app_state = SimpleNamespace(iceColors=False)
    return color_curses.AnsiArtStuff(app_state)


def fake_curses(color_pairs):
    """ A curses stand-in that only accepts pair numbers below color_pairs. """
    def init_pair(pair, fg, bg):
        if pair < 0 or pair > color_pairs - 1:
            raise ValueError(f"Color pair is greater than COLOR_PAIRS-1 ({color_pairs - 1}).")

    return mock.patch.multiple(
        color_curses.curses,
        COLOR_PAIRS=color_pairs,
        create=True,
        init_pair=mock.Mock(side_effect=init_pair),
        use_default_colors=mock.Mock(),
    )


def test_cga_color_pairs_with_64_pairs():
    """ 8-color terminals (TERM=xterm, vt100) only have color pairs 0-63. """
    ansi = make_ansi()
    with fake_curses(64):
        ansi.initColorPairs_cga()
    assert max(ansi.colorPairMap.values()) <= 63
    assert ansi.colorPairMap[(8, 7)] == ansi.colorPairMap[(16, 7)] == 57


def test_cga_color_pairs_with_more_pairs_keeps_pair_64():
    ansi = make_ansi()
    with fake_curses(256):
        ansi.initColorPairs_cga()
    assert ansi.colorPairMap[(8, 7)] == 64
