import locale
from unittest import mock

from durdraw.durdraw_ui_curses import UserInterface


def test_unsupported_locale_does_not_crash():
    ui = UserInterface.__new__(UserInterface)
    ui.log = mock.Mock()
    with mock.patch.object(locale, "setlocale", side_effect=locale.Error("unsupported locale setting")):
        ui.setUserLocale()
    ui.log.warning.assert_called_once()


def test_supported_locale_is_set_from_environment():
    ui = UserInterface.__new__(UserInterface)
    ui.log = mock.Mock()
    with mock.patch.object(locale, "setlocale") as setlocale:
        ui.setUserLocale()
    setlocale.assert_called_once_with(locale.LC_ALL, "")
    ui.log.warning.assert_not_called()


def test_bogus_locale_in_environment_does_not_crash(monkeypatch):
    monkeypatch.setenv("LC_ALL", "xx_XX.ISO-8859-1")
    saved = locale.setlocale(locale.LC_ALL)
    ui = UserInterface.__new__(UserInterface)
    ui.log = mock.Mock()
    try:
        ui.setUserLocale()
    finally:
        locale.setlocale(locale.LC_ALL, saved)
    ui.log.warning.assert_called_once()
