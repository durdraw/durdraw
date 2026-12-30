# This file is where the main loop/controller lives.
# It ought to have all curses code separated out into another file.

import curses
import curses.panel
import fnmatch
import glob
import gzip
import locale
import os
import os.path
import pathlib
import pdb
import pickle
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import traceback
import time
import unicodedata
import urllib
import urllib.error
import urllib.parse
import urllib.request

from concurrent.futures import ThreadPoolExecutor

#from durdraw.durdraw_appstate import AppState
from durdraw.durdraw_options import Options
from durdraw.durdraw_color_curses import AnsiArtStuff
from durdraw.durdraw_movie import Movie
from durdraw.durdraw_undo import UndoManager
from durdraw.durdraw_sixteencolors import SixteenColorsAPI
import durdraw.durdraw_file as durfile
from durdraw.durdraw_ui_widgets import StatusBar
import durdraw.durdraw_gui_manager as durgui
import durdraw.durdraw_movie as durmovie
import durdraw.neofetcher as neofetcher
import durdraw.durdraw_color_curses as dur_ansilib
import durdraw.durdraw_ansiparse as dur_ansiparse
import durdraw.durdraw_sauce as dursauce
import durdraw.durdraw_charsets as durchar
import durdraw.durdraw_plugin as durplug
import durdraw.durdraw_tabs as durtabs
import durdraw.plugins.reverse_movie as reverse_plugin # transform_movie
import durdraw.plugins.repeat_movie as repeat_plugin # transform_movie
import durdraw.plugins.bounce_movie as bounce_plugin # transform_movie
import durdraw.log as log

DEFAULT_LOAD_FILE_MASKS = ['*.dur', '*.durf', '*.asc', '*.ans', '*.txt', '*.diz', '*.nfo', '*.ice', '*.ansi']
ALL_FILE_MASKS = ['*']


class UserInterface():  # Separate view (curses) from this controller
    """ Draws user interface, has main UI loop. """
    def setUserLocale(self):
        """ Use the locale from the environment, falling back to the default
        locale if the system doesn't support it (like LANG=en_US.ISO-8859-1 on macOS). """
        try:
            locale.setlocale(locale.LC_ALL, '')
        except locale.Error:
            self.log.warning('Unsupported locale setting, using the default locale')

    #def __init__(self, stdscr, app):
    def __init__(self, app):
        signal.signal(signal.SIGINT, self.sigint_handler)
        self.opts = Options(width=app.width, height=app.height)
        self.appState = app # will be filled in by main() .. run-time app state stuff
        self.appState.ui = self
        self.log = self.appState.getLogger('ui_curses')
        self.log.info('UserInterface created')
        self.initCursorMode()
        self.clipBoard = None   # frame object
        self.charMapNumber = 0
        self.chMap = {}
        self.chMapString = ""
        self.chMap_offset = 0
        self.statusBar = None
        self.appState.unicodeBlockList = durchar.get_unicode_blocks_list()
        self.initCharSet()  # sometimes later options can store a char set to init - utf-8, cp437, etc.
        os.environ.setdefault('ESCDELAY', '10')
        self.appState.sixteenc_year = None
        self.appState.sixteenc_pack = None
        self.sixteenc_levels = ["root", "year", "pack"]  # hierarchy to replace directory hierarchy
        self.sixteenc_level = 0 # 0 = "root"
        self.sixteenc_years = None # [] A list of all the years
        self.selected_item_number = 0
        self.diz_caching_thread = None
        # initialize screen and draw the 'canvas'
        self.setUserLocale()    # set your locale
        self.realstdscr = curses.initscr()
        realmaxY,realmaxX = self.realstdscr.getmaxyx() # test size
        self.appState.realmaxY = realmaxY
        self.appState.realmaxX = realmaxX
        self.statusBarLineNum = realmaxY - 2
        self.stdscr = curses.newwin(realmaxY, realmaxX, 0, 0)   # Curses window
        self.window = self.stdscr
        if self.appState.charEncoding == 'cp437':
            self.stdscr.encoding = 'cp437'
        self.panel = curses.panel.new_panel(self.stdscr)    # Panel for drawing, to sit below menus
        self.panel.bottom()
        self.panel.show()
        self.pressingButton = False
        self.playingHelpScreen = False
        self.pushingToClip = False  # true while we are holding down mouse button to draw or erase
        self.metaKey = 0
        self.commandMode = False
        self.line_1_offset = 15
        self.transportOffset = 0
        #self.stdscr.box()
        self.gui = durgui.Gui(guiType="curses", window=self.stdscr)
        curses.start_color()    # Yeayuhhh
        self.ansi = AnsiArtStuff(self.appState)   # obj for misc ansi-related stuff
        # Disable mouse scrolling for Python versions below 3.10, as they don't have
        # curses.BUTTON5_*
        curses.mouseinterval(230);  # make clicking a bit easier. Default 166 according to ai lol.
        self.colorbg = 0    # default bg black
        self.colorfg = 7    # default fg white. These are overriden by the following self.init_x_colors_misc():

        self.tabs = durtabs.TabsManager(self.appState)

        if sys.version_info.major == 3:
            if sys.version_info.minor < 10:
                self.appState.hasMouseScroll = False
        if self.appState.colorMode == "256":
            if self.ansi.initColorPairs_256color():
                self.init_256_colors_misc()
                self.appState.totalFgColors = 255
                self.appState.totalBgColors = 1
            else:
                self.appState.colorMode = "16"
                self.appState.maxColors = 16
                self.appState.totalFgColors = 16
                self.appState.totalBgColors = 8
        if self.appState.colorMode == "16":
            self.init_16_colors_misc()
        if not app.quickStart and app.showStartupScreen:
            print(f"Color mode: {self.appState.colorMode}")
            time.sleep(2)
        try:
            self.colorpair = self.ansi.colorPairMap[(self.colorfg, self.colorbg)] # set ncurss color pair
        except:
            self.appState.colorMode = "16"
            self.appState.maxColors = 16
            self.ansi.initColorPairs_cga()
            self.init_16_colors_misc()
            self.appState.loadThemeFromConfig("Theme-16")
            if self.appState.blackbg:
                self.enableTransBackground()
            try:
                self.colorpair = self.ansi.colorPairMap[(self.colorfg, self.colorbg)] # set ncurss color pair
            except KeyError:
                pdb.set_trace()
        self.mov = Movie(self.opts) # initialize a new movie to work with
        #self.appState.openMovs.append(mov)
        self.undo = UndoManager(self, appState = self.appState)   # initialize undo/redo system
        self.undo.setHistorySize(self.appState.undoHistorySize)
        self.xy = [0, 1]     # cursor position x/y - was "curs"
        self.playing = False
        #curses.raw()
        curses.cbreak()
        curses.noecho()
        curses.nonl()
        self.stdscr.keypad(1)
        self.realmaxY,self.realmaxX = self.realstdscr.getmaxyx()
        self.testWindowSize()
        self.statusBar = StatusBar(self, x=self.statusBarLineNum, y=0, appState=self.appState)
        if self.appState.colorMode == "16":
            self.statusBar.colorPickerButton.hide()
            self.statusBar.colorPicker = self.statusBar.colorPicker_16
        if self.appState.playOnlyMode:
            self.statusBar.hide()
        else:
            for button in self.statusBar.buttons:
                if button in self.gui.buttons:
                    self.gui.buttons.remove(button)
                self.gui.add_button(button)
        #self.setWindowTitle("Durdraw")

        # set a default drawing character
        self.appState.drawChar = chr(self.chMap['f4'])
        self.statusBar.drawCharPickerButton.label = self.appState.drawChar

        self.statusBarLineNum = self.realmaxY - 2

        # Load custom character map files
        durchar.scan_charmap_folders(self.appState)

        self.plugin_system = None
        self.init_plugins()
        self.statusBar.mainMenu.add_item("Help", self.showHelp, "h", shortcut="esc-h")
        self.statusBar.mainMenu.add_item("Quit", self.safeQuit, "q", shortcut="esc-q")

        #self.loadCharsetFile("~/src/durdraw/coolset.ini")
        self.setCharacterSet("Durdraw Default")

    def init_plugins(self):
        self.plugin_system = durplug.DurPlugin()
        # Init user plugins
        plugin_number = 1
        found_plugins = False
        for plugin_name, plugin in self.plugin_system.loaded_plugins.items():
            if "type" in plugin["meta"]:
                if 'export' in plugin["meta"]["type"]:
                    self.statusBar.exportPluginsMenu.add_item(plugin["meta"]["name"], \
                        lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                        "", plugin=True)
                if 'menu_item' in plugin["meta"]["type"]:
                    if 'location' in plugin["meta"]:
                        shortcut = ''
                        if 'shortcut' in plugin['meta']:
                            shortcut = plugin["meta"]["shortcut"]
                        location = plugin["meta"]["location"]
                        itemName = plugin["meta"]["name"]
                        self.statusBar.menus[location].add_item(itemName, \
                            lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                            shortcut, plugin=True)
                        # If adding to main menu, move new item above Exit, so
                        # make sure Exit is the last item in the menu.
                        #self.statusBar.menus[location].move_item_up(itemName)

                if 'effect' in plugin["meta"]["type"] and not plugin["meta"]["internal"]:
                    found_plugins = True
                    if plugin_number < 10:
                        self.statusBar.animPluginsMenu.add_item(
                            str(plugin_number) + " " + plugin["meta"]["name"],
                            lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                            str(plugin_number),
                            plugin = True)
                        plugin_number += 1
                    else:
                        self.statusBar.animPluginsMenu.add_item(plugin["meta"]["name"], \
                            lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                            "",
                            plugin = True)
                        plugin_number += 1
            if found_plugins:
                self.statusBar.animMenu.add_item("Plugins", self.openAnimPluginsMenu, "p", has_submenu=True)
                self.statusBar.animPluginsMenu.handler.rebuild()
        # Init internal plugins
        plugin_number = 1
        found_plugins = False
        for plugin_name, plugin in self.plugin_system.loaded_plugins.items():
            if "type" in plugin["meta"]:
                if 'export' in plugin["meta"]["type"]:
                    self.statusBar.exportPluginsMenu.add_item(plugin["meta"]["name"], \
                        lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                        "", plugin = True)
                if 'effect' in plugin["meta"]["type"] and plugin["meta"]["internal"]:
                    found_plugins = True
                    if plugin_number < 10:
                        self.statusBar.transformMenu.add_item(
                            str(plugin_number) + " " + plugin["meta"]["name"],
                            #lambda: self.plugin_system.run_plugin(plugin_name, self.mov, ui=self),
                            lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                            str(plugin_number), plugin=True)
                        plugin_number += 1
                    else:
                        self.statusBar.transformMenu.add_item(plugin["meta"]["name"], \
                            #lambda: self.plugin_system.run_plugin(plugin_name, self.mov, ui=self),
                            lambda pn=plugin_name: self.plugin_system.run_plugin(pn, self.mov, ui=self),
                            "", plugin=True)
                        plugin_number += 1
        try:
            self.statusBar.transformMenu.handler.rebuild()
        except ValueError:
            pdb.set_trace()

    def pluginOptionsPrompt(self, opts):
        """ takes opts, a dict containing "key": value, pairs. Key is what the
            user should be prompted for, value is a default value.
            Ask th euser to fill out the values. Returns a new dict with 
            any changed values. """
        self.clearStatusLine()
        self.move(self.mov.sizeY, 0)
        self.stdscr.nodelay(0) # wait for input when calling getch
        for item in opts:
            # valid option types are probably 'int' 'float' and 'str':
            inputType = type(opts[item]).__name__
            validInputTypes = ['int', 'float', 'str', 'bool']
            if inputType in validInputTypes:
                validInput = False
                while validInput == False:
                    self.clearStatusLine()
                    self.promptPrint(f"Plugin option {inputType}: {item} [{opts[item]}] ")
                    curses.echo()
                    if inputType == 'bool':
                        result = chr(self.stdscr.getch())
                    else:
                        result = self.stdscr.getstr()
                    if result.strip() == b'' or result.strip() == '':
                        # leave default - use presesd enter.
                        validInput = True
                        pass
                    elif inputType == 'bool':
                        if result.lower() == 'y':
                            result = True
                            opts[item] = result
                            validInput = True
                        elif result.lower() == 'n':
                            result = False
                            opts[item] = result
                            validInput = True
                    # If plugin template expects a float, see if it's a float.
                    elif inputType == 'float':
                        try:
                            result = float(result)
                            opts[item] = result
                            validInput = True
                        except ValueError:
                            self.clearStatusLine()
                            resultType = type(result).__name__
                            self.notify(f"Error: exepcted {inputType}, got {resultType}.")
                    elif inputType == 'int':
                        try:
                            result = int(result)
                            opts[item] = result
                            validInput = True
                        except ValueError:
                            self.clearStatusLine()
                            resultType = type(result).__name__
                            self.notify(f"Error: exepcted {inputType}, got {resultType}.")
                            pdb.set_trace()
                    elif inputType == 'str':
                        if result.strip() == '':
                            # blank, so go default
                            validInput = True
                        else:
                            # If plugin is expecting a string, just pass it in.
                            #opts[item] = str(result)
                            opts[item] = result.decode()
                            validInput = True
                    else:
                        self.clearStatusLine()
                        self.notify(f"Plugin Error: {item} is {inputType}, but must be int, float or string. Canceled!")
                        curses.noecho()
                        return None
        curses.noecho()
        if self.playing:
            self.stdscr.nodelay(1) # don't wait for input when calling getch
        return opts



    def init_256_colors_misc(self):
        self.appState.theme = self.appState.theme_256
        self.appState.loadThemeFromConfig('Theme-256')
        if self.appState.customThemeFile:
            self.appState.loadThemeFile(self.appState.customThemeFile, 'Theme-256')
        if self.appState.playOnlyMode == False:
            self.appState.loadHelpFileThread(self.appState.durhelp256_fullpath)
            #self.appState.loadHelpFile(self.appState.durhelp256_page2_fullpath, page=2)
        self.colorbg = 0    # default bg black
        self.colorfg = 7    # default fg white
        self.appState.sideBar_minimum_width = 37
        self.appState.bottomBar_minimum_height = 10
        if self.statusBar != None:
            self.statusBar.colorPickerButton.enabled = True

    def init_16_colors_misc(self):
        self.appState.colorMode = "16"
        self.appState.theme = self.appState.theme_16
        self.appState.loadThemeFromConfig('Theme-16')
        if self.appState.playOnlyMode == False:
            self.appState.loadHelpFileThread(self.appState.durhelp16_fullpath)
            #self.appState.loadHelpFile(self.appState.durhelp16_page2_fullpath, page=2)
        if self.appState.customThemeFile:
            self.appState.loadThemeFile(self.appState.customThemeFile, 'Theme-256')
        self.colorfg = 8    # default fg white
        self.colorbg = 8    # default bg black
        self.appState.defaultFgColor = 8
        if self.appState.iceColors:
            self.colorfg = 7    # default fg white
            self.colorbg = 0    # default bg black
            self.appState.defaultFgColor = 7
        # phase 2 
        self.ansi.initColorPairs_cga()
        #self.ansi.initColorPairs_ice_colors()
        self.appState.sideBar_minimum_width = 12
        self.appState.bottomBar_minimum_height = 5
        if self.statusBar != None:
            self.statusBar.colorPickerButton.enabled = False

    def toggleMouse(self):
        """ enable and disable mouse """
        self.appState.hasMouse = not self.appState.hasMouse    # flip true/false
        if self.appState.hasMouse:
            self.initMouse()
        else:
            self.disableMouse()

    def disableMouse(self):
        print('\033[?1003l') # disable mouse reporting
        curses.mousemask(0)

    def initMouse(self):
        print('\033[?1003h') # enable mouse tracking with the XTERM API
        curses.mousemask(1)     # click response without drag support
        curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
        #print('\033[?1003h') # enable mouse tracking with the XTERM API
        # https://invisible-island.net/xterm/ctlseqs/ctlseqs.html#h2-Mouse-Tracking

    def initCursorMode(self):
        # Set cursor shape to block - this is now a command line option.
        #sys.stdout.write(f"\x1b[1 q")
        # 1 block blink
        # 2 block no blink
        # 3 underscore blink
        # 4 underscore no blink
        # 5 pipe blink
        # 6 pipe no blink
        if self.appState.screenCursorMode == "default":
            return
        elif self.appState.screenCursorMode == "block":
            sys.stdout.write("\x1b[1 q")
        elif self.appState.screenCursorMode == "underscore":
            sys.stdout.write(f"\x1b[3 q")
        elif self.appState.screenCursorMode == "pipe":
            sys.stdout.write(f"\x1b[5 q")
        sys.stdout.write("\n")

    def setCursorStyleBlock(self):
        self.appState.screenCursorMode = "block"
        self.initCursorMode()

    def setCursorStylePipe(self):
        self.appState.screenCursorMode = "pipe"
        self.initCursorMode()

    def setCursorStyleUnderscore(self):
        self.appState.screenCursorMode = "underscore"
        self.initCursorMode()

    def enableMouseReporting(self):
        # Use xterm API to report location of mouse cursor
        if self.appState.mouse_reporting == False:
            #self.notify("Enabled mouse reporting.")
            #pdb.set_trace()
            print('\033[?1003h') # enable mouse tracking with the XTERM API
            self.appState.mouse_reporting = True
            self.hardRefresh()
        #curses.mousemask(1)
        #curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)

    def disableMouseReporting(self, hard=False):
        if hard:
            self.appState.mouse_reporting = True
        if self.appState.mouse_reporting:
            #self.notify("Disabled mouse reporting.")
            #pdb.set_trace()
            print('\033[?1003l') # disable mouse reporting
            curses.mousemask(1)
            curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
            self.appState.mouse_reporting = False
            self.hardRefresh()



    def enableTransBackground(self):
        curses.use_default_colors()
        self.reloadLowColorPairs()

    def reloadLowColorPairs(self):
        if self.appState.colorMode == '16':
            self.ansi.initColorPairs_cga(trans=True)
        else:
            #curses.init_pair(1, 16, -1)     # black
            curses.init_pair(1, 4, -1)  # blue 
            curses.init_pair(2, 2, -1)  # green
            curses.init_pair(3, 6, -1)  # cyan
            curses.init_pair(4, 1, -1)  # red
            curses.init_pair(5, 5, -1)  # magenta
            curses.init_pair(6, 3, -1)  # yellow
            curses.init_pair(7, 7, -1) # white
            curses.init_pair(8, 8, -1)  # dark grey/bright black
            curses.init_pair(9, 12, -1) # bright blue
            curses.init_pair(10, 10, -1) # bright green
            curses.init_pair(11, 14, -1) # bright cyan
            curses.init_pair(12, 9, -1) # bright red
            curses.init_pair(13, 13, -1) # bright magenta
            curses.init_pair(14, 11, -1) # bright yellow
            curses.init_pair(15, 15, -1) # bright white

    def resetColorsToDefault(self):
        #curses.use_default_colors()
        self.enableTransBackground()

    def enableTrueVGAColors(self):
        curses.use_default_colors()
        # red
        intense = 1000  # hex FF
        low = 0
        med = self.rgb_color_to_ncurses_color(85)   # hex 55
        high = self.rgb_color_to_ncurses_color(170) # hex AA
        # ncurses init_color takes:
        # Color #, R, G, B, as 0-1000 instead of 0-255 values.
        curses.init_color(1, high, low, low)    # red
        curses.init_color(2, low, high, low)    # green
        curses.init_color(3, high, med, low)    # yellow/brown #AA5500
        curses.init_color(4, low, low, high)    # blue
        curses.init_color(5, high, low, high)    # magenta
        curses.init_color(6, low, high, high)    # cyan
        curses.init_color(7, high, high, high)    # white
        # bright VGA colors
        curses.init_color(8, med, med, med)    # bright black
        curses.init_color(9, intense, med, med)    # red
        curses.init_color(10, med, intense, med)    # green
        curses.init_color(11, intense, intense, low)    # yelmed/brown #AA5500
        curses.init_color(12, med, med, intense)    # blue
        curses.init_color(13, intense, med, intense)    # magenta
        curses.init_color(14, med, intense, intense)    # cyan
        curses.init_color(15, intense, intense, intense)    # white
        self.reloadLowColorPairs()

    def enableTrueSpeccyColors(self):
        curses.use_default_colors()
        # red
        intense = 1000  # hex FF
        low = 0
        med = self.rgb_color_to_ncurses_color(85)   # hex 55
        high = self.rgb_color_to_ncurses_color(216) # hex d8
        # ncurses init_color takes:
        # Color #, R, G, B, as 0-1000 instead of 0-255 values.
        curses.init_color(1, high, low, low)    # red
        curses.init_color(2, low, high, low)    # green
        curses.init_color(3, high, high, low)    # yellow/brown #AA5500
        curses.init_color(4, low, low, high)    # blue
        curses.init_color(5, high, low, high)    # magenta
        curses.init_color(6, low, high, high)    # cyan
        curses.init_color(7, high, high, high)    # white
        # bright VGA colors
        curses.init_color(8, low, low, low)    # bright black
        curses.init_color(9, intense, low, low)    # red
        curses.init_color(10, low, intense, low)    # green
        curses.init_color(11, intense, intense, low)    # yellow/brown #AA5500
        curses.init_color(12, low, low, intense)    # blue
        curses.init_color(13, intense, low, intense)    # magenta
        curses.init_color(14, low, intense, intense)    # cyan
        curses.init_color(15, intense, intense, intense)    # white
        self.reloadLowColorPairs()

    def enableTrueC64Colors(self):
        # Colors from https://www.c64-wiki.com/wiki/Color
        curses.use_default_colors()
        # red
        intense = 1000  # hex FF
        low = 0
        med = self.rgb_color_to_ncurses_color(85)   # hex 55
        high = self.rgb_color_to_ncurses_color(216) # hex d8
        fc = self.rgb_color_to_ncurses_color    # fix color
        # ncurses init_color takes:
        # Color #, R, G, B, as 0-1000 instead of 0-255 values.
        curses.init_color(1, fc(136), low, low)    # red #880000
        curses.init_color(2, low, fc(204), fc(85))    # green #00CC55
        curses.init_color(3, fc(102), fc(68), 0)    # brown #664400
        curses.init_color(4, low, low, fc(170))    # blue #0000AA
        curses.init_color(5, fc(204), fc(68), fc(204))    # violet/purple #CC44CC
        curses.init_color(6, fc(170), intense, fc(238))    # cyan #AAFFEE
        curses.init_color(7, fc(119), fc(119), fc(119))    # grey 2
        # bright VGA colors
        curses.init_color(8, fc(51), fc(51), fc(51))    # dark grey/grey 1
        curses.init_color(9, intense, fc(119), fc(119))    # light red #FF7777
        curses.init_color(10, fc(170), intense, fc(102))    # light green # AAFF66
        curses.init_color(11, fc(238), fc(238), fc(119))    # yellow #EEEE77
        curses.init_color(12, low, fc(136), intense)    # light blue #0088FF
        curses.init_color(13, fc(187), fc(187), fc(187))    # LIGHT GREY/grey 3! #BBBBBB
        curses.init_color(14, fc(221), fc(136), fc(85))    # Orange #DD8855
        curses.init_color(15, intense, intense, intense)    # white #FFFFFF
        self.reloadLowColorPairs()

    def map_rescale_value(self, value, from_min, from_max, to_min, to_max):
        """ Converts number from one scale/range to another """
        # Calculate the percentage of value between from_min and from_max
        percentage = (value - from_min) / (from_max - from_min)
        # Map the percentage to the range between to_min and to_max
        mapped_value = percentage * (to_max - to_min) + to_min
        return mapped_value

    def rgb_color_to_ncurses_color(self, value):
        """ Takes range 0-255, converts to 0-1000 range """
        ncurses_color_value = int(self.map_rescale_value(value, 0, 255, 0, 1000))
        return ncurses_color_value

    def setWindowTitle(self, title):
        if self.tabs.current_tab_number() != None:
            tab_number = self.tabs.current_tab_number()
        else:
            tab_number = ""
        if title == "":
            title = f"durdraw"
        else:
            title = f"durdraw: {tab_number} {title}"
        sys.stdout.write(f"\x1b]2;{title}\x07")
        sys.stdout.write(f'\33]0;{title}\a')
        sys.stdout.flush()

    def getPlaybackRange(self):
        """ ask for playback range presses cmd-r """
        self.clearStatusLine()
        self.move(self.mov.sizeY, 0)
        self.stdscr.nodelay(0) # wait for input when calling getch
        goodResponse = False
        while goodResponse == False:
            self.promptPrint("Start frame for playback [currently %i of %i, 0 for All]: " % \
                (self.appState.playbackRange[0], self.mov.frameCount))
            curses.echo()
            lowRange = self.stdscr.getstr()
            if lowRange.isdigit():
                lowRange = int(lowRange)
                if lowRange >= 0 and lowRange <= self.mov.frameCount:
                    goodResponse = True
                else:
                    self.notify("Must be a number between %i and %i" % (1, self.mov.frameCount))
                    goodResponse = False
            else:
                self.notify("Playback range not changed.")
                curses.noecho()
                if self.playing:
                    self.stdscr.nodelay(1) # don't wait for input when calling getch
                return False
        if lowRange == 0:
            self.setPlaybackRange(1, self.mov.frameCount)
            curses.noecho()
            if self.playing:
                self.stdscr.nodelay(1) # don't wait for input when calling getch
            return True
        goodResponse = False
        self.clearStatusLine()
        while goodResponse == False:
            self.promptPrint("End frame for playback [currently %i of %i]: " % \
                (self.appState.playbackRange[0], self.mov.frameCount))
            curses.echo()
            highRange = self.stdscr.getstr()
            if highRange.isdigit():
                highRange = int(highRange)
                if highRange >= lowRange and highRange <= self.mov.frameCount:
                    goodResponse = True
                else:
                    self.notify("Must be a number between %i and %i" % (lowRange, self.mov.frameCount))
                    goodResponse = False
            else:
                self.notify("Playback range not changed.")
                curses.noecho()
                if self.playing:
                    self.stdscr.nodelay(1) # don't wait for input when calling getch
                return False
        self.setPlaybackRange(lowRange, highRange)
        curses.noecho()
        if self.playing:
            self.stdscr.nodelay(1) # don't wait for input when calling getch
        return True
    

    def setPlaybackRange(self, start, stop):
        self.appState.playbackRange = (start, stop)

    def gotoFrameGetInput(self):
        self.clearStatusLine()
        self.move(self.mov.sizeY, 0)
        self.stdscr.nodelay(0) # wait for input when calling getch
        goodResponse = False
        while goodResponse == False:
            self.promptPrint("Enter frame to go to [currently %i of %i]: " % \
                (self.mov.currentFrameNumber, self.mov.frameCount))
            curses.echo()
            newFrameNumber = self.stdscr.getstr()
            if newFrameNumber.isdigit():
                newFrameNumber = int(newFrameNumber)
                if newFrameNumber >= 0 and newFrameNumber <= self.mov.frameCount:
                    goodResponse = True
                else:
                    self.notify("Must be a number between %i and %i" % (1, self.mov.frameCount))
                    goodResponse = False
            else:
                self.notify("Current frame number not changed.")
                curses.noecho()
                if self.playing:
                    self.stdscr.nodelay(1) # don't wait for input when calling getch
                return False
        if goodResponse:
            self.mov.gotoFrame(newFrameNumber)
        curses.noecho()

    def setAppState(self, appState):
        """ Takes the app state (running config options) and makes any changes
            needed to the UI/etc to honor that app state """
        self.appState = appState
        # set undo history size
        self.undo.setHistorySize(self.appState.undoHistorySize)

    def setFgColor(self, fg):
        self.colorfg = fg
        try:
            self.colorpair = self.ansi.colorPairMap[(self.colorfg, self.colorbg)] 
        except KeyError:
            try:    # If we're trying to use an unreigstered color pair, strip
                    # out the background and try again.
                self.colorbg = 0
                self.colorpair = self.ansi.colorPairMap[(self.colorfg, self.colorbg)] 
            except KeyError:
                self.notify(f"There was an error setting the color. fg: {self.colorfg}, bg: {self.colorbg}. Please file a bug report explaining how you got to this error.")

    def setBgColor(self, bg):
        self.colorbg = bg
        self.colorpair = self.ansi.colorPairMap[(self.colorfg, self.colorbg)] 

    def switchTo16ColorMode(self):
        self.switchToColorMode("16")

    def switchTo256ColorMode(self):
        if self.appState.maxColors < 256:
            self.notify("Unable to set 256 colors. Check your terminal configuration?")
        else:
            if not self.appState.durview_running:
                self.statusBar.drawCharPickerButton.show()
            self.switchToColorMode("256")

    def switchToColorMode(self, newMode: str, tab_switching = False):
        """ newMode, eg: '16' or '256' """
        self.appState.inferno = None
        if newMode == "16":
            #self.statusBar.colorPicker.hide()
            self.appState.colorMode = "16"
            self.ansi.initColorPairs_cga()
            self.init_16_colors_misc()
            #self.mov.change_palette_256_to_16()
            if not tab_switching:
                if self.clipBoard and isinstance(self.clipBoard, durmovie.Frame):
                    self.mov.change_palette_256_to_16(frame=self.clipBoard)
            self.appState.loadThemeFromConfig("Theme-16")
            self.statusBar.colorPickerButton.hide()
            #self.statusBar.charSetButton.hide()
            #if self.statusBar.colorPickerEnabled:
            #    self.statusBar.enableColorPicker()
            if self.appState.blackbg:
                self.enableTransBackground()
            # switch to 16 color sidebar picker
            self.statusBar.colorPicker.hide()
            self.statusBar.colorPicker = self.statusBar.colorPicker_16
            self.appState.totalFgColors = 16
            self.appState.totalBgColors = 8
            #self.statusBar.colorPicker.show()
        if newMode == "256":
            self.appState.colorMode = "256"
            self.ansi.initColorPairs_256color()
            self.init_256_colors_misc()
            if not tab_switching:
                self.mov.change_palette_16_to_256()
            self.appState.loadThemeFromConfig("Theme-256")
            self.statusBar.colorPickerButton.show()
            self.appState.totalFgColors = 255
            self.appState.totalBgColors = 1
            if self.appState.blackbg:
                self.enableTransBackground()
            #self.statusBar.charSetButton.show()
            #if not self.statusBar.colorPickerEnabled:
            #    self.statusBar.disableColorPicker()

            # switch to 256 color sidebar picker
            self.statusBar.colorPicker.hide()
            #self.statusBar.colorPicker_bg_16.hide()
            self.statusBar.colorPicker = self.statusBar.colorPicker_256
            #self.statusBar.colorPicker.show()
            # Show color picker if needed
        realmaxY,realmaxX = self.realstdscr.getmaxyx()
        if self.appState.sideBarEnabled and not self.playing:
            # Sidebar not showing, but enabled. Check and see if the window is wide enough
            if realmaxX > self.mov.sizeX + self.appState.sideBar_minimum_width:
                self.appState.sideBarShowing = True
                #self.notify("Wide. Showing color picker.")
                #if self.appState.colorMode == "256":
                if not self.appState.fetchMode and not self.appState.durview_running:
                    self.statusBar.colorPicker.show()
                #if self.appState.colorMode == "16":
                #    self.statusBar.colorPicker_bg_16.show()
            # Window is too narrow, but tall enough to show more stuff on the bottom.
        elif realmaxY - self.appState.bottomBar_minimum_height > self.mov.sizeY:
            #if self.appState.colorMode == "256":
            if not self.appState.fetchMode and not self.appState.durview_running:
                self.statusBar.colorPicker.show()
            #if self.appState.colorMode == "16":
            #    self.statusBar.colorPicker_bg_16.show()

    def nextFgColor(self):
        """ switch to next fg color, cycle back to beginning at max """
        if self.appState.colorMode == "256":
            if self.colorfg < 255:
                newColor = self.colorfg + 1
            else:
                newColor = 1
        elif self.appState.colorMode == "16":
            if self.appState.iceColors:
                hiColor = 15
            else:
                hiColor = 16
            if self.colorfg < hiColor:
                newColor = self.colorfg + 1
            else:
                newColor = 1
        self.setFgColor(newColor)
        #if self.appState.colorMode == "256":
        self.statusBar.colorPicker.handler.updateFgPicker()

    def prevFgColor(self):
        """ switch to prev fg color, cycle around to end if at beginning """
        if self.colorfg > 1:
            newColor = self.colorfg - 1
        else:
            if self.appState.colorMode == "16":
                if self.appState.iceColors:
                    newColor = 15
                else:
                    newColor = 16
            elif self.appState.colorMode == "256":
                newColor = 255
            else:
                newColor = 16   # default to 16 color
        self.setFgColor(newColor)
        #if self.appState.colorMode == "256":
        #    self.statusBar.colorPicker.handler.updateFgPicker()
        self.statusBar.colorPicker.handler.updateFgPicker()

    def nextBgColor(self):
        """ switch to the next bg color, cycle around if at beginning """
        if self.appState.colorMode == "256":
            lowColor = 0
            #hiColor = 255
            hiColor = 0
            if self.colorbg < hiColor:
                newColor = self.colorbg + 1
            else:
                newColor = lowColor
            self.setBgColor(newColor)
        elif self.appState.colorMode == "16":
            if self.appState.iceColors:
                lowColor = 0
                hiColor = 15
            else:
                lowColor = 1
                hiColor = 8
            if self.colorbg < hiColor:
                newColor = self.colorbg + 1
                if (self.colorfg == 7 and self.colorbg == 7) or (self.colorfg == 15 and self.colorbg == 7):  # skip over red on red
                    newColor = self.colorbg + 1
            else:
                newColor = lowColor
            # no ice colors - only 8 bg colors
            #elif self.colorbg < 8:
            #    newColor = self.colorbg + 1
            #    if (self.colorfg == 7 and self.colorbg == 7) or (self.colorfg == 15 and self.colorbg == 7):  # skip over red on red
            #        newColor = self.colorbg + 1
            #else:
            #    newColor = 1
            self.setBgColor(newColor)

    def prevBgColor(self):
        """ switch to prev bg color, cycle around to end if at beginning """
        if self.appState.colorMode == "256":
            lowColor = 0
            #hiColor = 255
            hiColor = 0
            if self.colorbg > lowColor:
                newColor = self.colorbg - 1
            else:
                newColor = hiColor
            self.setBgColor(newColor)
        else:
            if self.appState.iceColors:
                lowColor = 0
                hiColor = 15
            else:
                lowColor = 1
                hiColor = 8
            if self.colorbg > lowColor:
                newColor = self.colorbg - 1
                #if self.colorfg == 7 and self.colorbg == 7 or self.colorfg == 15 and self.colorbg == 7:  # skip over red on red
                #    newColor = self.colorbg - 1
            else:
                newColor = hiColor
            self.setBgColor(newColor)

    def cursorOff(self):
        try:
            curses.curs_set(0)  # turn off cursor
        except curses.error:
            pass    # .. if terminal supports it.

    def cursorOn(self):
        try:
            curses.curs_set(1)  # turn on cursor
        except curses.error:
            pass    # .. if terminal supports it.

    def addstr(self, y, x, string, attr=None): # addstr(y, x, str[, attr]) and addstr(str[, attr])
        """ Wraps ncurses addstr in a try;except, prevents addstr from
            crashing cureses if it fails """
        if not attr:
            try:
                self.stdscr.addstr(y, x, string.encode(self.appState.charEncoding, 'replace'))
                #if self.appState.charEncoding == 'utf-8':
                #    self.stdscr.addstr(y, x, string.encode('utf-8'))
                #else:
                #    self.stdscr.addstr(y, x, string)
            except UnicodeEncodeError:
                # Replace non-ascii characters with ' '
                string = string.encode('ascii', 'replace').decode('ascii').replace('?', ' ')
                self.stdscr.addstr(y, x, string) 
            except curses.error:
                self.testWindowSize()
        else:
            try:
                self.stdscr.addstr(y, x, string.encode(self.appState.charEncoding, 'replace'), attr)
                #if self.appState.charEncoding == 'utf-8':
                #    self.stdscr.addstr(y, x, strng.encode('utf-8'), attr)
                #else:
                #    self.stdscr.addstr(y, x, string, attr)
            except UnicodeEncodeError:
                string = string.encode('ascii', 'replace').decode('ascii').replace('?', ' ')
                self.stdscr.addstr(y, x, string, attr)
            except curses.error:
                self.testWindowSize()

    def move(self, y, x):
        realLine = y - self.appState.topLine
        realCol = x - self.appState.firstCol
        try:
            self.stdscr.move(realLine, realCol)
        except curses.error:
            self.testWindowSize()

    def notify(self, message, pause=False, wait_time=2500):
        self.cursorOff()
        self.clearStatusLine()
        self.addstr(self.statusBarLineNum, 0, message, curses.color_pair(self.appState.theme['notificationColor']))
        self.stdscr.refresh()
        if pause:
            curses.flushinp()
            if self.playing:
                self.stdscr.nodelay(0) # wait for input when calling getch
            waiting_for_input = True
            while waiting_for_input:
                self.disableMouseReporting()
                ch = self.stdscr.getch()
                # -1 when called by setCursorModePaint() when pressing enter
                # on Paint from Mouse/Mode menu. Not sure why.
                if ch == -1:
                    pass
                else:
                    waiting_for_input = False
            if self.playing:
                self.stdscr.nodelay(1) # do not wait for input when calling getch   
        if not pause:
            curses.napms(wait_time)
            curses.flushinp()
        self.clearStatusLine()
        self.cursorOn()
        self.stdscr.refresh()

    def get_terminal_size():
        """ Return 2 integers, lines/Y and columns/X, like curses' stdscr.getmaxyx() """
        size = os.get_terminal_size()
        return size.lines, size.columns

    def testWindowSize(self):
        """Test to see if window == too small for program to operate, and
        go into small window mode if necessary"""
        realmaxY, realmaxX = self.realstdscr.getmaxyx() # test size
        if realmaxY != self.realmaxY or realmaxX != self.realmaxX:
            self.resizeHandler()
        self.realmaxY, self.realmaxX = realmaxY, realmaxX
        #while self.realmaxX < 80 and not self.appState.playOnlyMode:
        while self.realmaxX < self.appState.minWindowWidth and not self.appState.playOnlyMode:
            self.smallWindowMode()   # go into small window loop.stdscr

    def smallWindowMode(self):
        """Clear the screen, draw a small message near 0,0 that the window
        == too small.  Keep doing so until the screen == resized larger."""
        self.stdscr.clear()
        self.stdscr.refresh()
        self.realmaxY,self.realmaxX = self.realstdscr.getmaxyx()
        #while self.realmaxX < self.mov.sizeX:
        while self.realmaxX < self.appState.minWindowWidth:
            try:
                self.addstr(0, 0, "Terminal is too small for the UI.")
                self.addstr(1, 0, f"Please enlarge to {self.appState.minWindowWidth} columns or larger, or press 'q' to quit")
            except:     # if window is too small for the message ^
                pass
            c = self.stdscr.getch()
            if c == 113:  # 113 == 'q'
                self.verySafeQuit()
            self.realmaxY,self.realmaxX = self.realstdscr.getmaxyx()
            self.stdscr.refresh()
            time.sleep(0.02)
        self.stdscr.refresh()
        self.stdscr.clear()
        #self.testWindowSize()

    def backspace(self):
        if self.xy[1] > 1:
            self.undo.push()
            self.xy[1] = self.xy[1] - 1
            if self.playing:
                insert = self.appState.insertMode   # back state up
                self.appState.insertMode = False
                self.deleteKeyPop(frange=self.appState.playbackRange)
                self.appState.insertMode = insert
            else:
                insert = self.appState.insertMode   # back state up
                self.appState.insertMode = False
                self.deleteKeyPop()
                self.appState.insertMode = insert

    def deleteKeyPop(self, frange=None):
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        if self.xy[1] > 0:
            self.undo.push()
            if frange:  # framge range
                for frameNum in range(frange[0] - 1, frange[1]):
                    self.mov.frames[frameNum].content[self.xy[0]].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].content[self.xy[0]].append(' ')         # at the end of each line.
                    self.mov.frames[frameNum].newColorMap[self.xy[0]].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].newColorMap[self.xy[0]].append([fg,bg])         # at the end of each line.
            else:
                self.mov.currentFrame.content[self.xy[0]].pop(self.xy[1] - 1)
                self.mov.currentFrame.content[self.xy[0]].append(' ')
                self.mov.currentFrame.newColorMap[self.xy[0]].pop(self.xy[1] - 1)
                self.mov.currentFrame.newColorMap[self.xy[0]].append([fg,bg])         # at the end of each line.

    def reverseDelete(self, frange=None):
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        if self.xy[1] > 0:
            self.undo.push()
            if frange:  # framge range
                for frameNum in range(frange[0] - 1, frange[1]):
                    self.mov.frames[frameNum].content[self.xy[0]].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].content[self.xy[0]].insert(0, ' ')         # at the end of each line.
                    self.mov.frames[frameNum].newColorMap[self.xy[0]].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].newColorMap[self.xy[0]].insert(0, [fg,bg])         # at the end of each line.
            else:
                self.mov.currentFrame.content[self.xy[0]].pop(self.xy[1] - 1)
                self.mov.currentFrame.content[self.xy[0]].insert(0, ' ')
                self.mov.currentFrame.newColorMap[self.xy[0]].pop(self.xy[1] - 1)
                self.mov.currentFrame.newColorMap[self.xy[0]].insert(0, [fg,bg])         # at the end of each line.


    def insertColor(self, fg=1, bg=0, frange=None, x=None, y=None, pushUndo=True):
        """ Sets the color for an x/y location on the current frame,
        or a range of frames """
        if pushUndo:    # push onto the clipboard stack
            self.undo.push()
        if x == None:
            x = self.xy[1]
        if y == None:
            y = self.xy[0]
        if frange:
            for fn in range(frange[0] - 1, frange[1]):
                self.mov.frames[fn].newColorMap[y][x - 1] = [fg, bg]
        else:
            self.mov.currentFrame.newColorMap[y][x - 1] = [fg, bg]
        #self.mov.currentFrame.newColorMap[self.xy[0]][self.xy[1] - 1] = [self.colorfg, self.colorbg]

    def insertChar(self, c, fg=1, bg=0, frange=None, x=None, y=None, moveCursor = False, pushUndo=True, insertMode=False):
        """ insert character at current location, move cursor to the right (unless at the edge of canvas) """
        if pushUndo:    # push onto the clipboard stack
            self.undo.push()
        if x == None:
            x = self.xy[1]
            moveCursor = True
        if y == None:
            y = self.xy[0]
        if x < 1:
            return False
        if y < 0:
            return False
        if not insertMode:
            if frange: # frame range
                for fn in range(frange[0] - 1, frange[1]):
                    try:
                        self.mov.frames[fn].content[y][x - 1] = chr(c)
                        self.mov.frames[fn].newColorMap[y][x - 1] = [fg, bg]
                    except Exception as E:
                        self.notify(f"There was an internal error: {E}", pause=True)
                        self.notify(f"Frame: {fn}, x: {x}, y: {y}, fg: {fg}, bg: {bg}")
                        self.notify(f"Please save your work and restart Durdraw. Sorry for the inconvenience.")
                        break
                if x < self.mov.sizeX and moveCursor:
                    self.move_cursor_right()
            else:
                self.mov.currentFrame.content[y][x - 1] = chr(c)
                self.mov.currentFrame.newColorMap[y][x - 1] = [fg, bg]
                if x < self.mov.sizeX and moveCursor:
                    self.move_cursor_right()
        elif insertMode:
            if frange: # frame range
                for fn in range(frange[0] - 1, frange[1]):
                    try:
                        self.mov.frames[fn].content[y].insert(x - 1,  chr(c))
                        self.mov.frames[fn].content[y].pop()
                        self.mov.frames[fn].newColorMap[y].insert(x - 1, [fg, bg])
                        self.mov.frames[fn].newColorMap[y].pop()
                    except Exception as E:
                        self.notify(f"There was an internal error: {E}", pause=True)
                        self.notify(f"Frame: {fn}, x: {x}, y: {y}, fg: {fg}, bg: {bg}")
                        self.notify(f"Please save your work and restart Durdraw. Sorry for the inconvenience.")
                        break
                if x < self.mov.sizeX and moveCursor:
                    self.move_cursor_right()
            else:
                self.mov.currentFrame.content[y].insert(x - 1,  chr(c))
                self.mov.currentFrame.content[y].pop()
                self.mov.currentFrame.newColorMap[y].insert(x - 1, [fg, bg])
                self.mov.currentFrame.newColorMap[y].pop()
                if x < self.mov.sizeX and moveCursor:
                    self.move_cursor_right()

    def pickUpDrawingChar(self, col, line):
        # Sets the drawing chaaracter to the character under teh cusror.
        # esc-P
        self.appState.drawChar = self.mov.currentFrame.content[line][col]
        self.statusBar.drawCharPickerButton.label = self.appState.drawChar

    def eyeDrop(self, col, line):
        old_fg = self.colorfg
        old_bg = self.colorbg
        fg, bg = self.mov.currentFrame.newColorMap[line][col]
        fg, bg = self.mov.currentFrame.newColorMap[line][col]
        try:
            self.setFgColor(fg)
            self.setBgColor(bg)
        except:
            self.setFgColor(old_fg)
            self.setBgColor(old_bg)
        self.statusBar.colorPicker.handler.updateFgPicker()

    def clearCanvasPrompt(self):
        self.clearCanvas(prompting=True)

    def clearCanvas(self, prompting = False):
        clearing = True  # assume we are clearing unless we prompt and say "n"
        if prompting:
            self.stdscr.nodelay(0) # wait for input when calling getch
            self.clearStatusLine()
            self.promptPrint("Are you sure you want to clear the canvas? (Y/N) " )
            while prompting:
                time.sleep(0.01)
                c = self.stdscr.getch()
                if c == 121:   # 121 = y
                    clearing = True
                    prompting = False
                elif c == 110: # 110 = n
                    clearing = False
                    prompting = False
            self.clearStatusLine()
        if clearing:
            #self.undo.push() # so we can undo this operation
            self.opts = Options(width=self.appState.width, height=self.appState.height)   # re-initialize canvas size, fps, etc.
            self.mov = Movie(self.opts) # initialize a new movie
            self.setPlaybackRange(1, self.mov.frameCount)
            self.undo = UndoManager(self, appState = self.appState) # reset undo system
            self.appState.sauce = dursauce.SauceParser()    # empty sauce
            self.appState.curOpenFileName = None
            self.move_cursor_topleft()
            self.stdscr.clear()
            self.hardRefresh()

    def searchForStringPrompt(self):
        self.stdscr.nodelay(0) # wait for input when calling getch
        self.clearStatusLine()
        self.promptPrint("Enter string to search: ")
        if self.appState.playingHelpScreen:
            movie = self.appState.helpMov
        else:
            movie = self.mov
        curses.echo()
        search_string = self.stdscr.getstr().decode('utf-8')
        curses.noecho()

        search_result = movie.search_for_string(search_string)
        if search_result == False:
            self.notify("No results found.")
        else:
            line = search_result["line"]
            column = search_result["col"]
            frame_num = search_result["frame"]
            movie.gotoFrame(frame_num)
            self.move_cursor_to_line_and_column(line, column)
            self.stdscr.clear()
            self.hardRefresh()

        if self.playing:
            elf.stdscr.nodelay(1)


    def showCharInspector(self):
        line = self.xy[0]
        col = self.xy[1] - 1
        character = self.mov.currentFrame.content[line][col]
        fg = self.mov.currentFrame.newColorMap[line][col][0]
        bg = self.mov.currentFrame.newColorMap[line][col][1]
        charType = self.appState.charEncoding
        charName = unicodedata.name(character)
        if charType == "utf-8":
            charValue = "U+" + str(hex(ord(character)))[2:]    # aye chihuahua
        else:
            charValue = ord(character)  # ascii/cp437
        inspectorString = f"Fg: {fg}, Bg: {bg}, Char: {character}, {charType} value: {charValue}"
        try:
            ibmpc_value = str(ord(character.encode('cp437')))
            inspectorString = inspectorString + f", cp437 value: {ibmpc_value}"
        except:
            pass
        inspectorString = inspectorString + f", name: {charName}"
        self.notify(inspectorString, pause=True)

    def clickedChMap(self, mouseX, mouseY):
        # Find the character the user clicked, then set it
        # This isn't very wide-character friendly yet.
        char_offset = mouseX - self.chMap_offset
        char_number = int(char_offset / 3.1 + 1)    # lol, madness
        if self.appState.debug:
            self.notify(f"Clicked character area: {str([mouseX, mouseY])}, F{char_number}")
        chMapKey = f"f{char_number}"
        self.appState.drawChar = chr(self.chMap[chMapKey])

    def clickedInfoButton(self):
        realmaxY,realmaxX = self.realstdscr.getmaxyx() # test size
        if realmaxX < self.mov.sizeX + self.appState.sideInfo_minimum_width: # I'm not wide enough
            self.showFileInformation(notify=True)
        else:
            self.toggleShowFileInformation()
            #self.notify(f"realmaxX: {realmaxX}, self.mov.sizeX: {self.mov.sizeX}, self.appState.sideBar_minimum_width: {self.appState.sideBar_minimum_width}", pause=True)

    def toggleShowFileInformation(self):
        self.appState.viewModeShowInfo = not self.appState.viewModeShowInfo
        self.stdscr.clear()

    def toggleDebug(self):
        self.appState.debug = not self.appState.debug

    def toggleWideWrapping(self):
        #if self.appState.wrapWidth < 120:
        if self.appState.wrapWidth == 80:
            self.appState.wrapWidth = 900
        else:
            self.appState.wrapWidth = 80
        self.notify(f"Line wrapping for loading ANSIs set to: {self.appState.wrapWidth}")

    def toggleInjecting(self):
        self.appState.can_inject = not self.appState.can_inject

    def toggleIceColors(self):
        self.appState.iceColors = not self.appState.iceColors
        self.ansi.initColorPairs_cga()
        self.init_16_colors_misc()

    def showFileInformation(self, notify = False):
        fileInfoColumn = self.mov.sizeX + 2
        # wrap info lines
        # textwrap.wrap(text, width=70, **kwargs)
        fileInfoWidth = max(2, self.appState.realmaxX - fileInfoColumn)
        #infoStringList = textwrap.wrap(infoString, width=fileInfoWidth)

        # eventually show a pop-up window with editable sauce info
        fileName = self.appState.curOpenFileName
        author = self.appState.sauce.author
        title = self.appState.sauce.title
        group = self.appState.sauce.group
        date = self.appState.sauce.date
        year = self.appState.sauce.year
        month = self.appState.sauce.month
        day = self.appState.sauce.day
        comment = self.appState.sauce.comment
        sixteenc_year = self.appState.sixteenc_year
        sixteenc_pack = self.appState.sixteenc_pack
        colorMode = self.appState.colorMode

        infoString = ''
        infoStringList = []
        #self.stdscr.nodelay(0) # wait for input when calling getch

        if fileName:
            #infoStringList.append(f"File: {fileName}", width=fileInfoWidth)
            infoStringList += textwrap.wrap(f"File: {fileName}", width=fileInfoWidth, subsequent_indent='  ')

        if self.appState.fileShortPath:
            # extract folder name from full path
            folderName = self.appState.fileShortPath
            #infoStringList.append(f"Folder: {folderName}")
            infoStringList += textwrap.wrap(f"Location: {folderName}", width=fileInfoWidth, subsequent_indent='  ')

        if title:
            infoStringList += textwrap.wrap(f"Title: {title}", width=fileInfoWidth, subsequent_indent='  ')

        if comment:
            infoStringList += textwrap.wrap(f"Comment: {comment}", width=fileInfoWidth, subsequent_indent='  ')

        if author:
            infoStringList += textwrap.wrap(f"Artist: {author}", width=fileInfoWidth, subsequent_indent='  ')

        if group:
            infoStringList += textwrap.wrap(f"Group: {group}", width=fileInfoWidth, subsequent_indent='  ')

        if date:
            infoStringList += textwrap.wrap(f"Date: {year}/{month}/{day}", width=fileInfoWidth, subsequent_indent='  ')


        # 16c 
        if self.appState.sixteenc_browsing:
            infoStringList += textwrap.wrap(f"16c Pack: {sixteenc_pack}", width=fileInfoWidth, subsequent_indent='  ')
            infoStringList += textwrap.wrap(f"16c Year: {sixteenc_year}",width=fileInfoWidth, subsequent_indent='  ')

        infoStringList.append(f"Width: {self.mov.sizeX}")
        infoStringList.append(f"Height: {self.mov.sizeY}")

        infoStringList.append(f"Color mode: {colorMode}")
        if self.appState.fileColorMode:
            infoStringList.append(f"File color mode: {self.appState.fileColorMode}")
        infoStringList += textwrap.wrap(f"Playing: {self.playing} ", width=fileInfoWidth, subsequent_indent='  ')

        if len(infoStringList) > 0:
            infoString = '\n '.join(infoStringList)
            wideViwer = False


        if notify:
            notifyString = f"file: {fileName}, title: {title}, author: {author}, group: {group}, width: {self.mov.sizeX}, height: {self.mov.sizeY}"
            self.notify(notifyString, pause=True)
        elif self.appState.viewModeShowInfo:
            # check and see if the window is wide enough for a nice side sauce
            wideViewer = False
            realmaxY,realmaxX = self.realstdscr.getmaxyx()
            if realmaxX + self.appState.firstCol >= self.mov.sizeX + self.appState.sideInfo_minimum_width:
                wideViewer = True
            #fileInfoColumn = self.mov.sizeX + 2
            #fileInfoColumn = self.mov.sizeX + 4
            #fileInfoColumn = realmaxX - self.appState.sideBar_minimum_width - 1
            # show me the sauce
            fileInfoColor = self.appState.theme['promptColor']
            if wideViewer:
                # in a nice list on the right
                lineNum = 3
                for infoItem in infoStringList:
                    # truncate to prevent writing last end of line (and wrapping)
                    #maxLength = realmaxX - fileInfoColumn
                    #itemString = infoItem[maxLength:]
                    itemString = infoItem

                    self.addstr(lineNum, fileInfoColumn, itemString, fileInfoColor)
                    lineNum += 1
            else:
                self.addstr(self.realmaxY - 1, 0, infoString, curses.color_pair(fileInfoColor))

    def showTransformer(self):
        """ Let the user pick transformations: Bounce, Repeat, Reverse """
        self.clearStatusLine()
        prompting = True
        while prompting:
            self.promptPrint("[B]ounce, [R]epeat, or Re[v]erse?")
            c = self.stdscr.getch()
            if c in [98]:  # b - bounce |> -> |><|
                prompting = False
                self.transform_bounce()
            if c in [114]:  # r - repeat |> -> |>|>
                prompting = False
                self.transform_repeat()
            if c in [118]:  # v - reverse |> -> <|
                prompting = False
                self.transform_reverse()
            if c in [27]: # escape - cancel
                prompting = False

    def transform_bounce(self):
        """ |> -> |><| Clone all the frames in the range so they repeat once, reversing the 2nd half """
        self.undo.push()
        self.mov = bounce_plugin.transform_movie(self.mov)
        self.clearStatusLine()
        self.mov.nextFrame()
        self.mov.prevFrame()
        self.setPlaybackRange(1, self.mov.frameCount)
        #self.hardRefresh()

    def transform_repeat(self):
        """ |> -> |>|> Clone all the frames in the range so they repeat once """
        self.undo.push()
        self.mov = repeat_plugin.transform_movie(self.mov)
        self.clearStatusLine()
        self.mov.nextFrame()
        self.mov.prevFrame()
        self.setPlaybackRange(1, self.mov.frameCount)
        #self.hardRefresh()

    def transform_reverse(self):
        """ |> -> <| """
        self.undo.push()
        self.mov = reverse_plugin.transform_movie(self.mov)
        self.clearStatusLine()
        self.mov.nextFrame()
        self.mov.prevFrame()
        self.hardRefresh()

    def moveCurrentFrame(self):
        self.undo.push()
        prompting = True
        self.clearStatusLine()
        startPosition = self.mov.currentFrameNumber
        newPosition = self.mov.currentFrameNumber
        while prompting:
            time.sleep(0.01)
            self.promptPrint("Use left/right to move frame, press Enter when done or Esc to cancel. (%i/%i)" % (newPosition, self.mov.frameCount))
            c = self.stdscr.getch()
            if c in [98, curses.KEY_LEFT]:
                # move frame left one position (use pop and push)
                if newPosition == 1: # if at first
                    newPosition = self.mov.frameCount # go to end
                else:
                    newPosition -= 1
            elif c in [102, curses.KEY_RIGHT]:
                if newPosition == self.mov.frameCount: # if at last
                    newPosition = 1 # go back to beginning
                else:
                    newPosition += 1
            elif c in [13, curses.KEY_ENTER]: # enter - save  new position
                self.mov.moveFramePosition(startPosition, newPosition)
                self.mov.gotoFrame(newPosition)
                prompting = False
            elif c in [27]: # escape - cancel
                self.undo.undo()
                prompting = False

    def increaseFPS(self):
        if self.opts.framerate != 240: # max 240fps
            self.opts.framerate += 1

    def decreaseFPS(self):
        if self.opts.framerate != 1.0: # min 1fps
            self.opts.framerate -= 1

    def showScrollingHelpScreen(self):
        self.appState.drawBorders = False

        wasPlaying = self.playing   # push, to pop when we're done
        oldTopLine = self.appState.topLine  # dito
        oldFirstCol = self.appState.firstCol    # dito

        self.statusBar.colorPicker.hide()
        #if self.appState.colorMode == "16":
        #    self.statusBar.colorPicker_bg_16.hide()
        self.appState.sideBarShowing = False

        self.appState.topLine = 0
        self.appState.firstCol = 0
        self.playing = False
        self.stdscr.nodelay(1) # do not wait for input when calling getch
        last_time = time.perf_counter()
        self.cursorOff()
        self.playingHelpScreen = True
        self.appState.playingHelpScreen = True
        new_time = time.perf_counter()
        helpMov = self.appState.helpMov
        #if page == 1:
        #    self.appState.sleep_time = (1000.0 / self.appState.helpMovOpts.framerate) / 1000.0
        #elif page == 2:
        #    self.appState.sleep_time = (1000.0 / self.appState.helpMovOpts_2.framerate) / 1000.0
        self.appState.sleep_time = (1000.0 / self.appState.helpMovOpts.framerate) / 1000.0
        helpMov.gotoFrame(1)
        self.stdscr.clear()
        self.clearStatusLine()
        #self.promptPrint("* Press the any key (or click) to continue *")
        clickColor = self.appState.theme['clickColor']
        promptColor = self.appState.theme['promptColor']
        #self.addstr(self.statusBarLineNum - 1, 0, "You can use ALT or META instead of ESC. Everything this color is clickable", curses.color_pair(promptColor))
        #self.addstr(self.statusBarLineNum - 1, 51, "this color", curses.color_pair(clickColor) | curses.A_BOLD)
        #self.addstr(self.statusBarLineNum - 1, 65, "clickable", curses.color_pair(clickColor) | curses.A_BOLD)

        helpMov.search_and_replace(self, '{ver}', f"{self.appState.durVer}")
        helpMov.search_and_replace(self, '{colormode}', f"{self.appState.colorMode}")
        helpMov.search_and_replace(self, "{charmode}", f"{self.appState.charEncoding}")
        helpMov.search_and_replace(self, "{pyver}", f"{self.appState.pyVersion}")

        while self.playingHelpScreen:
            self.move(self.xy[0], self.xy[1])
            self.refresh()
            #self.addstr(self.statusBarLineNum + 1, 0, "Up/Down, Pgup/Pgdown, Home/End or Mouse Wheel to scroll. Enter or Esc to exit.", curses.color_pair(promptColor)) <- now done in self.refresh()
            #self.addstr(self.statusBarLineNum - 1, 51, "this color", curses.color_pair(clickColor) | curses.A_BOLD)
            mouseState = False
            c = self.stdscr.getch()
            if c == curses.KEY_MOUSE: # get some mouse input if available
                try:
                    _, mouseX, mouseY, _, mouseState = curses.getmouse()
                except:
                    pass

            if c in [curses.KEY_UP, ord('k')]:  # scroll up
                if self.appState.topLine > 0:
                    self.appState.topLine = self.appState.topLine - 1
            elif c in [curses.KEY_DOWN, ord('j')]:  # scroll down
                if self.appState.topLine + self.realmaxY < helpMov.sizeY:  # wtf?
                    self.appState.topLine += 1
            elif c in [339, curses.KEY_PPAGE, ord('u'), ord('b'), ord('<')]:  # page up, and vim keys
                self.appState.topLine = self.appState.topLine - self.realmaxY + 3
                if self.appState.topLine < 0:
                    self.appState.topLine = 0
            elif c in [338, curses.KEY_NPAGE, ord(' '), ord('d'), ord('f'), ord('>')]:  # page down, and vi keys
                self.appState.topLine += self.realmaxY - 3  # go down 25 lines or whatever
                if self.appState.topLine > helpMov.sizeY - self.realmaxY:
                    self.appState.topLine = helpMov.sizeY - self.realmaxY 
            elif c in [339, curses.KEY_HOME]:  # 339 = home
                self.appState.topLine = 0
            elif c in [338, curses.KEY_END]:   # 338 = end
                self.appState.topLine = helpMov.sizeY - self.realmaxY + 2
            elif c in [ord('/')]:
                self.searchForStringPrompt()
            #elif c != -1:   # -1 means no keys are pressed.
            #elif c == curses.KEY_ENTER:
            elif c in [10, 13, curses.KEY_ENTER, 27, ord('q')]:   # 27 == escape key
                self.playingHelpScreen = False
            else:
                if not self.appState.hasMouseScroll:
                    curses.BUTTON5_PRESSED = 0
                    curses.BUTTON4_PRESSED = 0
                try:
                    curses.BUTTON5_PRESSED
                except:
                    curses.BUTTON5_PRESSED = 0
                try:
                    curses.BUTTON4_PRESSED
                except:
                    curses.BUTTON4_PRESSED = 0
                if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                    if self.appState.topLine > 0:
                        self.appState.topLine = self.appState.topLine - 1
                elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                    if self.appState.topLine + self.realmaxY < helpMov.sizeY:  # wtf?
                        self.appState.topLine += 1

            new_time = time.perf_counter()
            frame_delay = helpMov.currentFrame.delay
            if frame_delay > 0:
                realDelayTime = frame_delay
            else:
                realDelayTime = self.appState.sleep_time
            if new_time >= (last_time + realDelayTime): # Time to update the frame? If so...
                last_time = new_time
                # draw animation
                if helpMov.currentFrameNumber == helpMov.frameCount:
                    helpMov.gotoFrame(1)
                else:
                    helpMov.nextFrame()
            else:
                time.sleep(0.008) # to keep from sucking up cpu
        if not wasPlaying:
            self.stdscr.nodelay(0) # back to wait for input when calling getch
        self.cursorOn()
        self.appState.playingHelpScreen = False
        self.appState.playingHelpScreen_2 = False
        self.playingHelpScreen = False
        self.stdscr.clear()
        # pop old state
        self.playing = wasPlaying
        self.appState.topLine = oldTopLine
        self.appState.firstCol = oldFirstCol
        self.appState.drawBorders = True

    def showAnimatedHelpScreen(self, page=1):
        self.appState.drawBorders = False
        wasPlaying = self.playing   # push, to pop when we're done
        oldTopLine = self.appState.topLine  # dito
        oldFirstCol = self.appState.firstCol    # dito
        self.appState.topLine = 0
        self.appState.firstCol = 0
        self.playing = False
        self.stdscr.nodelay(1) # do not wait for input when calling getch
        last_time = time.perf_counter()
        self.cursorOff()
        self.playingHelpScreen = True
        self.appState.playingHelpScreen = True
        if page == 2:
            self.appState.playingHelpScreen_2 = True
        else:
            self.appState.playingHelpScreen_2 = False
        new_time = time.perf_counter()
        if page == 2:
            helpMov = self.appState.helpMov_2
        else:
            helpMov = self.appState.helpMov
        if page == 1:
            self.appState.sleep_time = (1000.0 / self.appState.helpMovOpts.framerate) / 1000.0
        elif page == 2:
            self.appState.sleep_time = (1000.0 / self.appState.helpMovOpts_2.framerate) / 1000.0
        helpMov.gotoFrame(1)
        self.stdscr.clear()
        self.clearStatusLine()
        self.promptPrint("* Press the any key (or click) to continue *")
        clickColor = self.appState.theme['clickColor']
        promptColor = self.appState.theme['promptColor']
        self.addstr(self.statusBarLineNum - 1, 0, "You can use ALT or META instead of ESC. Everything this color is clickable", curses.color_pair(promptColor))
        self.addstr(self.statusBarLineNum - 1, 51, "this color", curses.color_pair(clickColor) | curses.A_BOLD)
        self.addstr(self.statusBarLineNum - 1, 65, "clickable", curses.color_pair(clickColor) | curses.A_BOLD)
        while self.playingHelpScreen:
            self.move(self.xy[0], self.xy[1])
            self.refresh()
            if page == 2:
                self.addstr(12, 51, f"{self.appState.durVer}", curses.color_pair(promptColor))
                self.addstr(13, 54, f"{self.appState.colorMode}", curses.color_pair(promptColor))
                self.addstr(14, 62, f"{self.appState.charEncoding}", curses.color_pair(promptColor))
            c = self.stdscr.getch()
            if c != -1:   # -1 means no keys are pressed.
                self.playingHelpScreen = False
            new_time = time.perf_counter()
            frame_delay = helpMov.currentFrame.delay
            if frame_delay > 0:
                realDelayTime = frame_delay
            else:
                realDelayTime = self.appState.sleep_time
            if new_time >= (last_time + realDelayTime): # Time to update the frame? If so...
                last_time = new_time
                # draw animation
                if helpMov.currentFrameNumber == helpMov.frameCount:
                    helpMov.gotoFrame(1)
                else:
                    helpMov.nextFrame()
            else:
                time.sleep(0.008) # to keep from sucking up cpu
        if not wasPlaying:
            self.stdscr.nodelay(0) # back to wait for input when calling getch
        self.cursorOn()
        self.appState.playingHelpScreen = False
        self.appState.playingHelpScreen_2 = False
        self.playingHelpScreen = False
        self.stdscr.clear()
        self.playing = wasPlaying
        self.appState.topLine = oldTopLine
        self.appState.firstCol = oldFirstCol
        self.appState.drawBorders = True


    def showDurViewHelp(self):
        helpLines = [
                "Up, k, mouse wheel - Scroll up",
                "Down, j, mouse wheel - Scroll down",
                "Left, h - Scroll left",
                "Right, l - Scroll right",
                "PgUp, u - Scroll up one page",
                "PgDown, d - Scroll down one page",
                "Home - Scroll to top",
                "End - Scroll to bottom",
                "+, = - Increase animation speed",
                "- - Decrease animation speed",
                "D - Download original file from 16colo.rs",
                "i - Show file information",
                "n, left mouse - Load next file",
                "p - Load previous file",
                "S - Show in Sixel high resolution",
                "v - Set VGA Terminal Colors",
                "Enter, Esc - Back to file list",
                "?, h, F1 - Help",
                "q - Exit Viewer"
            ]
        popup = self.popupNotification(pop_items = helpLines)

    def popupNotification(self, pop_items = ["Just a notification."]):
        width = len(max(pop_items, key=len))
        height = len(pop_items)
        realmaxY,realmaxX = self.realstdscr.getmaxyx()
        topLine = realmaxY - height
        #self.notify(f"topLine: {topLine}, realmaxY: {realmaxY}, height: {height}, width: {width}", pause=True)
        # draw top border
        for col in range(0, width + 1):
            self.addstr(topLine - 1, col, ".", curses.color_pair(self.appState.theme['borderColor']))
        self.addstr(topLine - 1, col + 1, " ", curses.color_pair(self.appState.theme['borderColor']))
        for line in range(0, height):
            self.addstr(topLine + line, 0, " " * width, curses.color_pair(self.appState.theme['menuItemColor']))
            self.addstr(topLine + line, 0, pop_items[line], curses.color_pair(self.appState.theme['menuItemColor']))
            self.addstr(topLine + line, width, ": ", curses.color_pair(self.appState.theme['borderColor']))
        self.stdscr.refresh()
        self.stdscr.nodelay(0) # wait for input when calling getch
        c = self.stdscr.getch()
        self.stdscr.nodelay(1) # do not wait for input when calling getch
        self.clearStatusLine()
        self.stdscr.clear()

    def justPass(self):
        """ Dummy callback for menu item repurposing """
        pass

    def showViewerHelp(self):
        """ Show the help screen for the player/viewer mode """
        #helpString = "Up/down Pgup/Pgdown Home/end - Scroll, i - File Info. -/+ - Speed. q - Exit Viewer"
        #self.notify(helpString, pause=True)
        self.showDurViewHelp()
        self.cursorOff()

    def showSixelPreview(self):
        # Relies on internal sixel preview menu plugin
        self.statusBar.menus["Menu"].items['Sixel Preview']['on_click']()
        self.stdscr.clear()
        self.hardRefresh()

    def downloadFileFromURL(self, url):
        if url == None: # Probably not a 16c/remote file loaded.
            self.notify("Not a remote file. Nothing to download.")
            return False
        filename = os.path.basename(urllib.parse.urlparse(url).path)

        self.promptPrint(f"Download filename [{filename}]: ")
        self.stdscr.nodelay(0) # wait for input when calling getch
        curses.echo()
        new_filename = str(self.stdscr.getstr().decode('utf-8'))
        curses.noecho()
        self.stdscr.nodelay(1) # dont wait for input when calling getch
        if new_filename.replace(' ', '') != '':
            filename = new_filename

        if os.path.exists(filename):
            self.promptPrint(f"{filename}: File already exists. Overwrite? ")
            prompting = True
            while prompting:
                c = self.stdscr.getch()
                time.sleep(0.01)
                if c in [121, 89]: # y or Y
                    prompting = False
                if c in [110, 78]: # n or N
                    prompting = False
                    self.notify("Canceled. File not saved.")
                    return False

        #urllib.request.urlretrieve(url, filename)
        #req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        req = urllib.request.Request(url)


        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                # Optional: Explicitly check for HTTP 200 OK (handles 204 No Content, etc.)
                if response.status != 200:
                    raise urllib.error.HTTPError(
                        url, response.status, "Unexpected status code", response.headers, None
                    )

                with open(filename, "wb") as out_file:
                    shutil.copyfileobj(response, out_file)

            # Optional: Verify the file actually exists and isn't 0 bytes
            if os.path.exists(filename) and os.path.getsize(filename) > 0:
                self.notify(f"Success: Downloaded '{filename}' ({os.path.getsize(filename)} bytes).")
            else:
                self.notify(f"Warning: '{filename}' was created, but it is empty.")

        except urllib.error.HTTPError as e:
            # Server responded with an error code (e.g., 404 Not Found, 403 Forbidden)
            self.notify(f"Download failed: Server returned HTTP {e.code} ({e.reason}).")

        except urllib.error.URLError as e:
            # Network-level failure (e.g., no internet, invalid domain, connection timeout)
            self.notify(f"Download failed: Could not reach server ({e.reason}).")

        except OSError as e:
            # Local disk issue (e.g., permission denied, disk full)
            self.notify(f"Download failed: Could not save file locally ({e}).")

    def apply_neofetch_keys(self):
        """ Called by the user at Runtime to search/replace inside the app. """
        neofetch = self.appState.isAppAvail("neofetch")
        if neofetch:
            self.undo.push()
            self.appState.fetchData = neofetcher.run()    # populate fetchData with NeoFetch data ...
            self.replace_neofetch_keys()        # ... so this can work.
            self.refresh()
        else:
            self.notify("Neofetch not found in path. Please install it and try again.")
            return False

    def replace_neofetch_keys(self):
        """ Find all the Neofetch {keys} in the drawing, and replace them with
            Neofetch populated data """
        for key in neofetcher.neo_keys:
            dur_key = '{' + key + '}'
            self.mov.search_and_replace(self, dur_key, self.appState.fetchData[key])

    def requestViewerFileChange(self, direction):
        if not self.appState.play_queue or self.appState.play_queue_position is None:
            return False
        next_position = self.appState.play_queue_position + direction
        if next_position < 0 or next_position >= len(self.appState.play_queue):
            return False
        self.appState.play_queue_direction = direction
        self.playing = False
        self.appState.topLine = 0
        self.appState.firstCol = 0
        return True

    def getCurrentViewerFilePath(self):
        if self.appState.play_queue and self.appState.play_queue_position is not None:
            queue_item = self.appState.play_queue[self.appState.play_queue_position]
            if self.isSixteenColorsQueueItem(queue_item):
                return None
            return os.path.abspath(os.path.expanduser(queue_item))

        filename = self.appState.curOpenFileName
        if not filename:
            return None
        if os.path.isabs(filename):
            return os.path.abspath(os.path.expanduser(filename))

        working_directory = getattr(self.appState, "workingLoadDirectory", None)
        if working_directory:
            candidate = os.path.join(working_directory, filename)
            if os.path.exists(candidate):
                return os.path.abspath(os.path.expanduser(candidate))

        return os.path.abspath(os.path.expanduser(filename))

    def logViewerFileClassification(self, classification):
        file_path = self.getCurrentViewerFilePath()
        if file_path is None:
            return False
        self.log.warning(f"{classification}: {file_path}")
        return True

    def isSixteenColorsQueueItem(self, item):
        return isinstance(item, tuple) and len(item) == 3 and item[0] == "16colo.rs"

    def handlePlayOnlyModeInput(self, c):
        mouseState = False
        if c == curses.KEY_MOUSE: # to support mouse wheel scrolling
            try:
                _, mouseX, mouseY, _, mouseState = curses.getmouse()
            except:
                pass
            realmaxY,realmaxX = self.realstdscr.getmaxyx()

            if mouseState == curses.BUTTON1_CLICKED:
                self.requestViewerFileChange(1)
                #self.showFileInformation()

            elif mouseState == curses.BUTTON1_DOUBLE_CLICKED:
            # It's as if we'd pressed enter to exit the viewer mode.
                self.playing = False
                self.appState.topLine = 0

            if not self.appState.hasMouseScroll:
                curses.BUTTON5_PRESSED = 0
                curses.BUTTON4_PRESSED = 0
            try:
                curses.BUTTON5_PRESSED
            except:
                curses.BUTTON5_PRESSED = 0
            try:
                curses.BUTTON4_PRESSED
            except:
                curses.BUTTON4_PRESSED = 0
            if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                if self.appState.topLine > 0:
                    self.appState.topLine = self.appState.topLine - 1
            elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                if self.appState.topLine + self.realmaxY < self.mov.sizeY:  # wtf?
                    self.appState.topLine += 1

        elif c in [339, curses.KEY_PPAGE, ord('u'), ord('b')]:  # page up, and vim keys
            self.appState.topLine = self.appState.topLine - self.realmaxY + 3
            if self.appState.topLine < 0:
                self.appState.topLine = 0
        elif c in [338, curses.KEY_NPAGE, ord(' '), ord('d'), ord('f')]:  # page down, and vi keys
            if self.mov.sizeY > self.realmaxY - 3:  # if the ansi is larger than a page...
                self.appState.topLine += self.realmaxY - 3  # go down 25 lines or whatever
                if self.appState.topLine > self.mov.sizeY - self.realmaxY:
                    self.appState.topLine = self.mov.sizeY - self.realmaxY 
                    # prevent a ghost image on any blank lines at the bottom:
                    #self.stdscr.clear()
                    #self.refresh()
        elif c in [339, curses.KEY_HOME]:  # 339 = home
            self.appState.topLine = 0
        elif c in [338, curses.KEY_END]:   # 338 = end
            self.appState.topLine = self.mov.sizeY - self.realmaxY + 2
        elif c in [curses.KEY_LEFT, ord('h')]:      # left - scroll left
            self.scroll_viewer_left()
        elif c in [curses.KEY_RIGHT, ord('l')]:      # right - scroll right
            self.scroll_viewer_right()
        elif c in [ord('n')]:
            self.requestViewerFileChange(1)
        elif c in [ord('p')]:
            self.requestViewerFileChange(-1)
        elif c in [ord('1')]:
            self.logViewerFileClassification("good")
        elif c in [ord('0')]:
            self.logViewerFileClassification("flagged")
        elif c in [ord('v')]:      # v - enable VGA colors
            self.enableTrueVGAColors()
        #elif c in [ord('H')]:  # H = scroll all the way left (like home in editor)
        #    self.xy[1]
        #elif c in [ord('L')]:  # L = scroll all the way right (like end in editor)
        #    self.xy[1] = self.mov.sizeX
        if c in [61, 43]: # = and + - fps up
            self.increaseFPS()
            self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
        elif c in [45]: # - (minus) - fps down
            self.decreaseFPS()
            self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0

        if c in [ord('q'), ord('Q')]:
            self.playing = False
            self.appState.topLine = 0
            if not self.appState.editorRunning:
                self.verySafeQuit()

        elif c in [27, 10, 13, curses.KEY_ENTER]:   # 27 = esc, 10 = LF, 13 = CR
            self.playing = False
            self.appState.topLine = 0

        elif c in [ord('?')]:
            self.showViewerHelp()

        elif c in [ord('i'), ord('I')]:
            # toggle showing info. True/false swap:
            self.appState.viewModeShowInfo = not self.appState.viewModeShowInfo 

            if self.appState.viewModeShowInfo:
                self.showFileInformation()
            else:
                self.stdscr.clear()
                self.hardRefresh()
            self.refresh()

            #self.showFileInformation()

        elif c in [ord('S')]:
            self.showSixelPreview()

        elif c in [ord('D')]:
            self.downloadFileFromURL(self.appState.remote_url)

        elif c in [curses.KEY_DOWN, ord('j')]:
            if self.appState.topLine + self.realmaxY < self.mov.sizeY:  # wtf?
                self.appState.topLine += 1
        elif c in [curses.KEY_UP, ord('k')]:
            if self.appState.topLine > 0:
                self.appState.topLine = self.appState.topLine - 1
        elif c == 12:               # ctrl-l - harder refresh
            self.stdscr.clear()
            self.hardRefresh()
            c = None

    def startPlaying(self, mov=None, opts=None):
        """ Start playing the animation - start a "game" style loop, make FPS
            by drawing if current time == greater than a delta plus the time
            the last frame was drawn.
        """
        self.statusBar.mouseBar.hide()
        self.clearStatusLine()
        #self.refresh()
        tempMovie = None
        tempOpts = None
        if mov != None: # playing a movie other than the main or help file
            tempMovie = self.mov
            self.mov = mov
        if opts != None:
            tempOpts = self.opts
            self.opts = opts

        self.commandMode = False
        oldTopLine = self.appState.topLine
        oldFirstCol = self.appState.firstCol
        cursorMode = self.appState.cursorMode
        if not self.statusBar.toolButton.hidden:
            self.statusBar.toolButton.draw()
            self.statusBar.toolButton.hide()
        if not self.statusBar.animButton.hidden:
            self.statusBar.animButton.draw()
            self.statusBar.animButton.hide()
        self.playing = True
        self.stdscr.nodelay(1) # do not wait for input when calling getch
        last_time = time.perf_counter()
        #self.statusBar.drawCharPickerButton.hide()
        if self.appState.playOnlyMode:
            self.statusBar.colorPicker.hide()
            #self.statusBar.colorPicker_bg_16.hide()
            self.appState.sideBarShowing = False
            self.statusBar.hide()
            self.statusBar.mouseBar.hide()
            self.setWindowTitle(self.appState.curOpenFileName)
        else:
            self.drawStatusBar()
        self.metaKey = 0
        if self.appState.playOnlyMode: 
            self.appState.drawBorders = False
            self.cursorOff()
        if not self.appState.playOnlyMode:
            # mode, show extra stuff.
            self.drawStatusBar()
        playedTimes = 1
        new_time = time.perf_counter()
        # see how many milliseconds we have to sleep for
        # then divide by 1000.0 since time.sleep() uses seconds
        self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
        self.mov.gotoFrame(self.appState.playbackRange[0])
        mouseX, mouseY = 0, 0
        while self.playing:
            # catch keyboard input - to change framerate or stop pnlaying animation
            # get keyboard input, returns -1 if none available
            self.move(self.xy[0], self.xy[1])
            # Here refreshScreen=False because we will self.stdscr.refresh() below, after drawing the status bar (to avoid flicker)
            self.refresh(refreshScreen=False)
            if self.appState.viewModeShowInfo: 
                self.showFileInformation()
            if not self.appState.playOnlyMode:
                self.drawStatusBar()
                self.move(self.xy[0], self.xy[1] - 1)   # reposition cursor
            c = self.stdscr.getch()

            # handle resize
            resized = False
            realmaxY,realmaxX = self.realstdscr.getmaxyx()
            if self.appState.realmaxY != realmaxY:
                resized = True
                self.appState.realmaxY = realmaxY
            if self.appState.realmaxX != realmaxX:
                resized = True
                self.appState.realmaxX = realmaxX
            if resized:
                pass
                #self.notify("Debug: resized")
                #self.appState.topLine = 0
                #self.appState.firstCol = 0

            #debugstring = f"self.appState.realmaxY: {self.appState.realmaxY}, self.appState.realmaxX: {self.appState.realmaxX}, topLine: {self.appState.topLine}, firstCol: {self.appState.firstCol}"
            #self.addstr(self.statusBarLineNum - 1, 0, debugstring)
            self.stdscr.refresh()

            if c == 27:
                if self.appState.durview_running and self.appState.playOnlyMode:
                    # This block captures Esc before the "UI for Play Only mode"
                    # part below, so I'm putting this here.
                    self.playing = False
                    self.appState.topLine = 0
                    return True
                self.metaKey = 1
                self.pressingButton = False
                if self.pushingToClip:
                    self.pushingToClip = False
                self.disableMouseReporting()
                self.commandMode = True
                c = self.stdscr.getch() # normal esc

                # Clear out any canvas state as needed for command mode. For example...
                # If we think the mouse button is pressed.. stop thinking that.
                # In other words, un-stick the mouse button in case it's stuck:
            if self.metaKey == 1 and not self.appState.playOnlyMode and c != curses.ERR:   # esc
                self.pressingButton = False
                if self.pushingToClip:
                    self.pushingToClip = False
                if c == ord('['):
                    # mrxvt can prefix Alt-arrows with '['. Keep Alt-[ on an
                    # empty read and put a queued Esc or palette key back.
                    following = self.stdscr.getch()
                    if following == 27 or curses.KEY_F1 <= following <= curses.KEY_F10:
                        curses.ungetch(following)
                    elif following != curses.ERR:
                        c = following
                if c in [61, 43]: # esc-= and esc-+ - fps up
                    self.increaseFPS()
                    self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
                elif c in [45]: # esc-- (alt minus) - fps down
                    self.decreaseFPS()
                    self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
                elif c in [curses.KEY_LEFT]:      # alt-left - prev bg color (in 16)
                    if self.appState.colorMode == "16":
                        self.prevBgColor()
                    elif self.appState.colorMode == "256":
                        self.prevFgColor()
                        #self.statusBar.colorPicker.handler.move_down_256()
                    c = None 
                elif c in [curses.KEY_RIGHT]:     # alt-right - next bg color
                    if self.appState.colorMode == "16":
                        self.nextBgColor()
                    elif self.appState.colorMode == "256":
                        self.nextFgColor()
                        #self.statusBar.colorPicker.handler.move_down_256()
                    c = None 
                elif c in [curses.KEY_DOWN, "\x1b\x1b\x5b\x42"]:      # alt-down - prev fg color
                    if self.appState.colorMode == "16":
                        self.prevFgColor()
                    elif self.appState.colorMode == "256":
                        self.statusBar.colorPicker.handler.move_down_256()
                    c = None 
                elif c == curses.KEY_UP:     # alt-up - next fg color
                    if self.appState.colorMode == "16":
                        self.nextFgColor()
                    elif self.appState.colorMode == "256":
                        self.statusBar.colorPicker.handler.move_up_256()
                    c = None 
                elif c in (ord('['), curses.KEY_PPAGE):  # Alt-[ or Alt-PgUp
                    self.prevCharSet()
                elif c == 93 or c == 338:   # alt-] (93) or aplt-pagdown next character set
                    self.nextCharSet()
                elif c == 83:       # alt-S - pick a character set
                    self.showCharSetPicker()
                    self.stdscr.nodelay(1) # do not wait for input when calling getch
                elif c == 46:       # alt-. - insert column
                    self.addCol(frange=self.appState.playbackRange)
                elif c == 44:      # alt-, - erase/pop current column
                    self.delCol(frange=self.appState.playbackRange)
                elif c == 39:      # alt-' - insert line
                    self.addLine(frange=self.appState.playbackRange)
                elif c == 59:        # alt-; - erase line
                    self.delLine(frange=self.appState.playbackRange)
                elif c == 105:      # alt-i - File/Canvas Information
                    self.clickedInfoButton()
                #elif c == 109 or c == 102:    # alt-m or alt-f - load menu
                elif c == ord('f'):    # alt-f - open file menu
                    self.commandMode = False
                    self.playing = False
                    self.openMenu("File")
                elif c == ord('e'):    # alt-f - open edit menu
                    self.commandMode = False
                    self.playing = False
                    self.openMenu("Edit")
                elif c == ord('a'):    # alt-a - Animation menu
                    self.commandMode = False
                    self.playing = False
                    self.openMenu("Anim")
                elif c == ord('m'):    # alt-m - Mouse Menu
                    self.commandMode = False
                    self.playing = False
                    self.openMenu("Mouse Tools")
                elif c == 99:     # alt-c - color picker
                    self.commandMode = False
                    self.selectColorPicker()
                elif c == ord(' '):     # alt-space - insert drawing character
                    drawChar = self.appState.drawChar
                    x_param = self.xy[1]
                    y_param = self.xy[0]
                    self.insertChar(ord(drawChar), fg=self.colorfg, bg=self.colorbg, x=x_param, y=y_param, moveCursor=True, pushUndo=True, frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                elif c == 122:  # alt-z = undo
                    self.clickedUndo()
                elif c == 114:  # alt-r = redo
                    self.clickedRedo()
                elif c == 82:   # alt-R = set playback range
                    self.getPlaybackRange()
                elif c in [112]: # alt-p - stop playing
                    self.stopPlaying()
                elif c == 111:                # alt-o - open
                    self.stopPlaying()
                    self.openFromMenu()     # as if we clicked menu->open
                elif c in [104, 63]:                # alt-h - help
                    self.showHelp()
                    c = None
                elif c == 113:                 # alt-q - quit
                    if self.appState.durview_running:
                        self.stopPlaying()
                        self.appState.editorRunning = False
                        return
                    else:
                        self.safeQuit()
                        self.stdscr.nodelay(1)
                        c = None
                elif c in [ord('1')]:    # esc-1 copy of F1 - insert extended character
                    self.insertChar(self.chMap['f1'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('2')]:    # esc-2 copy of F2 - insert extended character
                    self.insertChar(self.chMap['f2'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('3')]:    # F3 - insert extended character
                    self.insertChar(self.chMap['f3'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('4')]:    # F4 - insert extended character
                    self.insertChar(self.chMap['f4'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('5')]:    # F5 - insert extended character
                    self.insertChar(self.chMap['f5'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('6')]:    # F6 - insert extended character
                    self.insertChar(self.chMap['f6'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('7')]:    # F7 - insert extended character
                    self.insertChar(self.chMap['f7'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('8')]:    # F8 - insert extended character
                    self.insertChar(self.chMap['f8'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('9')]:    # F9 - insert extended character
                    self.insertChar(self.chMap['f9'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                elif c in [ord('0')]:    # F10 - insert extended character
                    self.insertChar(self.chMap['f10'], fg=self.colorfg, bg=self.colorbg,
                            frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                    c = None
                    self.hardRefresh()
                else:
                    if self.appState.debug:
                        self.notify("keystroke: %d" % c) # alt-unknown
                self.commandMode = 0
                self.metaKey = 0
                c = None 
            elif c != -1:   # -1 means no keys are pressed.
                #if self.appState.cursorMode in ["Draw", "Paint", "ABrush"]:
                #    self.enableMouseReporting()
                # up or down to change framerate, otherwise stop playing
                #if self.appState.durview_running:   # Extra UI for DurView
                #    if c in [ord('e')]:     # e - open file in editor
                #        self.openEditorFromDurview()
                #        c = None
                if self.appState.playOnlyMode:  # UI for Play-only mode
                    self.handlePlayOnlyModeInput(c)
                else:
                    if c == curses.KEY_MOUSE: # Remember, we are playing here
                        try:
                            _, mouseX, mouseY, _, mouseState = curses.getmouse()
                        except:
                            pass
                        realmaxY,realmaxX = self.realstdscr.getmaxyx()

                        if mouseY == self.appState.ui_zones["fpsBar"][0] and \
                                mouseX in range(self.appState.ui_zones["fpsBar"][1], self.appState.ui_zones["fpsBar"][1] + 7):
                            if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                                self.increaseFPS()
                                # calculate new delta
                                self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
                            elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                                self.decreaseFPS()
                                self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0



                        if not self.appState.hasMouseScroll:
                            curses.BUTTON5_PRESSED = 0
                            curses.BUTTON4_PRESSED = 0
                        try:
                            curses.BUTTON5_PRESSED
                        except:
                            curses.BUTTON5_PRESSED = 0
                        try:
                            curses.BUTTON4_PRESSED
                        except:
                            curses.BUTTON4_PRESSED = 0
                        # did mouse stuff in the canvas.
                        if mouseY + self.appState.topLine < self.mov.sizeY and mouseX + self.appState.firstCol < self.mov.sizeX and mouseY < self.statusBarLineNum:
                            if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                                self.move_cursor_up()
                            elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                                self.move_cursor_down()
                                
                            if mouseState & curses.BUTTON1_PRESSED:
                                self.stdscr.nodelay(0) # block input when calling getch
                                self.enableMouseReporting()
                                self.pressingButton = True
                            else:
                                if self.pressingButton:
                                    self.stdscr.nodelay(1) # do not block input when calling getch
                                    self.disableMouseReporting()
                                    self.pressingButton = False
                                    if self.pushingToClip:
                                        self.pushingToClip = False
                                    #if self.appState.cursorMode != "Draw":
                                    self.disableMouseReporting()
                                    self.hardRefresh()
                                    curses.mousemask(1)
                                    curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
                        if self.pressingButton or mouseState == curses.BUTTON1_CLICKED or mouseState & curses.BUTTON1_PRESSED:    # self.playing == True
                            self.gui.got_click("Click", mouseX, mouseY)
                            if mouseY < self.mov.sizeY and mouseX < self.mov.sizeX \
                                and mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum:
                                # we clicked in edit area, so move the cursor
                                self.xy[1] = mouseX + 1 # set cursor position
                                self.xy[0] = mouseY + self.appState.topLine
                            elif mouseX < realmaxX and mouseY in [self.statusBarLineNum, self.statusBarLineNum+1]:   # we clicked on the status bar while playing.
                                if mouseY == self.statusBarLineNum: # clicked upper bar
                                    offset = self.line_1_offset # line 1 of the status bar 
                                    tOffset = self.transportOffset
                                    if not self.appState.narrowWindow:
                                        if mouseX in [tOffset+2, tOffset+3]:  # clicked pause button
                                            self.clickHighlight(tOffset+2, "||")
                                            self.stopPlaying()
                                        elif mouseX == 22 + offset:    # clicked FPS down
                                            self.clickHighlight(22 + offset, "<")
                                            self.decreaseFPS()
                                            self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
                                        elif mouseX == 26 + offset:    # clicked FPS up
                                            self.clickHighlight(26 + offset, ">")
                                            self.increaseFPS()
                                            self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0
                                elif mouseY == self.statusBarLineNum+1:    # clicked bottom bar
                                    if not self.appState.narrowWindow:
                                        if mouseX in range(4,20): 
                                            fg = mouseX - 3  
                                            self.setFgColor(fg)
                                        elif mouseX in range(25,33):    
                                            bg = mouseX - 24
                                            self.setBgColor(bg)
                                        elif mouseX == self.chMap_offset + len(self.chMapString):  # clicked next character set
                                            self.clickHighlight(self.chMap_offset + len(self.chMapString), ">", bar='bottom')
                                            self.nextCharSet()
                                        elif mouseX == self.chMap_offset - 1:  # clicked previous character set
                                            self.clickHighlight(self.chMap_offset - 1, "<", bar='bottom')
                                            self.prevCharSet()
                                    if self.appState.debug:
                                        self.notify("bottom bar. " + str([mouseX, mouseY]))
                                elif self.appState.debug:
                                    self.notify("clicked. " + str([mouseX, mouseY]))

                    elif c == curses.KEY_LEFT:      # left - move cursor right a character
                        self.move_cursor_left()
                    elif c == curses.KEY_RIGHT:     # right - move cursor right
                        self.move_cursor_right()
                    elif c == curses.KEY_UP:    # up - move cursor up
                        self.move_cursor_up()
                    elif c == curses.KEY_DOWN:  # down - move curosr down
                        self.move_cursor_down()
                    elif c in [339, curses.KEY_PPAGE]:  # page up
                        self.move_cursor_pgup()
                    elif c in [338, curses.KEY_NPAGE]:  # page down
                        self.move_cursor_pgdown()
                    elif c in [339, curses.KEY_HOME]:  # 339 = home
                        self.xy[1] = 1
                    elif c in [338, curses.KEY_END]:   # 338 = end
                        self.xy[1] = self.mov.sizeX
                    elif c in [331, curses.KEY_IC]:    # 331 = Insert
                        self.toggleInsertMode()
                    elif c in [10, 13, curses.KEY_ENTER]:               # enter (10 if we
                        self.move_cursor_enter()
                        # don't do curses.nonl())
                    elif c in [263, 127]:              # backspace
                        self.backspace()
                    elif c in [9, 353]:     # 9 = tab, 353 = shift-tab
                        #if self.appState.colorMode == "256":
                        #    self.statusBar.colorPickerButton.on_click()
                        self.statusBar.colorPickerButton.on_click()
                        self.cursorOn()
                    elif c in [330]:              # delete
                        self.deleteKeyPop(frange=self.appState.playbackRange)
                    elif c in [383]:              # shift-delete - delete from opposite direction
                        self.reverseDelete(frange=self.appState.playbackRange)
                    elif c in [1, curses.KEY_HOME]:     # ctrl-a or home
                        self.xy[1] = 1
                    elif c in [5, curses.KEY_END]:      # ctrl-e or end
                        self.xy[1] = self.mov.sizeX
                    elif c in [curses.KEY_F1]:    # F1 - insert extended character
                        self.insertChar(self.chMap['f1'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F2]:    # F2 - insert extended character
                        self.insertChar(self.chMap['f2'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F3]:    # F3 - insert extended character
                        self.insertChar(self.chMap['f3'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F4]:    # F4 - insert extended character
                        self.insertChar(self.chMap['f4'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F5]:    # F5 - insert extended character
                        self.insertChar(self.chMap['f5'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F6]:    # F6 - insert extended character
                        self.insertChar(self.chMap['f6'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F7]:    # F7 - insert extended character
                        self.insertChar(self.chMap['f7'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F8]:    # F8 - insert extended character
                        self.insertChar(self.chMap['f8'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F9]:    # F9 - insert extended character
                        self.insertChar(self.chMap['f9'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c in [curses.KEY_F10]:    # F10 - insert extended character
                        self.insertChar(self.chMap['f10'], fg=self.colorfg, bg=self.colorbg,
                                frange=self.appState.playbackRange, insertMode=self.appState.insertMode)
                        c = None
                    elif c != None and c <= 128 and c >= 32:      # normal printable character
                        self.insertChar(c, fg=self.colorfg, bg=self.colorbg, frange=self.appState.playbackRange, insertMode=self.appState.insertMode)

            shouldDraw = False
            while True:
                if self.appState.playOnlyMode:
                    self.handlePlayOnlyModeInput(self.stdscr.getch())

                new_time = time.perf_counter()
                frame_delay = self.mov.currentFrame.delay
                if frame_delay > 0:
                    realDelayTime = frame_delay
                else:
                    realDelayTime = self.appState.sleep_time  # self.appState.sleep_time == (1000.0 / self.opts.framerate) / 1000.0
                time.sleep(0.009) # to keep from sucking up cpu

                if new_time >= (last_time + realDelayTime): # Time to update the frame? If so...
                    shouldDraw = True
                    break
                if not self.appState.playOnlyMode:
                    break
                if not self.playing:
                    break

            if shouldDraw:
                last_time = new_time
                # draw animation
                if not self.appState.playOnlyMode:
                    if self.mov.currentFrameNumber == self.appState.playbackRange[1]:
                        self.mov.gotoFrame(self.appState.playbackRange[0])
                    else:
                        self.mov.nextFrame()
                else:
                    self.mov.nextFrame()
                if not self.appState.playOnlyMode: # if we're not in play-only
                    # mode, show extra stuff.
                    self.drawStatusBar()
                else:
                    if self.appState.playNumberOfTimes > 0:   # if we're playing x times
                        if self.mov.currentFrameNumber == self.mov.frameCount:
                            # and on the last frame
                            if playedTimes < self.appState.playNumberOfTimes:
                                playedTimes += 1
                            else:   # we've played the desired number of times.
                                self.playing = False


        if tempMovie != None:   # Need to switch back to main movie
            self.mov = tempMovie
        if tempOpts != None:
            self.opts = tempOpts

        self.appState.topLine = oldTopLine
        self.appState.firstCol = oldFirstCol
        self.stdscr.nodelay(0) # back to wait for input when calling getch
        self.cursorOn()

    def stopPlaying(self):
        self.playing = False
        self.statusBar.toolButton.show()
        self.statusBar.animButton.show()
        if self.appState.cursorMode == "Draw" or self.appState.cursorMode == "Paint" \
                or self.appState.cursorMode == "ABrush":
            self.statusBar.drawCharPickerButton.show()
            self.enableMouseReporting()

    def genCharSet(self, firstChar):   # firstChar is a unicode number
        newSet = {}
        newChar = firstChar
        for x in range(1,11):   # 1-10
            keyStr = 'f%i' % x
            newSet.update({keyStr:newChar})
            newChar += 1
        return newSet
            
    
    def initCharSet(self): # we can have nextCharSet and PrevCharSet to switch between chars in set
        # Can also add encoding= paramater for different encodings, eg: ascii, utf-8, etc.
        self.charMapNumber = 0
        if self.appState.characterSet == "Durdraw Default":
            self.fullCharMap = [ \
                # All of our unicode templates live here. Blank template:
                #{'f1':, 'f2':, 'f3':, 'f4':, 'f5':, 'f6':, 'f7':, 'f8':, 'f9':, 'f10':},

                # block characters
                {'f1':9617, 'f2':9618, 'f3':9619, 'f4':9608, 'f5':9600, 'f6':9604, 'f7':9612, 'f8':9616, 'f9':9632, 'f10':183 },    # ibm-pc looking block characters (but unicode instead of ascii)
                {'f1':9601, 'f2':9602, 'f3':9603, 'f4':9604, 'f5':9605, 'f6':9606, 'f7': 9607, 'f8':9608, 'f9'     :9600, 'f10':0x2594 },   # more block elements - mostly bottom half fills
                {'f1':0x2588, 'f2':0x2589, 'f3':0x258A, 'f4':0x258B, 'f5':0x258C, 'f6':0x258D, 'f7':0x258E, 'f8':0x258F, 'f9':0x2590, 'f10':0x2595},    # partial left and right fills

                # geometric shapes
                #{'f1':0x25dc, 'f2':0x25dd, 'f3':0x25de, 'f4':0x25df, 'f5':0x25e0, 'f6':0x25e1, 'f7':0x25e2, 'f8':0x25e3, 'f9':0x25e4, 'f10':0x25e5},    # little curves and triangles
                {'f1':0x25e2, 'f2':0x25e3, 'f3':0x25e5, 'f4':0x25e4, 'f5':0x25c4, 'f6':0x25ba, 'f7':0x25b2, 'f8':0x25bc, 'f9':0x25c0, 'f10':0x25b6 },    # little curves and triangles
                #{'f1':'🮜', 'f2':'🮝', 'f3':'🮞', 'f4':'🮟', 'f5':0x25c4, 'f6':0x25ba, 'f7':0x25b2, 'f8':0x25bc, 'f9':0x25c0, 'f10':0x25b6 },    # little curves and triangles

                # terminal graphic characters
                {'f1':9622, 'f2':9623, 'f3':9624, 'f4':9625, 'f5':9626, 'f6':9627, 'f7':9628, 'f8':9629, 'f9':9630, 'f10':9631 },   # terminal graphic characters
                #{'f1':0x1FB9C, 'f2':0x1FB9D, 'f3':0x1FB9F, 'f4':0x1FB9E, 'f5':0x1FB9A, 'f6':0x1FB9B, 'f7':0x1FB65, 'f8':0x1FB5A, 'f9':0x1FB4B, 'f10':0x1FB40},  # legacy computing smooth terminal mosaic characters - newer versions of unicode Triangles and shit.. not sure why it isn't working
                #{'f1':9581, 'f2':9582, 'f3':9583, 'f4':9584, 'f5':9585, 'f6':9586, 'f7':9587, 'f8':9472, 'f9':9474, 'f10':9532 },   # character cell arcs, aka curved pipes
                {'f1':9581, 'f2':9582, 'f3':9584, 'f4':9583, 'f5':9472, 'f6':9474, 'f7':9585, 'f8':9586, 'f9':9587, 'f10':9532 },   # character cell arcs, aka curved pipes
                #{'f1':130032, 'f2':0x1FBF2, 'f3':0x1FBF3, 'f4':0x1FBF4, 'f5':0x1FBF5, 'f6':0x1FBF6, 'f7':0x1FBF7, 'f8':0x1FBF8, 'f9':0x1FBF9, 'f10':0x1FBF0},   # lcd/led-style digits
                #{'f1':0x1FB8C, 'f2':ord('🭀'), 'f3':0x1FBF3, 'f4':0x1FBF4, 'f5':0x1FBF5, 'f6':0x1FBF6, 'f7':0x1FBF7, 'f8':0x1FBF8, 'f9':0x1FBF9, 'f10':0x1FBF0},   # lcd/led-style digits
                ]
            # generate some unicode sets via offset
            self.fullCharMap.append(self.genCharSet(0x25a0)) # geometric shapes
            self.fullCharMap.append(self.genCharSet(0x25e6)) # more geometric shapes
            self.fullCharMap.append(self.genCharSet(0x25c6)) # geometrics - diamond and circles
            self.fullCharMap.append(self.genCharSet(0x02ef)) # UPA modifiers
            self.fullCharMap.append(self.genCharSet(0x02c2)) # UPA modifiers
            self.fullCharMap.append(self.genCharSet(0x2669)) # music symbols
            self.fullCharMap.append(self.genCharSet(0xFF66)) # half-width kanji letters
            self.fullCharMap.append(self.genCharSet(0xFF70)) # half-width kanji letters
            self.fullCharMap.append(self.genCharSet(0xFF7a)) # half-width kanji letters
            self.fullCharMap.append(self.genCharSet(0xFF84)) # half-width kanji letters
            self.fullCharMap.append(self.genCharSet(0xFF8e)) # half-width kanji letters
            #self.fullCharMap.append(self.genCharSet(0xFF98)) # half-width kanji letters
            #self.fullCharMap.append(self.genCharSet(0x1F603)) # smiley emojis
            self.fullCharMap.append(self.genCharSet(0x2801)) # braile a-j
            self.fullCharMap.append(self.genCharSet(0x2805)) # braile k-t
            self.fullCharMap.append(self.genCharSet(0x2825)) # braile u+
            self.fullCharMap.append(self.genCharSet(0x2b2c)) # ellipses
            self.chMap = self.fullCharMap[self.charMapNumber]

            # Map a dict of F1-f10 to character values 
            #if self.appState.charEncoding == 'cp437':
            #    # ibm-pc/cp437 ansi block character
            #    self.chMap = {'f1':176, 'f2':177, 'f3':178, 'f4':219, 'f5':223, 'f6':220, 'f7':221, 'f8':222, 'f9':254, 'f10':250 }
            #    self.fullCharMap = [ self.chMap ]
            #    self.appState.colorPickChar = self.appState.CP438_BLOCK  # ibm-pc/cp437 ansi block character
            #    self.appState.blockChar = self.appState.CP438_BLOCK
            #    self.appState.drawChar = self.appState.CP438_BLOCK
        elif self.appState.characterSet == "Unicode Block":
            self.setUnicodeBlock(block=self.appState.unicodeBlock)
            self.chMap = self.fullCharMap[self.charMapNumber]
            self.appState.colorPickChar = self.appState.UTF8_BLOCK  # ibm-pc/cp437 ansi block character
            self.appState.blockChar = self.appState.UTF8_BLOCK
            self.appState.drawChar = self.appState.UTF8_BLOCK
        self.refreshCharMap()

    def loadCharsetFile(self, file_path: str):
        fullCharMap = durchar.load_charmap_file(file_path, self.appState, setting=True)
        if not fullCharMap:
            self.notify(f"Error loading charmap file: {file_path}")
            return False

        self.fullCharMap = fullCharMap
        self.charMapNumber = 0
        self.chMap = self.fullCharMap[self.charMapNumber]
        self.refreshCharMap()
        

    def setCharacterSet(self, set_name):
        """ Set a Durdraw character set (not a Unicode block name) """
        self.appState.characterSet = set_name
        miniSetName = f"{self.appState.characterSet[:3]}.."
        if self.appState.showCharSetButton:
            self.statusBar.charSetButton.label = miniSetName  # [Name..]

    def setUnicodeBlock(self, block="Symbols for Legacy Computing"):
        self.fullCharMap = durchar.load_unicode_block(block)
        self.chMap = self.fullCharMap[self.charMapNumber]
        if self.statusBar:
            if self.appState.characterSet == "Unicode Block":
                miniSetName = f"{self.appState.unicodeBlock[:3]}.."
            else:
                miniSetName = f"{self.appState.characterSet[:3]}.."
            if self.appState.showCharSetButton:
                self.statusBar.charSetButton.label = miniSetName  # [Name..]
        self.refreshCharMap()
        #self.chMapString = "F1%cF2%cF3%cF4%cF5%cF6%cF7%cF8%cF9%cF10%c" % \
        #self.chMapString = "F1%c F2%c F3%c F4%c F5%c F6%c F7%c F8%c F9%c F10%c " % \
        #        (self.chMap['f1'], self.chMap['f2'], self.chMap['f3'], self.chMap['f4'], self.chMap['f5'], \
        #        self.chMap['f6'], self.chMap['f7'], self.chMap['f8'], self.chMap['f9'], self.chMap['f10'] )

    def nextCharSet(self):
        if self.charMapNumber == len(self.fullCharMap) - 1:
            self.charMapNumber = 0
        else:
            self.charMapNumber += 1
        self.refreshCharMap()

    def prevCharSet(self):
        if self.charMapNumber == 0:
            self.charMapNumber = len(self.fullCharMap) - 1
        else:
            self.charMapNumber -= 1
        self.refreshCharMap()

    def refreshCharMap(self):
        # checks self.charMapNumber and does the rest
        self.chMap = self.fullCharMap[self.charMapNumber]
        #self.chMapString = "F1%c F2%c F3%c F4%c F5%c F6%c F7%c F8%c F9%c F10%c " % \
        # Build a string, one character a time
        self.chMapString = ""
        for fkey in range(1,11):
            keyIndex = f"f{fkey}"
            keyString = f"F{fkey}"
            try:    # See if we can encode character in the current mode.
                #keyChar = chr(self.chMap[keyIndex]).encode(self.appState.charEncoding)
                keyChar = chr(self.chMap[keyIndex]).encode(self.appState.charEncoding)
                #keyChar = keyChar.encode(self.appState.charEncoding)
            except: # If character can't encode, eg: in cp437 mode, make it blank
                keyChar = ' '
            self.chMapString += f"{keyString}{keyChar}" 
        try:
            self.chMapString = "F1%cF2%cF3%cF4%cF5%cF6%cF7%cF8%cF9%cF10%c" % \
                    (self.chMap['f1'], self.chMap['f2'], self.chMap['f3'], self.chMap['f4'], self.chMap['f5'], \
                    self.chMap['f6'], self.chMap['f7'], self.chMap['f8'], self.chMap['f9'], self.chMap['f10'] )
        except Exception as E:
            print(f"Exception: {E}")
            pdb.set_trace()
        #self.chMapString = self.chMapStringncoding=self.appState.charEncoding)

    def clearStatusLine(self):
        # fyi .. width and height in this context should go into
        # appState, not in Movie(). In other words, this == not
        # the width and height of the movie, but of the editor screen.
        realmaxY,realmaxX = self.realstdscr.getmaxyx()
        self.addstr(self.statusBarLineNum, 0, " " * realmaxX)
        self.addstr(self.statusBarLineNum+1, 0, " " * realmaxX)

    def resizeHandler(self):
        """ Called when the window is resized """
        # stick bottom of drawing to the bottom of the window
        # when resizing
        topLine = self.mov.sizeY - self.realmaxY - 2
        if topLine < 0:
            topLine = 0
        #self.appState.topLine = topLine
        if self.xy[0] < self.appState.topLine:   # if cursor is off screen
            self.xy[0] = self.appState.topLine   # put it back on

    def drawOpenTabs(self, line=None, column=0):
        real_max_line, real_max_col = self.realstdscr.getmaxyx()
        if not line:
            line = realmax

    def drawStatusBar(self):
        if self.statusBar.hidden:
            return False
        
        if self.realmaxX >= self.appState.full_ui_width:    # Wide big window
            self.appState.narrowWindow = False
            # show menu buttons
            self.statusBar.menuButton.show()
            self.statusBar.editButton.show()
            self.statusBar.toolButton.show()
            self.statusBar.animButton.show()
            self.statusBar.drawCharPickerButton.show()
        else:   # narrow small window
            self.appState.narrowWindow = True
            # hide menu buttons
            self.statusBar.menuButton.hide()
            self.statusBar.editButton.hide()
            self.statusBar.toolButton.hide()
            self.statusBar.animButton.hide()
            self.statusBar.drawCharPickerButton.hide()

        self.setWindowTitle(self.appState.curOpenFileName)

        mainColor = self.appState.theme['mainColor']
        clickColor = self.appState.theme['clickColor']
        
        # This has also become a bit of a window resize handler
        if not self.playing:
            self.clearStatusLine()
        else:
            #self.clearStatusBarNoRefresh()
            pass

        realmaxY,realmaxX = self.realstdscr.getmaxyx()

        resized = False
        if self.appState.realmaxY != realmaxY:
            resized = True 
        if self.appState.realmaxX != realmaxX:
            #self.notify("resized")
            resized = True 

        if resized:
            self.stdscr.clear()

        self.appState.realmaxY = realmaxY
        self.appState.realmaxX = realmaxX

        # How far right to put the toolbar's little animation
        # stuff. Frame, FPS, Delay and Range.
        # Move it far right enough for the menus.
        # self.line_1_offset = 15
        if self.appState.narrowWindow:
            self.line_1_offset = -2  # anchor left
        else:
            self.line_1_offset = realmaxX - 63  # anchor to the right by transport
        line_1_offset = self.line_1_offset

        statusBarLineNum = realmaxY - 2

        self.appState.sideBarShowing = False
        # If the window is wide enough for the "side bar" (where sticky color goes)
        if self.playing and self.appState.sideBarShowing:
            self.appState.sideBarShowing = False
            self.statusBar.colorPicker.hide()
            #if self.appState.colorMode == "16":
            #    self.statusBar.colorPicker_bg_16.hide()
        if not self.appState.sideBarShowing and self.appState.sideBarEnabled and not self.playing:
            # Sidebar not showing, but enabled. Check and see if the window is wide enough
            if realmaxX > self.mov.sizeX + self.appState.sideBar_minimum_width:
                self.appState.sideBarShowing = True
                #self.notify("Wide. Showing color picker.")
                #if self.appState.colorMode == "256":
                #    self.statusBar.colorPicker.show()
                self.statusBar.colorPicker.show()
                #if self.appState.colorMode == "16":
                #    self.statusBar.colorPicker_bg_16.show()

        #if not self.playing and self.appState.colorMode == "256":
        if not self.playing:
            if self.window_big_enough_for_colors():
                self.appState.sideBarShowing = True
                self.statusBar.colorPicker.show()
                #if self.appState.colorMode == "16":
                #    self.statusBar.colorPicker_bg_16.show()
            else:
                self.statusBar.colorPicker.hide()
                #if self.appState.colorMode == "16":
                #    self.statusBar.colorPicker_bg_16.hide()
        if self.playing:
            self.statusBar.colorPicker.hide()
            #if self.appState.colorMode == "16":
            #    self.statusBar.colorPicker_bg_16.hide()

        self.appState.sideBarColumn = realmaxX - self.appState.sideBar_minimum_width - 1

        #if self.appState.sideBarShowing:
        # We are clear to draw the Sidebar
        # Anchor the color picker to the bottom right
        #new_colorPicker_y = realmaxY - self.appState.colorBar_height - 2

        #if self.appState.colorMode == "16":
        #    # Make some space for colorPicker to be above the BG picker.
        #    bg_height = self.statusBar.colorPicker_bg_16.handler.height + 1
        #else:
        #    bg_height = 0

        #new_colorPicker_y = realmaxY - self.statusBar.colorPicker.handler.height - bg_height - 2
        new_colorPicker_y = realmaxY - self.statusBar.colorPicker.handler.height - 2
        new_colorPicker_x = realmaxX - self.statusBar.colorPicker.handler.width
        self.statusBar.colorPicker.handler.move(new_colorPicker_x, new_colorPicker_y)



        if not self.appState.durview_running \
            and not self.appState.fetchMode \
            and not self.playing:
            #self.tabs.tabs_ui.refresh()
            new_tabs_y = realmaxX - 14
            new_tabs_x = new_colorPicker_y 
            #self.tabs.tabs_ui.menu.set_y(new_tabs_y)
            #self.tabs.tabs_ui.menu.set_x(new_tabs_x)

            new_mouseBar_y = realmaxX - 3
            #new_mouseBar_x = new_tabs_x - len(self.tabs.tabs_ui.menu.items) - 3
            new_mouseBar_x = new_colorPicker_y 
            self.statusBar.mouseBar.set_y(new_mouseBar_y)
            self.statusBar.mouseBar.set_x(new_mouseBar_x)
            self.statusBar.mouseBar.show_not_selected()
            #self.tabs.tabs_ui.menu.show_not_selected()

        elif self.playing:
            self.statusBar.mouseBar.hide()

        #if self.appState.colorMode == "16":
        #    new_colorPicker_y = realmaxY - self.statusBar.colorPicker_bg_16.handler.height - 2
        #    new_colorPicker_x = realmaxX - self.statusBar.colorPicker_bg_16.handler.width
        #    self.statusBar.colorPicker_bg_16.handler.move(new_colorPicker_x, new_colorPicker_y)

        #else:
        #    # Move the color picker to just above the status bar
        #    self.statusBar.colorPicker.handler.move(0, realmaxY - 10)

        self.statusBarLineNum = statusBarLineNum
        # resize window, tell the statusbar buttons
        self.statusBar.menuButton.update_real_xy(x = statusBarLineNum)
        self.statusBar.editButton.update_real_xy(x = statusBarLineNum)
        self.statusBar.toolButton.update_real_xy(x = statusBarLineNum)
        self.statusBar.animButton.update_real_xy(x = statusBarLineNum)
        self.statusBar.colorPickerButton.update_real_xy(x = statusBarLineNum + 1)
        if self.appState.showCharSetButton:
            self.statusBar.charSetButton.update_real_xy(x = statusBarLineNum + 1)
        if not self.appState.narrowWindow:
            # Put character picker button left of character picker
            self.statusBar.drawCharPickerButton.update_real_xy(x = statusBarLineNum + 1)
            self.statusBar.drawCharPickerButton.update_real_xy(y = self.chMap_offset-11)
        #if self.appState.colorMode == "256":
        #    self.statusBar.colorPickerButton.update_real_xy(x = statusBarLineNum + 1)
        canvasSizeBar = f"[{self.mov.sizeX}x{self.mov.sizeY}]"
        canvasSizeOffset = realmaxX - len(canvasSizeBar) - 1     # right of transport
        self.addstr(statusBarLineNum, canvasSizeOffset, canvasSizeBar, curses.color_pair(mainColor))

        frameBar = "F:%i/%i " % (self.mov.currentFrameNumber, self.mov.frameCount)
        rangeBar = "R:%i-%i " % (self.appState.playbackRange[0], self.appState.playbackRange[1])
        fpsBar = "<FPS>:%i " % (self.opts.framerate)
        delayBar = "D:%.2f " % (self.mov.currentFrame.delay)

        # Ugly hardcoded locations. These should be handled in the GUI
        # framework instead.
        frameBar_offset = 12 + line_1_offset
        fpsBar_offset = 22 + line_1_offset
        fpsBar_minus_offset = fpsBar_offset + 4
        #delayBar_offset = 23 + line_1_offset
        delayBar_offset = 31 + line_1_offset
        #rangeBar_offset = 31 + line_1_offset
        rangeBar_offset = 39 + line_1_offset
        #chMap_offset = 35    # how far in to show the character map
        if self.appState.narrowWindow:
            if self.appState.colorMode == "16":
                self.chMap_offset = 1    # how far in to show the character map
            else:
                self.chMap_offset = 7    # how far in to show the character map
        else:
            self.chMap_offset = realmaxX - 50    # how far in to show the character map
        # > is hardcoded at 66. yeesh.
        chMap_next_offset = self.chMap_offset + 31

        # Move the draw button to under the frameBar for 16 color mode
        #if self.appState.colorMode == "16":
        #    self.statusBar.drawCharPickerButton.update_real_xy(x = statusBarLineNum)
        #    self.statusBar.drawCharPickerButton.update_real_xy(y = frameBar_offset-5)
        #    if realmaxX < 87:   # too small to show the draw character.
        #        self.statusBar.drawCharPickerButton.hide()
        #    else:
        #        self.statusBar.drawCharPickerButton.show()
        #if self.appState.colorMode == "256":
        #    self.statusBar.drawCharPickerButton.show()

        # Draw elements that aren't in the GUI framework
        self.addstr(statusBarLineNum, frameBar_offset, frameBar, curses.color_pair(mainColor))
        self.addstr(statusBarLineNum, fpsBar_offset, fpsBar, curses.color_pair(mainColor))
        self.addstr(statusBarLineNum, delayBar_offset, delayBar, curses.color_pair(mainColor))
        self.addstr(statusBarLineNum, rangeBar_offset, rangeBar, curses.color_pair(mainColor))
        # update elements in UI zones
        self.appState.ui_zones["frameBar"] = (statusBarLineNum, frameBar_offset)
        self.appState.ui_zones["fpsBar"] = (statusBarLineNum, fpsBar_offset)
        #if not self.appState.narrowWindow:    # Wide big window
        #    self.addstr(statusBarLineNum, frameBar_offset, frameBar, curses.color_pair(mainColor))
        #    self.addstr(statusBarLineNum, fpsBar_offset, fpsBar, curses.color_pair(mainColor))
        #    self.addstr(statusBarLineNum, delayBar_offset, delayBar, curses.color_pair(mainColor))
        #    self.addstr(statusBarLineNum, rangeBar_offset, rangeBar, curses.color_pair(mainColor))
        #else:   # Narrow small window
        #    # Draw frame #. that's important.
        #    frameBar_offset = 0
        #    fpsBar_offset = frameBar_offset + len(frameBar) + 1
        #    self.addstr(statusBarLineNum, frameBar_offset, frameBar, curses.color_pair(mainColor))
        #    self.addstr(statusBarLineNum, fpsBar_offset, fpsBar, curses.color_pair(mainColor))

        # Move char button to the left of frameBar_offset

        if self.appState.debug:
            cp = self.ansi.colorPairMap[(self.colorfg, self.colorbg)]
            cp2 = self.colorpair
            pairs = len(self.ansi.colorPairMap) 
            try:
                extColors = curses.has_extended_color_support()
            except:
                extColors = False
            colorValue = curses.color_content(self.colorfg)
            debugstring = f"Fg: {self.colorfg}, bg: {self.colorbg}, cpairs: {cp}, {cp2}, pairs: {pairs}, ext: {extColors}, {colorValue}"
            self.addstr(statusBarLineNum-1, 0, debugstring, curses.color_pair(mainColor))
            debugstring2 = f"ButtonPress: {self.pressingButton}, topLine: {self.appState.topLine}, firstCol: {self.appState.firstCol}, resized: {resized}"
            self.addstr(statusBarLineNum-2, 0, debugstring2, curses.color_pair(mainColor))
            colorValue = curses.color_content(self.colorbg)
            debugstring3= f"bg: {colorValue}"
            self.addstr(statusBarLineNum-3, 0, debugstring3, curses.color_pair(mainColor))
        # Draw FG and BG colors
        if self.appState.colorMode == "256":
            self.addstr(statusBarLineNum+1, 0, "FG:", curses.color_pair(clickColor) | curses.A_BOLD)
            cp = self.ansi.colorPairMap[(self.colorfg, 0)]
            self.addstr(statusBarLineNum+1, 3, self.appState.colorPickChar * 2, curses.color_pair(cp))
        if self.appState.showBgColorPicker:
            self.addstr(statusBarLineNum+1, 6, "BG:", curses.color_pair(clickColor) | curses.A_BOLD)
            cp = self.ansi.colorPairMap[(1, self.colorbg)]
            fillChar = ' '
            self.addstr(statusBarLineNum+1, 9, fillChar * 2, curses.color_pair(cp))

        # Draw character map for f1-f10 (block characters)
        self.addstr(statusBarLineNum+1, self.chMap_offset-1, "<", curses.color_pair(clickColor) | curses.A_BOLD)
        self.addstr(statusBarLineNum+1, self.chMap_offset+31, ">", curses.color_pair(clickColor) | curses.A_BOLD)

        #if self.appState.charEncoding == "cp437":
        #    try:
        #        chMapString = self.chMapString.encode('cp437')
        #    except: # can't encode as cp437, so just render as blank
        #        chMapString = ' '


        if self.colorfg > 8 and self.appState.colorMode == "16":    # bright color
            self.addstr(statusBarLineNum+1, self.chMap_offset, self.chMapString, curses.color_pair(self.colorpair) | curses.A_BOLD)
        else:   # normal color
            self.addstr(statusBarLineNum+1, self.chMap_offset, self.chMapString, curses.color_pair(self.colorpair))

        # draw current character set #
        charSetNumberString = f"({self.charMapNumber+1}/{len(self.fullCharMap)})"
        if self.appState.colorMode == "16":   # put it to the right instead of the left, to make room for BG colors
            self.addstr(statusBarLineNum+1, self.chMap_offset+len(self.chMapString)+2, charSetNumberString, curses.color_pair(mainColor)) 
        #if self.appState.colorMode == 256:
        else:
            #self.addstr(statusBarLineNum+1, chMap_offset-16, charSetNumberString, curses.color_pair(mainColor)) 
            self.addstr(statusBarLineNum+1, self.chMap_offset-8, charSetNumberString, curses.color_pair(mainColor)) 
        #self.addstr(statusBarLineNum+1, chMap_offset+len(self.chMapString)+2, str(self.charMapNumber+1), curses.color_pair(mainColor)) 
        # overlay draw function key names in normal color
        y = 0
        #for x in range(1,11): 
        #    self.addstr(statusBarLineNum+1, chMap_offset+y, "F%i" % x, curses.color_pair(mainColor))
        #    y = y + 3

        # draw 16-color picker
        if self.appState.colorMode == "16" and self.realmaxX > self.appState.full_ui_width:
            colorPickerFGOffset = 0
            self.addstr(statusBarLineNum+1, colorPickerFGOffset, "FG:", curses.color_pair(mainColor))
            #hiColor = 7     # for old way, using bold to get high colors
            hiColor = 17     # for old way, using bold to get high colors
            if self.appState.iceColors:
                hiColor = 16
            for c in range(1,hiColor):
                cp = self.ansi.colorPairMap[(c, 0)]
                if c > 8:
                    if c == self.colorfg:
                        self.addstr(statusBarLineNum+1, colorPickerFGOffset+2+c,'X', curses.color_pair(cp) | curses.A_BOLD)   # block character
                    else:
                        self.addstr(statusBarLineNum+1, colorPickerFGOffset+2+c, self.appState.colorPickChar, curses.color_pair(cp) | curses.A_BOLD)   # block character
                else:
                    if c == self.colorfg:
                        if c == 1: # black fg
                            self.addstr(statusBarLineNum+1, colorPickerFGOffset+2+c,'X', curses.color_pair(mainColor))
                        else:
                            self.addstr(statusBarLineNum+1, colorPickerFGOffset+2+c,'X', curses.color_pair(cp))   # block character
                    else:
                        self.addstr(statusBarLineNum+1, colorPickerFGOffset+2+c, self.appState.colorPickChar, curses.color_pair(cp))
            # bg color
            colorPickerBGOffset = 21
            self.addstr(statusBarLineNum+1, colorPickerBGOffset, "BG:", curses.color_pair(mainColor))
            hiColor = 9     # for old way, using bold to get high colors
            if self.appState.iceColors:
                hiColor = 16
            for c in range(1,hiColor):
                cp = self.ansi.colorPairMap[(c, 0)]
                if c == self.colorbg: #or (c == 8 and self.colorbg == 0):
                    #self.addstr(statusBarLineNum+1, colorPickerBGOffset+3+c, 'X', curses.color_pair(self.ansi.colorPairMap[(16, c)])) 
                    if not self.appState.iceColors:
                        if c == 9: # black bg
                            self.addstr(statusBarLineNum+1, colorPickerBGOffset+3+c, 'X', curses.color_pair(mainColor)) 
                        else:
                            self.addstr(statusBarLineNum+1, colorPickerBGOffset+3+c, 'X', curses.color_pair(self.ansi.colorPairMap[(16, c)])) 
                    else:
                        self.addstr(statusBarLineNum+1, colorPickerBGOffset+3+c, 'X', curses.color_pair(self.ansi.colorPairMap[(16, c)])) 
                else:
                    self.addstr(statusBarLineNum+1, colorPickerBGOffset+3+c, self.appState.colorPickChar, curses.color_pair(cp + 1))
        # Draw x/y location/position 
        locationString = "(%i,%i)" % (self.xy[1]-1, self.xy[0])
        locationStringOffset = realmaxX - len(locationString) - 1
        self.addstr(statusBarLineNum+1, locationStringOffset, locationString, curses.color_pair(mainColor))
        # Draw mouse mode
        if self.playing:
            mouseModeString = "Move"    # Move is the only mode available in play+edit mode
        else:
            mouseModeString = self.appState.cursorMode
        mouseModeStringOffset = realmaxX - len(locationString) - 2 - len(mouseModeString)
        self.addstr(statusBarLineNum+1, mouseModeStringOffset, mouseModeString, curses.color_pair(mainColor))

        # Draw Animation Brush frame number
        if self.appState.cursorMode == "ABrush":
            if self.appState.animBrush.is_set():
                abrushFrameString = ''
                if self.appState.insertMode:
                    abrushFrameStringOffset = 4
                else:
                    abrushFrameStringOffset = 0
                abrushFrameNumber = self.appState.animBrush.frameNumber + 1
                abrushTotalFrames = len(self.appState.animBrush.mov.frames)
                abrushFrameString = f"ABrush: {abrushFrameNumber} / {abrushTotalFrames}"

                if self.appState.animBrush.mode == "loop":
                    abrushFrameString += " Loop"
                elif self.appState.animBrush.mode == "clone":
                    abrushFrameString += " Clone"

                self.addstr(statusBarLineNum-1, abrushFrameStringOffset, abrushFrameString, curses.color_pair(mainColor))




        # Draw Insert mode indicator 
        insertModeStringOffset = self.chMap_offset - 15
        if self.appState.insertMode:
            insertModeString = "Ins"
            self.addstr(statusBarLineNum+1, insertModeStringOffset, insertModeString, curses.color_pair(mainColor))
        else:
            insertModeString = ""


        # Draw button indicator
        if self.pressingButton:
            self.addstr(statusBarLineNum + 1, locationStringOffset - 1, "*", curses.color_pair(3) | curses.A_BOLD)
        else:
            self.addstr(statusBarLineNum + 1, locationStringOffset - 1, " ", curses.color_pair(3) | curses.A_BOLD)
        if self.realmaxX >= self.appState.full_ui_width:
            # Draw Range, FPS and Delay buttons
            self.addstr(statusBarLineNum, fpsBar_offset, "<", curses.color_pair(clickColor) | curses.A_BOLD)  # FPS buttons
            self.addstr(statusBarLineNum, fpsBar_offset + 4, ">", curses.color_pair(clickColor) | curses.A_BOLD)
            if self.appState.modified:
                self.addstr(statusBarLineNum + 1, realmaxX - 1, "*", curses.color_pair(4) | curses.A_BOLD)
            else:
                self.addstr(statusBarLineNum + 1, realmaxX - 1, " ", curses.color_pair(4) | curses.A_BOLD)
            if not self.playing:
                self.addstr(statusBarLineNum, frameBar_offset, "F", curses.color_pair(clickColor) | curses.A_BOLD)  # Frame button
                self.addstr(statusBarLineNum, rangeBar_offset, "R", curses.color_pair(clickColor) | curses.A_BOLD)  # Range button
                self.addstr(statusBarLineNum, delayBar_offset, "D", curses.color_pair(clickColor) | curses.A_BOLD)  # Delay button
        # draw transport
        transportString = "< |> >" 
        transportOffset = realmaxX - len(transportString) - 9 
        self.transportOffset = transportOffset
        if self.appState.narrowWindow:  # small window, only show |>
            transportOffset = realmaxX - 12
            if self.playing:
                playButtonString = "||" 
            else:
                playButtonString = "|>" 
            self.addstr(statusBarLineNum, transportOffset, playButtonString, curses.color_pair(clickColor) | curses.A_BOLD)

        else:   # wide window, show full transport
            if self.playing:
                transportString = "< || >" 
                self.addstr(statusBarLineNum, transportOffset, transportString, curses.color_pair(mainColor))
                self.addstr(statusBarLineNum, transportOffset+2, "||", curses.color_pair(clickColor) | curses.A_BOLD)
            else:
                transportString = "< |> >" 
            self.addstr(statusBarLineNum, transportOffset, transportString, curses.color_pair(clickColor) | curses.A_BOLD)
        # Draw the new status bar
        if self.commandMode:
            # When we hit esc in the canvas, show tooltips etc.
            self.addstr(statusBarLineNum, realmaxX - 1, "*", curses.color_pair(2) | curses.A_BOLD)
            self.statusBar.showToolTips()
        else:
            self.statusBar.hideToolTips()
            self.addstr(statusBarLineNum, realmaxX - 1, " ", curses.color_pair(2) | curses.A_BOLD)

        # More offsets for the tooltips - for transport buttons
        trans_play_offset = transportOffset + 2
        trans_prev_offset = transportOffset + 0
        trans_next_offset = transportOffset + 5

        # Update tooltip locations for free floating tooltips
        frameBar_tip = self.statusBar.other_tooltips.get_tip("g")
        frameBar_tip.set_location(row = statusBarLineNum, column = frameBar_offset)
        fpsBar_plus_tip = self.statusBar.other_tooltips.get_tip("-")
        fpsBar_plus_tip.set_location(row = statusBarLineNum, column = fpsBar_offset)
        fpsBar_minus_tip = self.statusBar.other_tooltips.get_tip("+")
        fpsBar_minus_tip.set_location(row = statusBarLineNum, column = fpsBar_minus_offset)
        delayBar_tip = self.statusBar.other_tooltips.get_tip("D")
        delayBar_tip.set_location(row = statusBarLineNum, column = delayBar_offset)
        rangeBar_tip = self.statusBar.other_tooltips.get_tip("R")
        rangeBar_tip.set_location(row = statusBarLineNum, column = rangeBar_offset)
        colorPicker_tip = self.statusBar.other_tooltips.get_tip("c")
        colorPicker_tip.set_location(row = statusBarLineNum + 1, column = 2)
        prevChMap_tip = self.statusBar.other_tooltips.get_tip("[")
        prevChMap_tip.set_location(row = statusBarLineNum + 1, column = self.chMap_offset - 1)
        nextChMap_tip = self.statusBar.other_tooltips.get_tip("]")
        nextChMap_tip.set_location(row = statusBarLineNum + 1, column = chMap_next_offset)
        play_tip = self.statusBar.other_tooltips.get_tip("p")
        play_tip.set_location(row = statusBarLineNum, column = trans_play_offset)
        prev_tip = self.statusBar.other_tooltips.get_tip("j")
        prev_tip.set_location(row = statusBarLineNum, column = trans_prev_offset)
        next_tip = self.statusBar.other_tooltips.get_tip("k")
        next_tip.set_location(row = statusBarLineNum, column = trans_next_offset)
    
        # hide un-used tool tips in narrow view
        if self.appState.narrowWindow:
            play_tip.alwaysHidden = True
            prev_tip.alwaysHidden = True
            next_tip.alwaysHidden = True
        else:
            play_tip.alwaysHidden = False
            prev_tip.alwaysHidden = False
            next_tip.alwaysHidden = False

        # Let the widget draw itself
        self.statusBar.draw()


        # if cursor is outside of canvas, fix it
        bottomLine = self.realmaxY - 3 + self.appState.topLine
        if self.xy[0] > self.mov.sizeY - 1:  # cursor is past bottom of the canvas
            self.xy[0] = self.mov.sizeY - 1
        if self.xy[1] > self.mov.sizeX:    # cursor is past right edge of the canvas
            self.xy[1] = self.mov.sizeX
        # if it's off screen.. fix that, too
        if self.xy[0] - self.appState.topLine > realmaxY - 3:
            self.xy[0] = realmaxY - 3 + self.appState.topLine
        if self.xy[1] < 0:
            self.xy[1] = 1
        self.move(self.xy[0], self.xy[1] - 1)

        # Draw fill character button with proper (preview) colors
        if not self.statusBar.drawCharPickerButton.hidden:
            drawChar_line = self.statusBar.drawCharPickerButton.realX
            drawChar_col = self.statusBar.drawCharPickerButton.realY + 1
            self.addstr(drawChar_line, drawChar_col, self.appState.drawChar, curses.color_pair(self.colorpair))

        if self.appState.cursorMode == "ABrush":
            #pdb.set_trace()
            if not self.appState.animBrush.is_set():
                message = "No animation brush set. Use selection tool to make one"
                self.addstr(statusBarLineNum - 1, 0, message, self.appState.theme['mainColor'])
                self.refresh()
                #self.notify(message)
        if resized:
            self.refresh()
            self.showFileInformation()
            self.hardRefresh()

    def highlight_mouse_mode(self):
        realmaxY,realmaxX = self.realstdscr.getmaxyx()
        locationString = "(%i,%i)" % (self.xy[1]-1, self.xy[0])
        locationStringOffset = realmaxX - len(locationString) - 1
        # Draw mouse mode
        mouseModeString = self.appState.cursorMode
        mouseModeStringOffset = realmaxX - len(locationString) - 2 - len(mouseModeString)
        #self.clickHighlight(mouseModeStringOffset, mouseModeString, bar='bottom')
        self.clickHighlight(self.appState.mouse_col - len(mouseModeString) - 2, mouseModeString, bar='bottom', y=self.appState.mouse_line, clear_after=True, sleep_time=0.3)
        #self.addstr(statusBarLineNum+1, mouseModeStringOffset, mouseModeString, curses.color_pair(mainColor))

    def window_big_enough_for_colors(self):
        # Returns true if window is either tall enough or wide enough
        # to fit a palette to the right of or below the canvas
        returnValue = True
        realmaxY,realmaxX = self.realstdscr.getmaxyx()
        if realmaxX < self.mov.sizeX + self.appState.sideBar_minimum_width: # I'm not wide enough
            if realmaxY - self.appState.bottomBar_minimum_height < self.mov.sizeY:  # I'm not tall enough
                returnValue = False     # and gosh darnit, pepple like me.
        if realmaxY - self.appState.bottomBar_minimum_height < self.mov.sizeY:
            if realmaxX < self.mov.sizeX + self.appState.sideBar_minimum_width:
                returnValue = False
        #debugString = f"big enough: {returnValue}"
        #self.addstr(realmaxY - 3, 0, debugString, curses.color_pair(self.appState.theme['clickHighlightColor']) | curses.A_BOLD)
        return returnValue


    def clickedUndo(self):
        self.undo.undo()
    
        if self.appState.playbackRange[1] > self.mov.frameCount:
            #self.appState.playbackRange = (start, stop)
            self.setPlaybackRange(1, self.mov.frameCount)
        self.hardRefresh()

    def clickedRedo(self):
        self.undo.redo()
        if self.appState.playbackRange[1] > self.mov.frameCount:
            self.setPlaybackRange(1, self.mov.frameCount)
        self.hardRefresh()

    def clickHighlight(self, pos, buttonString, bar='top', y=None, clear_after=False, sleep_time=0.2):    # Visual feedback
        # example: self.clickHighlight(52, "|>")
        # Highlight clicked item at "pos" by drawing it as "str" in bright white or yellow, sleep a moment,
        # then back to green
        if not y:
            if bar == 'top':
                y = self.statusBarLineNum
            if bar == 'bottom':
                y = self.statusBarLineNum + 1
        self.addstr(y, pos, buttonString, curses.color_pair(self.appState.theme['clickHighlightColor']) | curses.A_BOLD)
        curses.curs_set(0)  # turn off cursor
        self.stdscr.refresh()
        time.sleep(sleep_time)
        self.addstr(y, pos, buttonString, curses.color_pair(self.appState.theme['clickColor']))
        if clear_after:
            self.addstr(y, pos, " " * len(buttonString), curses.color_pair(0))
        curses.curs_set(1)  # turn on cursor


    def mainLoop(self):
        self.metaKey = 0
        self.commandMode = False
        cursorMode = self.appState.cursorMode
        mouseX, mouseY = 0, 0
        self.pressingButton = False
        self.drawStatusBar()    # to make sure the inital state looks correct
        mouseState = None
        intense_burning = ['idkfa']
        sumbitch = []
        sumbitch_len = 25

        curses.noecho()
        while self.appState.editorRunning:    # Real "main loop" - get user input, aka "edit mode"
            if self.appState.cursorMode in ["Draw", "Paint", "ABrush"]:
                self.enableMouseReporting()

            self.testWindowSize()
            # print statusbar stuff
            self.drawStatusBar()
            self.move(self.xy[0], self.xy[1] - 1)  # move cursor to the right
            # spot for refresh
            curses.panel.update_panels()

            self.stdscr.refresh()
            c = self.stdscr.getch() # non-wide characters, for old ncurses
            self.testWindowSize()
            
            if self.metaKey == 1:
                self.pressingButton = False
                if self.pushingToClip:
                    self.pushingToClip = False
                if c == 111:                # alt-o - open
                    self.openFromMenu()     # as if we clicked menu->open
                elif c == 115:                 # alt-s - save
                    self.save()
                    c = None
                elif c == 113:                 # alt-q - quit
                    if self.appState.durview_running:
                        self.appState.editorRunning = False
                        c = None
                    else:
                        self.safeQuit()
                elif c in [104, 63]:                # alt-h - help
                    self.showHelp()
                    c = None
                elif c in [curses.KEY_LEFT]:      # alt-left - prev bg color (for 16)
                    if self.appState.colorMode == "16":
                        self.prevBgColor()
                    elif self.appState.colorMode == "256":
                        self.prevFgColor()
                    c = None
                elif c in [curses.KEY_RIGHT]:     # alt-right - next fg color
                    if self.appState.colorMode == "16":
                        self.nextBgColor()
                    elif self.appState.colorMode == "256":
                        self.nextFgColor()
                    c = None
                elif c in [curses.KEY_DOWN, "\x1b\x1b\x5b\x42"]:      # alt-down - prev bg color
                    if self.appState.colorMode == "16":
                        self.prevFgColor()
                    elif self.appState.colorMode == "256":
                        self.statusBar.colorPicker.handler.move_down_256()
                    c = None
                elif c == curses.KEY_UP:     # alt-up - next bg color
                    if self.appState.colorMode == "16":
                        self.nextFgColor()
                    elif self.appState.colorMode == "256":
                        self.statusBar.colorPicker.handler.move_up_256()
                    c = None
                elif c == 91 or c == 339:   # alt-[ (91) or alt-pgup (339). previous character set
                    self.prevCharSet()
                elif c == 93 or c == 338:   # alt-] or alt-pgdown, next character set
                    self.nextCharSet()
                elif c == 83:       # alt-S - pick a character set or unicode block
                    self.showCharSetPicker()
                elif c == 44:       # alt-, - erase/pop current column in frame
                    self.delCol()
                elif c == 46:       # alt-. - insert column in frame
                    self.addCol()
                elif c == 62:       # alt-> - insert column in canvas
                    self.addColToCanvas()
                elif c == 60:       # alt-< - delete column from canvas
                    self.delColFromCanvas()
                elif c == 34:       # alt-" - insert line in canvas
                    self.addLineToCanvas()
                elif c == 58:       # alt-: - erase line from canvas
                    self.delLineFromCanvas()
                elif c == 39:       # alt-' - insert line
                    self.addLine()
                elif c == 59:       # alt-; - erase line
                    self.delLine()
                elif c == 121 or c == ord('u'):      # alt-y - Eyedrop, alt-u is what Aciddraw used
                    self.eyeDrop(self.xy[1] - 1, self.xy[0])    # cursor position
                elif c == ord('P'):      # alt-P - pick up charcter
                    self.pickUpDrawingChar(self.xy[1] - 1, self.xy[0])
                elif c == ord(' '):     # alt-space - insert drawing character
                    drawChar = self.appState.drawChar
                    x_param = self.xy[1]
                    y_param = self.xy[0]
                    self.insertChar(ord(drawChar), fg=self.colorfg, bg=self.colorbg, x=x_param, y=y_param, moveCursor=True, pushUndo=True, insertMode=self.appState.insertMode)
                elif c == ord('l'): # alt-l - color under cursor
                    self.insertColor(fg=self.colorfg, bg=self.colorbg, pushUndo=True)
                elif c == ord('L'): # alt-L - search and replace color
                    self.replaceColorUnderCursor()
                elif c == 73:       # alt-I - Character Inspector
                    self.showCharInspector()
                elif c == 105:      # alt-i - File/Canvas Information
                    self.clickedInfoButton()
                elif c == ord('f'):    # alt-f - open file menu
                    self.commandMode = False
                    self.openMenu("File")
                elif c == ord('e'):    # alt-f - open file menu
                    self.commandMode = False
                    self.openMenu("Edit")
                elif c == ord('a'):    # alt-a - Animation menu
                    self.commandMode = False
                    self.openMenu("Anim")
                elif c == ord('m'):    # alt-m - Mouse Menu
                    self.commandMode = False
                    self.openMenu("Mouse Tools")
                elif c == 99:     # alt-c - color picker
                    self.commandMode = False
                    self.statusBar.colorPickerButton.on_click()
                # Tab switching
                elif c == ord('t'):    # alt-t - open new tab
                    self.tabs.make_new_tab()
                elif c == ord('`'):    # alt-` - next tab
                    self.tabs.next_tab()
                elif c == ord('w'):    # alt-` - close tab
                    self.tabs.close_current_tab()
                # Animation Keystrokes
                elif c == 68:     #alt-D - set delay for current frame
                    self.getDelayValue()
                elif c == 107:          # alt-k - next frame
                    self.mov.nextFrame()
                    self.refresh()  
                elif c == 106:          # alt-j or alt-j - previous frame
                    self.mov.prevFrame()
                    self.refresh()
                elif c == 103:            # alt-g - go to frame
                    self.gotoFrameGetInput()
                elif c == 67:             # alt-C - clear canvas/new
                    self.clearCanvas(prompting=True)
                elif c == 110 or c == 14:          # alt-n - clone to new frame
                    self.cloneToNewFrame()
                elif c == 78:          # alt-N (shift-alt-n) - new  empty frame
                    self.appendEmptyFrame()
                elif c == 77:         # alt-M - move current frame
                    self.moveCurrentFrame()
                elif c == 100:      # alt-d - delete current frame
                    self.deleteCurrentFrame()
                elif c == 125:      # alt-} - shift frames right
                    self.shiftMovieRight()
                elif c == 123:      # alt-{ - shift frames left
                    self.shiftMovieLeft()
                elif c == 122:  # alt-z = undo
                    self.clickedUndo()
                elif c == 114:  # alt-r = redo
                    self.clickedRedo()
                elif c == ord('F'):   # alt-F, find/search
                    self.searchForStringPrompt()
                elif c == 118:  # alt-v      - paste
                    # Paste from the clipboard
                    if self.clipBoard:  # If there is something in the clipboard
                        self.askHowToPaste()
                elif c == ord('V'):   # alt-V, View mode
                    self.enterViewMode()
                elif c == 82:   # alt-R = set playback range
                    self.getPlaybackRange()
                elif c == 112:    # alt-p - start playing, any key exits
                    self.commandMode = False
                    self.metaKey = 0
                    self.startPlaying()
                elif c in [61, 43]: # esc-= and esc-+ - fps up
                    self.increaseFPS()
                elif c in [45]: # esc-- (alt minus) - fps down
                    self.decreaseFPS()
                elif c in [ord('J')]: # alt-J = previous animation brush frame
                    if self.appState.cursorMode == "ABrush":
                        if self.appState.animBrush.is_set():
                            self.appState.animBrush.prev_frame()
                            self.drawStatusBar()
                elif c in [ord('K')]: # alt-K = start marking selection, or next animation brush frame
                    if self.appState.cursorMode == "ABrush":
                        if self.appState.animBrush.is_set():
                            self.appState.animBrush.next_frame()
                            self.drawStatusBar()
                    else:
                        startPoint=(self.xy[0] + self.appState.topLine, self.xy[1] + self.appState.firstCol)
                        self.startSelecting(firstkey=c)  # start selecting text
                elif c in [ord('1')]:    # esc-1 copy of F1 - insert extended character
                    self.insertChar(self.chMap['f1'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    #self.hardRefresh()
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('2')]:    # esc-2 copy of F2 - insert extended character
                    self.insertChar(self.chMap['f2'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('3')]:    # F3 - insert extended character
                    self.insertChar(self.chMap['f3'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('4')]:    # F4 - insert extended character
                    self.insertChar(self.chMap['f4'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('5')]:    # F5 - insert extended character
                    self.insertChar(self.chMap['f5'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('6')]:    # F6 - insert extended character
                    self.insertChar(self.chMap['f6'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('7')]:    # F7 - insert extended character
                    self.insertChar(self.chMap['f7'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('8')]:    # F8 - insert extended character
                    self.insertChar(self.chMap['f8'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('9')]:    # F9 - insert extended character
                    self.insertChar(self.chMap['f9'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c in [ord('0')]:    # F10 - insert extended character
                    self.insertChar(self.chMap['f10'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                    self.stdscr.refresh()
                    c = None
                elif c == 27:   # 2nd esc byte - possibly alt-arrow.
                    # eg: alt-down: 27 27 91 66 or  \x1b\x1b\x5b\x42
                    self.stdscr.nodelay(True)   # non-block input in case the user actually pressed Esc
                    c = self.stdscr.getch()
                    self.stdscr.nodelay(False)
                    if c == 91:     # 3rd byte (\x5b) in arrow key sequence
                        c = self.stdscr.getch()
                        if c == 65: # real alt-up, not esc-up
                            if self.appState.colorMode == "16":
                                self.nextFgColor()
                            elif self.appState.colorMode == "256":
                                self.statusBar.colorPicker.handler.move_up_256()
                            c = None
                        elif c == 66: # real alt-down, not esc-down
                            if self.appState.colorMode == "16":
                                self.prevFgColor()
                            elif self.appState.colorMode == "256":
                                self.statusBar.colorPicker.handler.move_down_256()
                            c = None
                        elif c == 67: # real alt-right, not esc-right
                            if self.appState.colorMode == "16":
                                self.nextBgColor()
                            elif self.appState.colorMode == "256":
                                self.nextFgColor()
                            c = None
                        elif c == 68: # real alt-left, not esc-left
                            if self.appState.colorMode == "16":
                                self.prevBgColor()
                            elif self.appState.colorMode == "256":
                                self.prevFgColor()
                            c = None
                    self.pressingButton = False
                    if self.pushingToClip:
                        self.pushingToClip = False
                else:
                    self.pressingButton = False
                    if self.pushingToClip:
                        self.pushingToClip = False
                    if self.appState.debug:
                        if c == ord('X'):   # esc-X - drop into pdb debugger
                            self.set_trace()
                        else:
                            self.notify("keystroke: %d" % c) # alt-unknown

                self.commandMode = False
                self.metaKey = 0
                c = None
            # Meta key (alt) was not pressed, so look for non-meta chars
            if c == 27:
                self.metaKey = 1
                self.commandMode = True
                self.pressingButton = False
                if self.pushingToClip:
                    self.pushingToClip = False
                self.appState.renderMouseCursor = False
                c = None
            if c == 24: self.safeQuit()     # ctrl-x
            elif c == 15:               # ctrl-o - open # holy crap, this is still in here? lol
                self.openFromMenu()     # as if we clicked menu->open
                c = None
            elif c == 23:               # ctrl-w - save
                self.save()
                c = None
            elif c == 12:               # ctrl-l - harder refresh
                self.stdscr.clear()
                self.hardRefresh()
                c = None
            elif c in [10, 13, curses.KEY_ENTER]:               # enter (10 if we
                self.move_cursor_enter()
            elif c in [263, 127]:              # backspace
                self.backspace()
            elif c in [330]:              # delete
                self.deleteKeyPop()
            elif c in [383]:              # shift-delete - delete from opposite direction
                self.reverseDelete()
            elif c in [9, 353]:     # 9 = tab, 353 = shift-tab
                self.selectColorPicker()
                self.cursorOn()
            elif c in [339, curses.KEY_PPAGE]:  # page up
                self.move_cursor_pgup()
            elif c in [338, curses.KEY_NPAGE]:  # page down
                self.move_cursor_pgdown()
            elif c in [1, curses.KEY_HOME]:     # ctrl-a or home
                self.move_cursor_home()
            elif c in [5, curses.KEY_END]:      # ctrl-e or end
                self.move_cursor_end()
            elif c in [curses.KEY_F1]:    # F1 - insert extended character
                self.insertChar(self.chMap['f1'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F2]:    # F2 - insert extended character
                self.insertChar(self.chMap['f2'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F3]:    # F3 - insert extended character
                self.insertChar(self.chMap['f3'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F4]:    # F4 - insert extended character
                self.insertChar(self.chMap['f4'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F5]:    # F5 - insert extended character
                self.insertChar(self.chMap['f5'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F6]:    # F6 - insert extended character
                self.insertChar(self.chMap['f6'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F7]:    # F7 - insert extended character
                self.insertChar(self.chMap['f7'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F8]:    # F8 - insert extended character
                self.insertChar(self.chMap['f8'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F9]:    # F9 - insert extended character
                self.insertChar(self.chMap['f9'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c in [curses.KEY_F10]:    # F10 - insert extended character
                self.insertChar(self.chMap['f10'], fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)
                c = None
            elif c == curses.KEY_LEFT:      # left - move cursor right a character
                self.move_cursor_left()
            elif c == curses.KEY_RIGHT:     # right - move cursor right
                self.move_cursor_right()
            elif c == curses.KEY_UP:    # up - move cursor up
                self.move_cursor_up()
            elif c == curses.KEY_DOWN:  # down - move curosr down
                self.move_cursor_down()
            elif c in [339, curses.KEY_HOME]:  # 339 = home. not in xterm :'(
                self.move_cursor_home()
            elif c in [338, curses.KEY_END]:   # 338 = end
                self.move_cursor_end()
            elif c in [331, curses.KEY_IC]:    # 331 = Insert
                self.toggleInsertMode()
            elif c != curses.KEY_MOUSE and self.pressingButton:
                self.pressingButton = False
                if self.pushingToClip:
                    self.pushingToClip = False
                cursorMode = self.appState.cursorMode
            elif c == curses.KEY_MOUSE: # We are not playing
                try:
                    _, mouseX, mouseY, _, mouseState = curses.getmouse()
                except:
                    mouseState = 0
                b1_press = mouseState & curses.BUTTON1_PRESSED
                b1_release = mouseState & curses.BUTTON1_RELEASED
                b1_click = mouseState & curses.BUTTON1_CLICKED
                b1_dclick = mouseState & curses.BUTTON1_DOUBLE_CLICKED
                self.appState.mouse_col = mouseX
                self.appState.mouse_line = mouseY
                self.appState.renderMouseCursor = True
                if mouseState > 2:  # probably click-dragging. We want an instant response, so...
                    pass
                if mouseState == 1:
                    self.pressingButton = False
                    if self.pushingToClip:
                        self.pushingToClip = False
                    cursorMode = self.appState.cursorMode
                    if cursorMode != "Draw" and cursorMode != "Paint" \
                            and cursorMode != "ABrush":
                        self.disableMouseReporting()
                        self.hardRefresh()
                        curses.mousemask(1)
                        curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
                        if self.pushingToClip:
                            self.pushingToClip = False
                if self.appState.debug:
                    # clear mouse state lines
                    winHeight,winWidth = self.realstdscr.getmaxyx()
                    blank_line = " " * winWidth
                    self.addstr(self.statusBarLineNum-3, 0, blank_line, curses.color_pair(3) | curses.A_BOLD)
                    self.addstr(self.statusBarLineNum-4, 0, blank_line, curses.color_pair(3) | curses.A_BOLD)
                    # print mouse state
                    mouseDebugString = f"mX: {mouseX}, mY: {mouseY}, mState: {mouseState}, press:{b1_press} rel:{b1_release} clk:{b1_click} dclk: {b1_dclick}"
                    self.addstr(self.statusBarLineNum-4, 0, mouseDebugString, curses.color_pair(3) | curses.A_BOLD)


                # did mouse stuff in a status bar element
                if mouseY == self.appState.ui_zones["frameBar"][0] and \
                        mouseX in range(self.appState.ui_zones["frameBar"][1], self.appState.ui_zones["frameBar"][1] + 7):
                    if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                        self.mov.nextFrame()
                    elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                        self.mov.prevFrame()

                if mouseY == self.appState.ui_zones["fpsBar"][0] and \
                        mouseX in range(self.appState.ui_zones["fpsBar"][1], self.appState.ui_zones["fpsBar"][1] + 7):
                    if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                        self.increaseFPS()
                    elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                        self.decreaseFPS()

                # check if scrolled in F1-F10 character map
                char_area_start = self.chMap_offset
                char_area_end = self.chMap_offset+len(self.chMapString)
                if mouseY == self.statusBarLineNum+1: # clicked bottom bar 
                    if mouseX in range(char_area_start, char_area_end):
                        if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                            #self.clickHighlight(self.chMap_offset + len(self.chMapString), ">", bar='bottom')
                            self.nextCharSet()
                        elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                            #self.clickHighlight(self.chMap_offset - 1, "<", bar='bottom')
                            self.prevCharSet()


                # did mouse stuff in the canvas.
                if mouseY + self.appState.topLine < self.mov.sizeY and mouseX + self.appState.firstCol < self.mov.sizeX and mouseY < self.statusBarLineNum:
                    # we're in the canvas, not playing

                    # If we just click, move the currsor instead of selecting.
                    if self.appState.cursorMode == "Select":
                        if mouseState & curses.BUTTON1_CLICKED or mouseState & curses.BUTTON1_DOUBLE_CLICKED:
                            self.xy[1] = mouseX + 1 + self.appState.firstCol # set cursor position
                            self.xy[0] = mouseY + self.appState.topLine
                            # Move the cursor instead of selecting
                        # Otherwise, select
                        elif mouseState & curses.BUTTON1_PRESSED:
                            self.xy[1] = mouseX + 1 + self.appState.firstCol # set cursor position
                            self.xy[0] = mouseY + self.appState.topLine
                            self.pressingButton = True
                            self.startSelecting(mouse=True)
                    elif mouseState & curses.BUTTON1_PRESSED:
                        if not self.pressingButton:
                            self.pressingButton = True
                            self.enableMouseReporting()
                            self.hardRefresh()
                        if not self.pushingToClip:
                            cmode = self.appState.cursorMode
                            if cmode == "Draw" or cmode == "Paint" or cmode == "Color" or cmode == "Erase" or cmode == "ABrush":
                                self.undo.push()
                                self.pushingToClip = True
                    elif mouseState & curses.BUTTON1_RELEASED:
                        if self.pressingButton:
                            self.pressingButton = False
                            if self.pushingToClip:
                                self.pushingToClip = False
                            cursorMode = self.appState.cursorMode
                            if cursorMode != "Draw" and cursorMode != "Paint" \
                                    and cursorMode != "ABrush":
                                self.disableMouseReporting()
                                self.hardRefresh()
                                curses.mousemask(1)
                                curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
                            if cursorMode == "Draw" or cursorMode == "Paint" \
                                    or cursorMode == "ABrush":
                                self.enableMouseReporting()
                            if self.pushingToClip:
                                self.pushingToClip = False
                            self.refresh()
                            #self.stdscr.redrawwin()


                    if not self.appState.hasMouseScroll:
                        curses.BUTTON5_PRESSED = 0
                        curses.BUTTON4_PRESSED = 0
                    try:
                        curses.BUTTON5_PRESSED
                    except:
                        curses.BUTTON5_PRESSED = 0
                    try:
                        curses.BUTTON4_PRESSED
                    except:
                        curses.BUTTON4_PRESSED = 0
                    if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                        #pdb.set_trace()
                        if self.appState.scrollColors:
                            self.nextFgColor()
                        else:
                            self.move_cursor_up()
                    elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                        if self.appState.scrollColors:
                            self.prevFgColor()
                        else:
                            self.move_cursor_down()
                    elif self.appState.cursorMode == "Move":   # select mode/move the cursor
                        if self.pressingButton:
                            self.xy[1] = mouseX + 1 + self.appState.firstCol     # set cursor position
                            self.xy[0] = mouseY + self.appState.topLine
                    elif self.appState.cursorMode == "Draw":
                        if self.pressingButton:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "Draw triggered.", curses.color_pair(6) | curses.A_BOLD)
                            drawChar = self.appState.drawChar
                            try:
                                x_param = mouseX + 1 + self.appState.firstCol
                                y_param = mouseY + self.appState.topLine
                                self.insertChar(ord(drawChar), fg=self.colorfg, bg=self.colorbg, x=x_param, y=y_param, moveCursor=False, pushUndo=False)
                            except IndexError:
                                self.notify(f"Error, debug info: x={x_param}, y={y_param}, topLine={self.appState.topLine}, mouseX={mouseX}, mouseY={mouseY}", pause=True)
                            #self.refresh()
                        else:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "Draw untriggered.", curses.color_pair(5) | curses.A_BOLD)

                    elif self.appState.cursorMode == "Paint":   # Draw Brush under cursor
                        half_brush_height = int(self.appState.brush.sizeX  / 2)
                        half_brush_width = int(self.appState.brush.sizeY  / 2)
                        if self.pressingButton:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "Paint triggered.", curses.color_pair(6) | curses.A_BOLD)
                            # Paint brush onto canvas
                            painting = True
                            if not self.appState.brush: # if no brush is set...
                                painting = False    # don't paint.
                            if painting:
                                if self.appState.debug:
                                    self.addstr(self.statusBarLineNum-2, 20, "Paint painting.", curses.color_pair(6) | curses.A_BOLD)
                                try:
                                    x_param = mouseX + 1 + self.appState.firstCol
                                    y_param = mouseY + self.appState.topLine
                                    self.pasteFromClipboard(startPoint = [y_param - half_brush_height, x_param - half_brush_width], clipBuffer=self.appState.brush, transparent=True, pushUndo=False)
                                except IndexError:
                                    self.notify(f"Error, debug info: x={x_param}, y={y_param}, topLine={self.appState.topLine}, mouseX={mouseX}, mouseY={mouseY}", pause=True)
                                self.refresh()
                        else:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "Paint untriggered.", curses.color_pair(5) | curses.A_BOLD)


                    elif self.appState.cursorMode == "ABrush" and self.appState.animBrush.is_set():   # Paint animation brush
                        half_brush_height = int(self.appState.animBrush.current_frame().sizeX  / 2)
                        half_brush_width = int(self.appState.animBrush.current_frame().sizeY  / 2)
                        if self.pressingButton:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "AnimBrush triggered.", curses.color_pair(6) | curses.A_BOLD)
                            painting = False 
                            if self.appState.animBrush.is_set():
                                painting = True
                            if painting:
                                if self.appState.debug:
                                    self.addstr(self.statusBarLineNum-2, 20, "Paint painting.", curses.color_pair(6) | curses.A_BOLD)
                                try:
                                    x_param = mouseX + 1 + self.appState.firstCol
                                    y_param = mouseY + self.appState.topLine
                                    if self.appState.animBrush.mode == "loop":
                                        self.pasteFromClipboard(startPoint = [y_param - half_brush_height, x_param - half_brush_width], clipBuffer=self.appState.animBrush.current_frame(), transparent=True, pushUndo=False)
                                        # Animation brush, so advance brush and movie frames.
                                        self.appState.animBrush.next_frame()
                                        self.mov.nextFrame()
                                    elif self.appState.animBrush.mode == "clone":
                                        self.cloneToNewFrame()
                                        self.pasteFromClipboard(startPoint = [y_param - half_brush_height, x_param - half_brush_width], clipBuffer=self.appState.animBrush.current_frame(), transparent=True, pushUndo=False)
                                        # Animation brush, so advance brush and movie frames.
                                        self.appState.animBrush.next_frame()
                                        self.mov.nextFrame()
                                except IndexError:
                                    self.notify(f"Error, debug info: x={x_param}, y={y_param}, topLine={self.appState.topLine}, mouseX={mouseX}, mouseY={mouseY}", pause=True)
                                self.refresh()
                        else:
                            if self.appState.debug:
                                self.addstr(self.statusBarLineNum-2, 20, "Paint untriggered.", curses.color_pair(5) | curses.A_BOLD)



                    elif self.appState.cursorMode == "Color":   # Change the color under the cursor
                        if self.pressingButton:
                            # also set cursor position
                            self.xy[1] = mouseX + 1 + self.appState.firstCol # set cursor position
                            self.xy[0] = mouseY + self.appState.topLine
                            self.insertColor(fg=self.colorfg, bg=self.colorbg, x=mouseX+1 + self.appState.firstCol, y=mouseY + self.appState.topLine, pushUndo=False)
                            self.refresh()
                    elif self.appState.cursorMode == "Erase":   # Erase character under the cursor
                        # also set cursor position
                        if self.pressingButton:
                            self.xy[1] = mouseX + 1 + self.appState.firstCol# set cursor position
                            self.xy[0] = mouseY + self.appState.topLine
                            color_fg = self.appState.defaultFgColor 
                            color_bg = self.appState.defaultBgColor 
                            self.insertChar(ord(' '), fg=color_fg, bg=color_bg, x=self.xy[1], y=self.xy[0], pushUndo=False)
                    elif self.appState.cursorMode == "Eyedrop":   # Change the color under the cursor
                        self.eyeDrop(mouseX + self.appState.firstCol, mouseY + self.appState.topLine)
                        self.statusBar.setCursorModeSelect()
                        self.drawStatusBar()

                # else, not in the canvas
                elif self.pressingButton:
                    self.pressingButton = False
                    if self.pushingToClip:
                        self.pushingToClip = False
                    if self.appState.cursorMode != "Draw" and self.appState.cursorMode != "Paint":
                        self.disableMouseReporting()
                        self.hardRefresh()
                        curses.mousemask(1)
                        curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)

                if not self.appState.hasMouseScroll:
                    curses.BUTTON5_PRESSED = 0
                    curses.BUTTON4_PRESSED = 0
                try:
                    curses.BUTTON5_PRESSED
                except:
                    curses.BUTTON5_PRESSED = 0
                try:
                    curses.BUTTON4_PRESSED
                except:
                    curses.BUTTON4_PRESSED = 0


                #if mouseState & curses.BUTTON1_PRESSED or mouseState & curses.BUTTON4_PRESSED or mouseState & curses.BUTTON5_PRESSED or b1_press > 0 or mouseState == curses.BUTTON1_DOUBLE_CLICKED:
                realmaxY,realmaxX = self.realstdscr.getmaxyx()
                cmode = self.appState.cursorMode

                if mouseX < realmaxX and mouseY in [self.statusBarLineNum, self.statusBarLineNum+1]:   # we clicked on the status bar somewhere..

                    if mouseState & curses.BUTTON1_PRESSED or mouseState & curses.BUTTON1_CLICKED:
                        self.disableMouseReporting()
                        self.gui.got_click("Click", mouseX, mouseY)

                    # Add stuff here to take mouse 'commands' like clicking
                    # play/next/etc on transport, or clicking "start button"
                    if mouseY == self.statusBarLineNum: # clicked upper bar 
                        if mouseState & curses.BUTTON1_PRESSED or mouseState & curses.BUTTON1_CLICKED:
                            offset = self.line_1_offset # line 1 of the status bar 
                            tOffset = self.transportOffset
                            if not self.appState.narrowWindow:
                                if mouseX in [tOffset + 2, tOffset + 3]:  # clicked play button
                                    self.clickHighlight(tOffset + 2, "|>")
                                    self.startPlaying()
                                    self.metaKey = 0
                                elif mouseX in [tOffset + 0, tOffset + 1]: # goto prev frame
                                    self.clickHighlight(tOffset + 0, "<<")
                                    self.mov.prevFrame()
                                elif mouseX in [tOffset + 4, tOffset + 5]: # goto next frame
                                    self.clickHighlight(tOffset + 4, ">>")
                                    self.mov.nextFrame()
                                if mouseX == 22 + offset:    # clicked FPS down
                                    self.clickHighlight(13 + offset, "<")
                                    self.decreaseFPS()
                                elif mouseX == 26 + offset:    # clicked FPS up
                                    self.clickHighlight(17 + offset, ">")
                                    self.increaseFPS()
                                elif mouseX == 31 + offset:  # clicked Delay button
                                    self.clickHighlight(23 + offset, "D")
                                    self.getDelayValue()
                                elif mouseX in range(39 + offset, 39 + offset + 5):  # clicked Range button or area
                                    self.clickHighlight(39 + offset, "R")
                                    self.getPlaybackRange()
                                elif mouseX == 12 + offset:   # clicked Frame button
                                    self.clickHighlight(2 + offset, "F")
                                    self.gotoFrameGetInput()


                    elif mouseY == self.statusBarLineNum+1: # clicked bottom bar 
                        if self.appState.colorMode == "16" and self.realmaxX >= self.appState.full_ui_width:
                            if mouseX in range(3,19): # clicked a fg color
                                fg = mouseX - 2
                                self.setFgColor(fg)
                            elif mouseX in range(25,33):   # clicked a bg color
                                bg = mouseX - 24
                                self.setBgColor(bg)
                        char_area_start = self.chMap_offset
                        char_area_end = self.chMap_offset+len(self.chMapString)
                        if mouseX == self.chMap_offset + len(self.chMapString):  # clicked next character set
                            self.clickHighlight(self.chMap_offset + len(self.chMapString), ">", bar='bottom')
                            self.nextCharSet()
                        elif mouseX == self.chMap_offset - 1:  # clicked previous character set
                            self.clickHighlight(self.chMap_offset - 1, "<", bar='bottom')
                            self.prevCharSet()
                        elif mouseX in range(char_area_start, char_area_end):
                            if mouseState & curses.BUTTON1_PRESSED or mouseState & curses.BUTTON1_CLICKED:
                                self.clickedChMap(mouseX, mouseY)
                        elif self.appState.debug:
                            self.notify("bottom bar. " + str([mouseX, mouseY]))
                    else:
                        if self.appState.debug:
                            self.notify(str([mouseX, mouseY]))
                    if cmode == "Draw" or cmode == "Paint":
                        self.enableMouseReporting()

                # If we clicked in the sidebar area, aka to the right of the canvas
                # and above the status bar:
                if self.appState.sideBarEnabled:
                    # If we're in the right toolbar sort of area
                    #if mouseX >= self.appState.sideBarColumn and mouseY < self.statusBarLineNum:
                    if self.statusBar.colorPicker.handler.in_area(mouseX, mouseY):
                        # We did mouse stuff in the color picker.
                        if self.appState.colorMode == "16": # set BG color
                            if mouseState == curses.BUTTON1_DOUBLE_CLICKED or \
                                    mouseState == curses.BUTTON3_PRESSED or \
                                    mouseState == curses.BUTTON3_CLICKED:
                                self.statusBar.colorPicker.handler.gotDoubleClick(mouseX, mouseY)
                                #self.notify(f"double clicked: {mouseX}, {mouseY}")
                        elif mouseState in [curses.BUTTON1_CLICKED, curses.BUTTON1_PRESSED, curses.BUTTON1_DOUBLE_CLICKED]:
                            self.statusBar.colorPicker.handler.gotClick(mouseX, mouseY)
                        elif mouseState & curses.BUTTON4_PRESSED: # scroll wheel down
                            self.statusBar.colorPicker.handler.prev_color()
                        elif mouseState & curses.BUTTON5_PRESSED: # scroll wheel up
                            self.statusBar.colorPicker.handler.next_color()


                if mouseState == curses.BUTTON1_CLICKED:
                    self.pressingButton = False
                    if cursorMode != "Draw" and cursorMode != "Paint":
                        self.disableMouseReporting()
                        self.hardRefresh()
                        curses.mousemask(1)
                        curses.mousemask(curses.REPORT_MOUSE_POSITION | curses.ALL_MOUSE_EVENTS)
                    if self.pushingToClip:
                        self.pushingToClip = False
                    realmaxY,realmaxX = self.realstdscr.getmaxyx()
                    cmode = self.appState.cursorMode
                    if mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum and mouseX + self.appState.firstCol < self.mov.sizeX: # we're in the canvas
                        if cmode == "Draw" or cmode == "Color" or cmode == "Erase" or cmode == "Paint":
                            self.undo.push()
                    else:   # Not in the canvas, so give the GUI a click
                        #if cmode == "Draw" or cmode == "Paint":
                        #    self.disableMouseReporting()
                        #self.gui.got_click("Click", mouseX, mouseY)
                        #if cmode == "Draw" or cmode == "Paint":
                        #    self.enableMouseReporting()
                        pass
                    # If we clicked in the sidebar area, aka to the right of the canvas
                    # and above the status bar:
                    if self.appState.sideBarEnabled:
                        if mouseX >= self.appState.sideBarColumn and mouseY < self.statusBarLineNum:
                            self.statusBar.colorPicker.handler.gotClick(mouseX, mouseY)

                            # handle any gui shit
                            #if mouseState & curses.BUTTON1_PRESSED or mouseState & curses.BUTTON1_CLICKED:
                            #self.disableMouseReporting()
                            #self.notify(f"Got a click: X {mouseX}, Y {mouseY}")
                            self.gui.got_click("Click", mouseX, mouseY)
                            #self.notify("Done with click.")
                elif mouseState == curses.BUTTON1_PRESSED:
                    if self.appState.sideBarEnabled:
                        if mouseX >= self.appState.sideBarColumn and mouseY < self.statusBarLineNum:
                            self.statusBar.colorPicker.handler.gotClick(mouseX, mouseY)

                            # handle any gui shit
                            self.gui.got_click("Click", mouseX, mouseY)



            elif c in [curses.KEY_SLEFT, curses.KEY_SRIGHT, 337, 336, 520, 513]:
                # 337 and 520 - shift-up, 336 and 513 = shift-down
                # shift-up, shift-down, shift-left and shift-right = start selecting text block
                # shift-up and shift-down not defined in ncurses :(
                # doesn't seem to work in screen?
                startPoint=(self.xy[0] + self.appState.topLine, self.xy[1] + self.appState.firstCol)
                self.startSelecting(firstkey=c)  # start selecting text
                # pass c to something here that starts selecting and moves
                # the cursor based on c, and knows whether it's selecting
                # via shift-arrow or mouse.
            elif c == None: pass
            elif c <= 128 and c >= 32:      # printable ASCII character
                self.insertChar(c, fg=self.colorfg, bg=self.colorbg, insertMode=self.appState.insertMode)

                sumbitch.append(chr(c)) # cheat codes
                if len(sumbitch) >= sumbitch_len:
                    sumbitch.pop(0)
                for heat in intense_burning:
                    if ''.join(sumbitch).endswith(heat):
                        self.activate_heat_code()

                self.appState.renderMouseCursor = False
            if self.appState.viewModeShowInfo: 
                self.showFileInformation()
            self.refresh(refreshScreen=False)

    def toggleInsertMode(self):
        self.appState.insertMode = not self.appState.insertMode

    def anim_brush_prev_frame(self):
        if self.appState.animBrush.is_set():
            self.appState.animBrush.prev_frame()

    def anim_brush_next_frame(self):
        if self.appState.animBrush.is_set():
            self.appState.animBrush.next_frame()

    def selectColorPicker(self, message=None):
        #if self.appState.colorMode == "256":
        self.appState.colorPickerSelected = True
        #self.statusBar.colorPicker.handler.showColorPicker()
        color = self.statusBar.colorPicker.showFgPicker(message=message)
        #if self.appState.colorMode == "16":
        #    self.statusBar.colorPicker_bg_16.showFgPicker()
        self.appState.colorPickerSelected = False
        return color

    def replaceColorUnderCursor(self):
        self.commandMode = False
        #self.notify("Pick a new color")
        # Search and replace color under cursor
        # Save old (UI) color setting, so we can use the color picker and then set the color back when done
        ui_fg = self.colorfg
        ui_bg = self.colorbg
        # Get color pair under cursor
        old_fg, old_bg = self.mov.currentFrame.newColorMap[self.xy[0]][self.xy[1]-1]
        oldCharColor = [old_fg, old_bg]
        # Print a message for the user to set the New color
        self.clearStatusLine()
        printMessage = "Please pick the New color."
        self.addstr(self.statusBarLineNum, 0, printMessage, curses.color_pair(self.appState.theme['notificationColor']))
        self.stdscr.refresh()
        # Use color picker to pick new destination color (pair)
        picker_color = self.selectColorPicker()    # picker_color is False if user hits Esc in color picker.
        self.clearStatusLine()
        if picker_color == False:
            self.notify("Replace color canceled.")
            return False
        new_fg = self.colorfg
        new_bg = self.colorbg
        newCharColor = [new_fg, new_bg]
        # Use movie search and replace color function
    
        askingAboutRange = False
        if self.mov.hasMultipleFrames():
            self.promptPrint("Apply to all frames in playback range (Y/N)? ")
            askingAboutRange = True
        else:   # only 1 frame in movie, so just apply to akk without asking
            self.undo.push()
            self.mov.search_and_replace_color_pair(oldCharColor, newCharColor)
            askingAboutRange = False
        while askingAboutRange:
            prompt_ch = self.stdscr.getch()
            if chr(prompt_ch) in ['y', 'Y']:    # yes, all in range
                self.undo.push()
                self.mov.search_and_replace_color_pair(oldCharColor, newCharColor, frange=self.appState.playbackRange)
                askingAboutRange = False
            if chr(prompt_ch) in ['n', 'N']:    # No, only current frame
                self.undo.push()
                self.mov.search_and_replace_color_pair(oldCharColor, newCharColor)
                askingAboutRange = False
            elif prompt_ch == 27:  # esc, cancel
                askingAboutRange = False

        #self.notify(f"Replaced {oldCharColor} with {newCharColor}")
        # Set UI color back to what it should be
        self.setFgColor(ui_fg)
        self.setBgColor(ui_bg)
        self.stdscr.refresh()

    def replaceCharUnderCursor(self):
        self.commandMode = False
		# get the old character from under the cursor
        old_char = self.mov.currentFrame.content[self.xy[0]][self.xy[1]-1]
        # Print a message for the user to pick a new character
        #self.clearStatusLine()
        self.addstr(self.statusBarLineNum, 0, " " * 50 , curses.color_pair(self.appState.theme['notificationColor']))
        printMessage = "Replce with what character? Type or use F1-F10: "
        self.addstr(self.statusBarLineNum, 0, printMessage, curses.color_pair(self.appState.theme['notificationColor']))
        self.stdscr.refresh()
        new_char = self.askForCharacter()
        if new_char == '\0':
            self.notify("Replace character canceled.")
            return False

        if self.mov.hasMultipleFrames():
            self.promptPrint("Apply to all frames in playback range (Y/N)? ")
            askingAboutRange = True

        else:   # only 1 frame in movie, so just apply to akk without asking
            self.undo.push()
            self.mov.search_and_replace_char(old_char, new_char)
            askingAboutRange = False
        while askingAboutRange:
            prompt_ch = self.stdscr.getch()
            if chr(prompt_ch) in ['y', 'Y']:    # yes, all in range
                self.undo.push()
                self.mov.search_and_replace_char(old_char, new_char, frange=self.appState.playbackRange)
                askingAboutRange = False
            if chr(prompt_ch) in ['n', 'N']:    # No, only current frame
                self.undo.push()
                self.mov.search_and_replace_char(old_char, new_char)
                askingAboutRange = False
            elif prompt_ch == 27:  # esc, cancel
                askingAboutRange = False

        self.notify(f"old char: {old_char}, new char: {new_char}")
        self.stdscr.refresh()

    def cloneToNewFrame(self):
        """ Take current frame, clone it to a new one, insert it immediately after current frame """
        self.undo.push()
        if self.mov.insertCloneFrame():
            if self.appState.playbackRange[0] == 1 and \
                    self.appState.playbackRange[1] == self.mov.frameCount - 1:
                self.appState.playbackRange = (self.appState.playbackRange[0], \
                    self.appState.playbackRange[1] + 1)
        self.refresh()

    def appendEmptyFrame(self):
        self.undo.push()
        if self.mov.addEmptyFrame():
            if self.appState.playbackRange[0] == 1 and \
                    self.appState.playbackRange[1] == self.mov.frameCount - 1:
                self.appState.playbackRange = (self.appState.playbackRange[0], \
                        self.appState.playbackRange[1] + 1)
        self.refresh()

    def deleteCurrentFrame(self):
        if self.deleteCurrentFramePrompt():
            if self.appState.playbackRange[0] == 1 and \
                    self.appState.playbackRange[1] == self.mov.frameCount + 1:
                self.appState.playbackRange = (self.appState.playbackRange[0], \
                    self.appState.playbackRange[1] - 1)
        self.refresh()

    def shiftMovieRight(self):
        """ Shift all frames to the right, wrapping back around """
        if self.mov.shift_right():
            self.mov.nextFrame()
            self.mov.prevFrame()
            #self.notify("Shifted frames to the right.")
        self.refresh()

    def shiftMovieLeft(self):
        """ Shift all frames to the left, wrapping back around """
        if self.mov.shift_left():
            self.mov.nextFrame()
            self.mov.prevFrame()
            #self.notify("Shifted frames to the right.")
        self.refresh()

    def enterViewMode(self, mov=None, opts=None):
        self.statusBar.hide()
        self.stdscr.clear()
        self.cursorOff()
        old_xy = self.xy
        old_top_line = self.appState.topLine
        old_first_col = self.appState.firstCol
        self.appState.topLine = 0
        oldDrawBorders = self.appState.drawBorders  # to turn back on when done
        self.appState.playOnlyMode = True
        self.statusBar.mouseBar.hide()
        self.startPlaying(mov=mov, opts=opts)

        # Return to normal when done
        self.appState.playOnlyMode = False
        self.appState.topLine = old_top_line
        self.appState.firstCol = old_first_col
        self.xy = old_xy
        self.statusBar.show()
        self.appState.drawBorders = oldDrawBorders
        self.cursorOn()
        self.stdscr.clear()

    def move_cursor_enter(self):
        # move the cursor down
        if self.xy[0] == self.mov.sizeY - 1:
            self.addLineToCanvas()
        if self.xy[0] < self.mov.sizeY:
            self.move_cursor_down()
        self.move_cursor_home()
        self.appState.renderMouseCursor = False

    def move_cursor_pgup(self):
        # if we're at the top of the screen
        if self.xy[0] == 0: # already on first line
            if self.xy[1] > 0:  # not on first column..
                self.xy[1] = 1  # so go there
        # top of screen, but not top of file, go up a page
        elif self.xy[0] == self.appState.topLine:
            pageSize = self.realmaxY - 2
            self.xy[0] -= pageSize
            self.appState.topLine -= pageSize
            if self.xy[0] < 0:  # if we overflowed into negatives...
                self.xy[0] = 0
                self.appState.topLine = 0
        # not at top of screen at all, go to top of screen
        elif self.xy[0] > self.appState.topLine:
            self.xy[0] = self.appState.topLine
        self.appState.renderMouseCursor = False

    def move_cursor_pgdown(self):
        bottomLine = self.realmaxY - 3 + self.appState.topLine
        if bottomLine > self.mov.sizeY:
            bottomLine = self.mov.sizeY - 1
        # We're already on the last line
        if self.xy[0] == self.mov.sizeY - 1:
            if self.xy[1] > 0:  # not on first column..
                self.xy[1] = 1  # so go there
        # bottom of screen, not bottom of file, go down a page
        elif self.xy[0] == bottomLine:
            pageSize = self.realmaxY - 2
            self.xy[0] += pageSize
            self.appState.topLine += pageSize
            if self.xy[0] > self.mov.sizeY - 1:  # if we overshot the end of the file..
                self.xy[0] = self.mov.sizeY - 1
                self.appState.topLine = self.mov.sizeY - pageSize
        # middle of screen, go to bottom
        elif self.xy[0] - self.appState.topLine < bottomLine:
            self.xy[0] = bottomLine

        if self.xy[1] < self.appState.firstCol + 1:# Scrolled off screen ot the left, Need to scroll left
            self.appState.firstCol = self.xy[1] - 1

        self.appState.renderMouseCursor = False

    def move_cursor_topleft(self):
        self.appState.topLine = 0
        self.appState.firstCol = 0
        self.xy[0] = 0
        self.xy[1] = 1
        self.refresh()
        self.appState.renderMouseCursor = False

    def move_cursor_left(self):     # pressed LEFT key
        if self.xy[1] > 1:
            self.xy[1] = self.xy[1] - 1
        if self.xy[1] < self.appState.firstCol + 1:# Scrolled off screen ot the left, Need to scroll left
            self.appState.firstCol = self.xy[1] - 1
        self.appState.renderMouseCursor = False

    def move_cursor_right(self):    # pressed RIGHT key
        if self.xy[1] < self.mov.sizeX:
            self.xy[1] = self.xy[1] + 1
        #lastCol = min(mov.sizeX, self.appState.realmaxX)
        if self.xy[1] - self.appState.firstCol > self.appState.realmaxX: # scrolled off screen to the right, need to scroll right
            self.appState.firstCol = self.xy[1] - self.appState.realmaxX
        self.appState.renderMouseCursor = False

    def scroll_viewer_left(self):   # pressed LEFT key in viewer mode
        if self.appState.firstCol > 0:
            self.appState.firstCol = self.appState.firstCol - 1

    def scroll_viewer_right(self):
        # if we are already scrolled right
        last_column_shown = self.appState.firstCol + self.appState.realmaxX
        if last_column_shown > self.mov.sizeX:
            pass    # do nothing
        else:   # otherwise, scroll right one
            self.appState.firstCol += 1

    def move_cursor_up(self):   # pressed UP key
        if self.xy[0] > 0:
            self.xy[0] = self.xy[0] - 1
            if self.xy[0] - self.appState.topLine + 1 == 0 and self.appState.topLine > 0:  # if we're at the top of the screen
                self.appState.topLine -= 1   # scrolll up a line
        self.appState.renderMouseCursor = False

    def move_cursor_down(self): # pressed DOWN key
        if self.xy[0] < self.mov.sizeY - 1:
            self.xy[0] = self.xy[0] + 1 # down a line
            if self.xy[0]  - self.appState.topLine > self.realmaxY - 3: # if we're at the bottom of the screen
                self.appState.topLine += 1  # scroll down a line
        self.appState.renderMouseCursor = False

    def move_cursor_home(self):
        self.xy[1] = 1
        self.appState.firstCol = 0
        if self.xy[1] < self.appState.firstCol + 1: # Scrolled off screen ot the left, Need to scroll left
            self.appState.firstCol = self.xy[1] - 1
        self.appState.renderMouseCursor = False

    def move_cursor_end(self):
        self.xy[1] = self.mov.sizeX
        if self.xy[1] > self.appState.realmaxX: # scrolled off screen to the right, need to scroll right
            self.appState.firstCol = self.xy[1] - self.appState.realmaxX
        self.appState.renderMouseCursor = False

    def move_cursor_to_line_and_column(self, line, col):
        self.appState.topLine = line
        self.xy[0] = line
        self.xy[1] = col
        self.appState.renderMouseCursor = False

    def getDelayValue(self):
        """ Ask the user for the delay value to set for current frame, then
            set it """
        self.clearStatusLine()
        self.stdscr.nodelay(0) # wait for input when calling getch
        self.promptPrint(f"Current frame delay == {self.mov.currentFrame.delay}, new value in seconds: ")
        curses.echo()
        try:
            delayValue = float(self.stdscr.getstr())
        except ValueError:
            delayValue = -1
        curses.noecho()
        self.clearStatusLine()
        if delayValue >= 0.0 and delayValue <= 120.0: # hard limit of 0 to 120 seconds
            self.undo.push()
            self.mov.currentFrame.setDelayValue(delayValue)
        else:
            self.notify("Delay must be between 0-120 seconds.")   

    def deleteCurrentFramePrompt(self):
        self.clearStatusLine()
        self.promptPrint("Are you sure you want to delete the current frame? (Y/N) ")
        prompting = True
        while prompting:
            time.sleep(0.01)
            c = self.stdscr.getch()
            if c == 121:  # 'y'
                prompting = False
                self.undo.push()
                self.mov.deleteCurrentFrame()
                self.clearStatusLine()
                return True
            elif c == 110:    # 'n'
                prompting = False
                self.clearStatusLine()
                return False
            time.sleep(0.01)

    def killAllHumans(self):    # actually, kill all threads.
        #for thread in threading.enumerate():
        #    if thread.is_alive():
        #        thread.set()
        if self.appState.pool_executor != None:
            # Preview Exeutor thread dispatch running. Kill em
            self.appState.pool_executor.shutdown(wait=True, cancel_futures=True)

    def close_tab_modified_check(self):
        self.clearStatusLine()
        if self.appState.modified:
            self.promptPrint("Changes have not been saved! Are you sure you want to close this tab? (Y/N) " )
        else:
            return True
        prompting = True
        while prompting:
            time.sleep(0.01)
            c = self.stdscr.getch()
            if c == 121:   # 121 = y
                closing = True
                prompting = False
            elif c == 110: # 110 = n
                closing = False
                prompting = False
            time.sleep(0.01)
        self.clearStatusLine()
        return closing

    def safeQuit(self):
        self.stdscr.nodelay(0) # wait for input when calling getch
        self.clearStatusLine()
        if self.appState.modified:
            self.promptPrint("Changes have not been saved! Are you sure you want to Quit? (Y/N) " )
        else:
            self.promptPrint("Are you sure you want to Quit? (Y/N) " )
        prompting = True
        while prompting:
            time.sleep(0.01)
            c = self.stdscr.getch()
            if c == 121:   # 121 = y
                exiting = True
                prompting = False
            elif c == 110: # 110 = n
                exiting = False
                prompting = False
            time.sleep(0.01)
        self.clearStatusLine()
        if exiting:
            self.verySafeQuit()

    def set_trace(self):
        self.getReadyToSuspend()
        pdb.set_trace()
        self.resumeFromSuspend()

    def getReadyToSuspend(self):
        # save and suspend ncurses/terminal state
        curses.def_prog_mode()     # save current tty modes
        curses.endwin()

    def resumeFromSuspend(self):
        # resume ncurses/terminal state
        curses.reset_prog_mode()

    def verySafeQuit(self):
        # non-interactive part.. close out curses screen and exit.
        self.disableMouseReporting()
        curses.nocbreak()
        self.stdscr.keypad(0)
        curses.echo()
        self.disableMouse()
        curses.endwin()
        #print("Waiting for threads to die...")
        self.killAllHumans()
        #print("Done.")
        exit(0)

    def sigint_handler(self, signum, frame): # when the user inevitably presess ctrl-c
        # Attempt to give the user a fair warning
        self.clearStatusLine()
        self.window.nodelay(0) # wait for input when calling getch
        self.promptPrint("Pressed ctrl-C! Hard exit? (Changes won't be saved!) ")
        prompting = True
        while prompting:
            time.sleep(0.01)
            c = self.stdscr.getch()
            if c == 121:   # 121 = y
                exiting = True
                prompting = False
            elif c == 110: # 110 = n
                exiting = False
                prompting = False
            time.sleep(0.01)
        if not exiting:
            self.clearStatusLine()
            curses.flushinp()

        if exiting:
            # Clean up terminal, attempt to clean up threads, print stack trace, and exit.
            self.disableMouseReporting()
            curses.nocbreak()
            self.stdscr.keypad(0)
            curses.echo()
            curses.endwin()
            self.killAllHumans()
            print("User pressed ctrl-c. Exiting. Here is the execution stack:\n")
            traceback.print_stack()
            exit(0)

    def promptPrint(self, promptText):
        """ Prints prompting text in a consistent manner """
        self.addstr(self.statusBarLineNum, 0, promptText, curses.color_pair(self.appState.theme['promptColor']))

    def do_nothing(self):
        pass


    def openExportMenu(self):
        """ Show the Export menu """
        response = self.statusBar.exportPluginsMenu.showHide()
        self.statusBar.exportPluginsMenu.handler.panel.hide()

    def openAnimPluginsMenu(self):
        """ Show the Animation Plugins menu """
        response = self.statusBar.animPluginsMenu.showHide()
        self.statusBar.animPluginsMenu.handler.panel.hide()

    def openTransformMenu(self):
        response = self.statusBar.transformMenu.showHide()
        self.statusBar.transformMenu.handler.panel.hide()

    def openCursorMenu(self):
        response = self.statusBar.cursorMenu.showHide()

    def openThemesMenu(self):
        self.statusBar.themesMenu.handler.panel.show()
        response = self.statusBar.themesMenu.showHide()
        self.statusBar.settingsMenu.handler.panel.hide()

    def openUserThemesMenu(self):
        self.statusBar.userThemesMenu.handler.panel.show()
        response = self.statusBar.userThemesMenu.showHide()
        self.statusBar.settingsMenu.handler.panel.hide()

    def openSettingsMenu(self):
        """ Show the status bar's menu for settings """
        # Rebuild the theme list
        self.statusBar.initThemesMenu()
        self.appState.loadThemeList(menu=self.statusBar.themesMenu)
        self.appState.loadThemeList(menu=self.statusBar.userThemesMenu,
                                    path="~/.durdraw/")

        self.statusBar.editMenu.handler.panel.show()
        response = self.statusBar.settingsMenu.showHide()
        self.statusBar.editMenu.handler.panel.hide()

    def openEditMenu(self):
        """ Show the Edit menu """
        #self.statusBar.mainMenu.handler.panel.show()
        response = self.statusBar.editMenu.showHide()
        #self.statusBar.mainMenu.handler.panel.hide()

    def askForCharacter(self):
        self.window.nodelay(0) # wait for input when calling getch
        maxLines, maxCol = self.window.getmaxyx()
        #pdb.set_trace()
        prompting = True
        curses.flushinp()
        newChar = '\0'
        while prompting:
            #c = self.window.getch()
            c = self.window.get_wch()
            time.sleep(0.01)
            if c in [curses.KEY_F1]:
                newChar = chr(self.chMap['f1'])
                prompting = False
            elif c in [curses.KEY_F2]:
                newChar = chr(self.chMap['f2'])
                PROMPting = False
            elif c in [curses.KEY_F3]:
                newChar = chr(self.chMap['f3'])
                prompting = False
            elif c in [curses.KEY_F4]:
                newChar = chr(self.chMap['f4'])
                prompting = False
            elif c in [curses.KEY_F5]:
                newChar = chr(self.chMap['f5'])
                prompting = False
            elif c in [curses.KEY_F6]:
                newChar = chr(self.chMap['f6'])
                prompting = False
            elif c in [curses.KEY_F7]:
                newChar = chr(self.chMap['f7'])
                prompting = False
            elif c in [curses.KEY_F8]:
                newChar = chr(self.chMap['f8'])
                prompting = False
            elif c in [curses.KEY_F9]:
                newChar = chr(self.chMap['f9'])
                prompting = False
            elif c in [curses.KEY_F10]:
                newChar = chr(self.chMap['f10'])
                prompting = False
            elif c in [27, 13, curses.KEY_ENTER]:   # 27 = esc, 13 = enter, cancel
                prompting = False
            elif type(c) == str:    # Is a printable/unicode character
                if c.isprintable():
                    newChar = c
                prompting = False
            else:   # is an integer, but probably still a printable character
                try:
                    if chr(c).isprintable():
                        newChar = chr(c)
                        prompting = False
                except:
                    pass
                pass
        self.window.addstr(maxLines - 3, 0, "                                               ")
        self.refresh()
        if self.playing:
            self.stdscr.nodelay(1)
        return newChar

    def openDrawCharPicker(self):
        self.disableMouseReporting()
        self.stdscr.nodelay(0)
        #if self.appState.debug: self.notify(f"Loading character picker.")
        self.statusBar.drawCharPicker.pickChar()
        #if self.appState.debug: self.notify(f"Closing character picker.")
        #self.statusBar.toolMenu.handler.panel.hide()
        #self.statusBar.mainMenu.showHide()
        if self.playing:
            self.stdscr.nodelay(1)

    def openMainMenu(self):
        self.openMenu("File")

    def openAnimMenu(self):
        self.openMenu("Anim")

    def openMouseToolsMenu(self):
        self.openMenu("Mouse Tools")

    def setCursorModeAnimBrushBar(self):
        last_cursor_mode = self.appState.cursorMode
        self.setCursorModeAnimBrush()
        if self.appState.cursorMode != last_cursor_mode:
            self.highlight_mouse_mode()

    def setCursorModePaintBar(self):
        last_cursor_mode = self.appState.cursorMode
        self.setCursorModePaint()
        if self.appState.cursorMode != last_cursor_mode:
            self.highlight_mouse_mode()

    def setCursorModeAnimBrush(self):
        self.clearStatusLine()
        if not self.appState.animBrush.is_set():
            message = "No animation brush set. Use selection tool to make one"
            self.notify(message)
            return False
        self.promptPrint("Animation Brush: (L)oop mode, or (C)lone mode? [L] ")
        prompting = True
        while prompting:
            time.sleep(0.01)
            c = self.stdscr.getch()
            if c in [ord('l'), curses.KEY_ENTER]:   # 121 = y
                self.appState.animBrush.set_mode("loop")
                prompting = False
            if c == ord('c'):
                self.appState.animBrush.set_mode("clone")
                prompting = False
            elif c == 27: # 27 == esc, cancel
                prompting = False
                return False
            time.sleep(0.01)
        self.clearStatusLine()
        self.statusBar.setCursorModeAnimBrush()

    def setCursorModePaint(self):
        if self.appState.brush == None:
            self.notify("No brush set. Please use select tool to make one before using Paint.")
        else:
            self.statusBar.setCursorModePaint()

    def openMenu(self, current_menu: str):
        menu_open = True
        self.stdscr.nodelay(0) # wait for input when calling getch

        cmode = self.appState.cursorMode
        #if cmode == "Draw" or cmode == "Paint":
        self.disableMouseReporting()

        if not self.statusBar.toolButton.hidden:
            self.drawStatusBar()
        response = "Right"
        if self.playing:
            menus = ["File"]
        else:
            menus = ["File", "Edit", "Anim", "Mouse Tools"]
        #fail_count = 0  # debug
        while menu_open:
            if current_menu == "File":
                #response = self.statusBar.menuButton.on_click()
                self.statusBar.menuButton.become_selected()
                response = self.statusBar.mainMenu.showHide()
                self.statusBar.menuButton.draw()    # redraw as unselected/not-inverse
            if current_menu == "Edit":
                #response = self.statusBar.menuButton.on_click()
                self.statusBar.editButton.become_selected()
                response = self.statusBar.editMenu.showHide()
                self.statusBar.editButton.draw()    # redraw as unselected/not-inverse
            elif current_menu == "Mouse Tools":
                self.statusBar.toolButton.become_selected()
                response = self.statusBar.toolMenu.showHide()
                #response = self.statusBar.mouseBarMenu.showHide()
                self.statusBar.toolButton.draw()    # redraw as unselected/not-inverse
            elif current_menu == "Anim":
                #response = self.statusBar.toolButton.on_click()
                self.statusBar.animButton.become_selected()
                response = self.statusBar.animMenu.showHide()
                self.statusBar.animButton.draw()    # redraw as unselected/not-inverse
            if response == "Close":
                menu_open = False
                #if cmode == "Draw" or cmode == "Paint":
                #    self.enableMouseReporting()
                #self.hardRefresh()
            elif response == "Right":
                # if we're at the rightmost menu
                if menus.index(current_menu) == len(menus) - 1:
                    current_menu = menus[0] # circle back around
                else:
                    next_menu_index = menus.index(current_menu) + 1
                    current_menu = menus[next_menu_index]
            elif response == "Left":
                # If we're at the leftmose menu
                if menus.index(current_menu) == 0:
                    next_menu_index = len(menus) - 1
                    current_menu = menus[next_menu_index]
                else:
                    next_menu_index = menus.index(current_menu) - 1
                    current_menu = menus[next_menu_index]
            #fail_count += 1 # debug
            #if fail_count > 3:
            #    pdb.set_trace()
        #if cmode == "Draw" or cmode == "Paint":
        #    self.enableMouseReporting()
        #self.hardRefresh()
        if self.playing:
            self.stdscr.nodelay(1)

    def openExamples(self):
        self.openFromMenu(examples=True)

    def openFromMenu(self, examples=False):
        #self.stdscr.nodelay(0) # wait for input when calling getch
        self.disableMouseReporting()
        self.clearStatusLine()
        if self.appState.modified:
            self.promptPrint("Changes have not been saved! Are you sure you want to load another file? (Y/N) ")
            prompting = True
            while prompting:
                time.sleep(0.01)
                c = self.stdscr.getch()
                if c == 121:   # 121 = y
                    prompting = False
                elif c == 110 or c == 27: # 110 == n, 27 == esc
                    prompting = False
                    return False
                time.sleep(0.01)
            self.clearStatusLine()

        self.promptPrint("Loading...")
        self.refresh()
        if examples:
            load_filename, uri_type = self.openFilePicker(examples=True)
        else:
            load_filename, uri_type = self.openFilePicker()
        if uri_type == "remote":   # Remote URL, from 16colo.rs
            self.loadRemoteFile(load_filename)
                

        elif uri_type == "local" and load_filename != False:   # if not False lol
            self.clearCanvas(prompting=False)
            self.loadFromFile(load_filename, 'dur')
            self.move_cursor_topleft()
            self.stdscr.clear()
            self.hardRefresh()

        elif load_filename == False:    # User hit Esc out of the file picker
            return False

    def getTempDirectoryOptions(self):
        prefix = os.environ.get("PREFIX")
        if prefix:
            termux_tmp = os.path.join(prefix, "tmp")
            if os.path.isdir(termux_tmp):
                return {"dir": termux_tmp}
        return {}

    def loadRemoteFile(self, url):
        #self.notify(f"url: {url}")
        if not url:
            self.notify("There was an error downloading the file: no URL found")
            return False
        try:
            with urllib.request.urlopen(url) as response:
                file_data = response.read()
        except urllib.request.HTTPError as E:
            self.notify(f"There was an error downloading the file: {E.code}")
            return False
        except urllib.error.URLError as E:
            self.notify(f"There was an error downloading the file: {E.reason}")
            return False

        with tempfile.TemporaryDirectory(**self.getTempDirectoryOptions()) as temp_path:
            url_path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
            filename = pathlib.Path(url_path).name or "download.ans"
            load_filename = os.path.join(temp_path, filename)
            with open(load_filename, mode='wb') as fp:
                fp.write(file_data)

            self.clearCanvas(prompting=False)
            self.loadFromFile(load_filename, 'dur')
            self.appState.curOpenFileName = filename
            self.move_cursor_topleft()
            self.stdscr.clear()
            self.hardRefresh()
            self.appState.fileShortPath = url
            self.appState.remote_url = url
        return True

    def toggleColorScrolling(self):
        self.appState.scrollColors = not self.appState.scrollColors

    def toggleSideBar(self):
        if self.appState.sideBarEnabled:
            self.appState.sideBarEnabled = False
            self.statusBar.colorPicker.hide()
            if self.appState.colorMode == "16":
                self.statusBar.colorPicker_bg_16.hide()
        else:
            self.appState.sideBarEnabled = True
            #if self.appState.colorMode == "256":
            self.statusBar.colorPicker.show()
            if self.appState.colorMode == "16":
                self.statusBar.colorPicker_bg_16.show()
        

    def showCharSetPicker(self):
        set_list = self.appState.userCharSets + ["Durdraw Default"]
        block_list = self.appState.unicodeBlockList.copy()

        for set_name in set_list:
            block_list.insert(0, set_name)
        
        # draw ui
        selected_item_number = 0
        current_line_number = 0
        search_string = ""
        mask_all = False
        top_line = 0    # topmost viewable line, for scrolling
        prompting = True
        # Turn on keyboard buffer waiting here, if necessary..
        self.stdscr.nodelay(0)
        self.stdscr.clear()
        self.cursorOff()
        while prompting:
            # draw list of files from top of the window to bottom
            realmaxY,realmaxX = self.realstdscr.getmaxyx()
            page_size = realmaxY - 4
            current_line_number = 0
            if selected_item_number > top_line + page_size-1 or selected_item_number < top_line: # item is off the screen
                top_line = selected_item_number - int(page_size-3) # scroll so it's at the bottom
            for blockname in block_list:
                if current_line_number >= top_line and current_line_number - top_line < page_size:  # If we're within screen size
                    currentActiveSet = False
                    if blockname == self.appState.characterSet:     # currently used character set
                        currentActiveSet = True
                        block_label = f"{block_list[current_line_number]} *"
                    elif self.appState.characterSet == "Unicode Block" and blockname == self.appState.unicodeBlock:
                        currentActiveSet = True
                        block_label = f"{block_list[current_line_number]} *"
                    else:
                        block_label = block_list[current_line_number]
                    if  selected_item_number == current_line_number:    # if block is selected
                        self.addstr(current_line_number - top_line, 0, block_label, curses.A_REVERSE)

                        if block_list[current_line_number] not in set_list: # if it's a unicode block...
                            # Draw inline preview characters for the set
                            #previewCharMap = durchar.load_unicode_block(block_list[selected_item_number])
                            previewCharMap = durchar.load_unicode_block(block_list[current_line_number])
                            previewChars = ''
                            maxChars = 60   # number of preview characters to load
                            totalChars = 0
                            previewOffset = len(block_label) + 2    # column to display preview characters at
                            for miniMap in previewCharMap:  # for all characters in this block...
                                for key in miniMap:
                                    if totalChars <= maxChars:  # If we're within range,
                                        previewChars += chr(miniMap[key])   # add to the preview string
                                    totalChars += 1
                            try:
                                pass
                                self.addstr(current_line_number - top_line, previewOffset, previewChars)
                            except Exception as E:
                                pass

                    else:   # print a block that isn't currently selected
                        if block_list[current_line_number] in set_list:
                            # Durdraw custom character set (like durdraw default), not a Unicode block
                            if currentActiveSet:     # currently used character set
                                self.addstr(current_line_number - top_line, 0, block_label, curses.color_pair(self.appState.theme['menuTitleColor']) | curses.A_BOLD)
                            else:
                                self.addstr(current_line_number - top_line, 0, block_label, curses.color_pair(self.appState.theme['menuTitleColor']))
                        else:
                            if currentActiveSet:
                                self.addstr(current_line_number - top_line, 0, block_label, curses.color_pair(self.appState.theme['promptColor']) | curses.A_BOLD)
                            else:
                                self.addstr(current_line_number - top_line, 0, block_label, curses.color_pair(self.appState.theme['promptColor']))

                            # Draw inline preview characters for the set
                            #previewCharMap = durchar.load_unicode_block(block_list[selected_item_number])
                            previewCharMap = durchar.load_unicode_block(block_list[current_line_number])
                            previewChars = ''
                            maxChars = 60   # number of preview characters to load
                            totalChars = 0
                            previewOffset = len(block_label) + 2    # column to display preview characters at
                            for miniMap in previewCharMap:  # for all characters in this block...
                                for key in miniMap:
                                    if totalChars <= maxChars:  # If we're within range,
                                        previewChars += chr(miniMap[key])   # add to the preview string
                                    totalChars += 1
                            try:
                                pass
                                self.addstr(current_line_number - top_line, previewOffset, previewChars)
                            except Exception as E:
                                pass

                current_line_number += 1

            if search_string != "":
                self.addstr(realmaxY - 2, 0, f"search: ")
                self.addstr(realmaxY - 2, 8, f"{search_string}", curses.color_pair(self.appState.theme['menuItemColor']))
            # print preview characters
            errorLoadingBlock = False
            if block_list[selected_item_number] in set_list:    # not a unicode block
                errorLoadingBlock = False
                name = block_list[selected_item_number]
                self.addstr(realmaxY - 1, 0, f"Character set: {name}")
                if name != "Durdraw Default":
                    # Load charater map and draw preview
                    previewCharMap = durchar.load_charmap_file(self.appState.userCharSetFiles[name], self.appState)
                    previewChars = "Preview: "
                    maxChars = 100
                    totalChars = 0
                    for miniMap in previewCharMap:  # for all characters in this block...
                        for key in miniMap:
                            if totalChars <= maxChars:  # If we're within range,
                                previewChars += chr(miniMap[key])   # add to the preview string
                            totalChars += 1 
                    try:
                        self.addstr(realmaxY - 4, 0, previewChars)
                        errorLoadingBlock = False
                    except Exception as E:
                        errorLoadingBlock = True
            else:
                previewCharMap = durchar.load_unicode_block(block_list[selected_item_number])
                self.addstr(realmaxY - 1, 0, f"Unicode block: {block_list[selected_item_number]}")
                previewChars = "Preview: "
                maxChars = 100
                totalChars = 0
                for miniMap in previewCharMap:  # for all characters in this block...
                    for key in miniMap:
                        if totalChars <= maxChars:  # If we're within range,
                            previewChars += chr(miniMap[key])   # add to the preview string
                        totalChars += 1 
                try:
                    self.addstr(realmaxY - 4, 0, previewChars)
                    errorLoadingBlock = False
                except Exception as E:
                    errorLoadingBlock = True
                    self.addstr(realmaxY - 4, 0, "Cannot load this block")

            self.stdscr.refresh()
            c = self.stdscr.getch()
            self.stdscr.clear()
            if c == curses.KEY_LEFT:
                pass
            elif c == curses.KEY_RIGHT:
                pass
            elif c == curses.KEY_UP:
                # move cursor up
                if selected_item_number > 0:
                    if selected_item_number == top_line and top_line != 0:
                        top_line -= 1
                    selected_item_number -= 1
                pass
            elif c == curses.KEY_DOWN:
                if selected_item_number < len(block_list) - 1:
                    # move cursor down
                    selected_item_number += 1
                    # if we're at the bottom of the screen...
                    if selected_item_number - top_line == page_size and top_line < len(block_list) - page_size:
                        top_line += 1
            elif c in [339, curses.KEY_PPAGE]:  # page up
                if selected_item_number - top_line > 0:  # first go to the top of the page
                    selected_item_number = top_line
                else:   # if already there, go up a full page
                    selected_item_number -= page_size
                    top_line -= page_size 
                # correct any overflow
                if selected_item_number < 0:
                    selected_item_number = 0
                if top_line < 0:
                    top_line = 0
            elif c in [338, curses.KEY_NPAGE]:  # page down
                if selected_item_number - top_line < page_size - 1: # first go to bottom of the page
                    selected_item_number = page_size + top_line - 1
                else:   # if already there, go down afull page
                    selected_item_number += page_size
                    top_line += page_size
                # correct any overflow
                if selected_item_number >= len(block_list):
                    selected_item_number = len(block_list) - 1
                if top_line >= len(block_list):
                    top_line = len(block_list) - page_size
            elif c in [339, curses.KEY_HOME]:  # 339 = home
                selected_item_number = 0
                top_line = 0
            elif c in [338, curses.KEY_END]:   # 338 = end
                selected_item_number = len(block_list) - 1
                top_line = selected_item_number - page_size + 1
                if top_line < 0:    # for small file lists
                    top_line = 0
            elif c in [13, curses.KEY_ENTER]:
                if errorLoadingBlock:
                    pass
                elif block_list[selected_item_number] in set_list:
                    # Durdraw character set selected. Set it
                    name = block_list[selected_item_number]
                    self.charMapNumber = 0
                    if name in self.appState.userCharSets:
                        self.loadCharsetFile(self.appState.userCharSetFiles[name])
                    else:   # Not a custom file. Probably DurDraw Default.
                        self.setCharacterSet(block_list[selected_item_number])
                        #self.appState.characterSet = block_list[selected_item_number]
                        self.initCharSet()
                    self.stdscr.clear()
                    prompting = False
                else:
                    # Unicode block selected.
                    self.appState.characterSet = "Unicode Block"
                    self.charMapNumber = 0
                    self.appState.unicodeBlock = block_list[selected_item_number]
                    self.setUnicodeBlock(block=self.appState.unicodeBlock)
                    self.stdscr.clear()
                    prompting = False
                    #pdb.set_trace()
                    #full_path = f"{current_directory}/{block_list[selected_item_number]}"
                    #return full_path
            elif c == 27:   # esc key
                if search_string != "":
                    search_string = ""
                else:
                    self.stdscr.clear()
                    prompting = False
                    if self.playing:
                        self.stdscr.nodelay(1)
                    self.cursorOn()
                    return False
            elif c in [' curses.KEY_BACKSPACE', 263, 127]: # backspace
                if search_string != "":
                    # if string is not empty, remove last character
                    search_string = search_string[:len(search_string)-1]
            elif c == curses.KEY_MOUSE:
                try:
                    _, mouseCol, mouseLine, _, mouseState = curses.getmouse()
                except:
                    pass
                if mouseState in [curses.BUTTON1_CLICKED, curses.BUTTON1_PRESSED, curses.BUTTON1_DOUBLE_CLICKED]:
                    self.pressingButton = False
                    if self.pushingToClip:
                        self.pushingToClip = False
                    if mouseLine < realmaxY - 4:     # above the 'status bar,' in the file list
                        if mouseLine < len(block_list) - top_line:   # clicked item line
                            if mouseCol < len(block_list[top_line+mouseLine]): # clicked within item width
                                selected_item_number = top_line+mouseLine
                                if mouseState == curses.BUTTON1_DOUBLE_CLICKED:

                                    if block_list[selected_item_number] in set_list:
                                        # Durdraw character set selected. Set it
                                        name = block_list[selected_item_number]
                                        self.charMapNumber = 0
                                        if name in self.appState.userCharSets:
                                            self.loadCharsetFile(self.appState.userCharSetFiles[name])
                                        else:   # Not a custom file. Probably DurDraw Default.
                                            self.setCharacterSet(block_list[selected_item_number])
                                            #self.appState.characterSet = block_list[selected_item_number]
                                            self.initCharSet()
                                        self.stdscr.clear()
                                        prompting = False


                                    else:   # clicked a unicode block
                                        self.appState.characterSet = "Unicode Block"
                                        self.charMapNumber = 0
                                        self.setUnicodeBlock(block=block_list[selected_item_number])
                                        self.stdscr.clear()
                                        prompting = False
                    #if mouseLine == realmaxY - 4:    # on the button bar
                    #    if mouseCol in range(0,3):  # clicked [X] All
                    #        if mask_all:
                    #            mask_all = False
                    #            masks = default_masks
                    #        else:
                    #            mask_all = True
                    #            masks = ['*.*']
                        # update file list

                if not self.appState.hasMouseScroll:
                    curses.BUTTON5_PRESSED = 0
                    curses.BUTTON4_PRESSED = 0 
                try:
                    curses.BUTTON5_PRESSED
                except:
                    curses.BUTTON5_PRESSED = 0
                try:
                    curses.BUTTON4_PRESSED
                except:
                    curses.BUTTON4_PRESSED = 0
                if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                    # scroll up
                    # if the item isn't at the top of teh screen, move it up
                    if selected_item_number > top_line:
                        selected_item_number -= 1
                    elif top_line > 0:
                        top_line -= 1
                elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                    # scroll down 
                    if selected_item_number < len(block_list) - 1:
                        selected_item_number += 1
                        if selected_item_number == len(block_list) - top_line:
                            top_line += 1
            else: # add to search string
                search_string += chr(c)
                search_string = search_string.lower()   # case insensitive search
                for blockname in block_list:  # search list for search_string
                    # prioritize unicode block names for some reason
                    if blockname not in set_list and blockname.lower().startswith(search_string):
                        selected_item_number = block_list.index(blockname)
                        break   # stop at the first match
                    # then search character sets
                    elif blockname in set_list and blockname.lower().startswith(search_string):
                        selected_item_number = block_list.index(blockname)
                        break   # stop at the first match
                    # Finally if nothing begins with the search string, see if
                    # any items contain the search string
                    elif search_string in blockname.lower():
                        selected_item_number = block_list.index(blockname)
                        break   # stop at the first match
        self.cursorOn()

    def sixteenc_update_diz_cache_start_thread(self, year):
        #if self.diz_caching_thread == None:
        #    self.diz_caching_thread = threading.Thread(target=self.sixteenc_update_diz_cache, args=(year,))
        #if self.diz_caching_thread.is_alive():
        if year in self.appState.sixteenc_cached_years:
            # Thread already ran or running
            return False
        new_caching_thread = threading.Thread(target=self.sixteenc_update_diz_cache, args=(year,), daemon = True)
        new_caching_thread.daemon = True
        new_caching_thread.start()

    def sixteenc_cache_diz_for_pack(self, pack):
        self.thread_update_user("Downloading previews... 1")
        pack_files = self.sixteenc_api.list_files_for_pack(pack)
        #self.notify(f"pack: {pack}, pack_files: {pack_files}")
        if pack_files != False:
            preview_filename=None
            for name in pack_files:
                if name.lower() == "file_id.ans":
                    preview_filename = name
                elif name.lower() == "file_id.diz" and preview_filename == None:
                    preview_filename = name
            if preview_filename == None:
                url = None
            else:
                url = self.sixteenc_api.get_url_for_file(pack, preview_filename)
            #pdb.set_trace()
        if url != None and url != '':   # success
            #self.notify(f"preview URL: {url}")
            try:
                with urllib.request.urlopen(url) as response:
                    file_data = response.read()
            except urllib.request.HTTPError:
                #self.notify(f"There was an error downloading: {url}")a
                pass
                #return False
        else:
            pass
        if file_data != None:
            decoded_data = file_data.decode('cp437')
            load_width = 44     # file_id.diz width

            ## Figure out if width/height is in sauce. If so, use that
            file_sauce = dursauce.SauceParser()    # empty sauce
            file_sauce.parse_blob(file_data)
            #self.notify(f"Sauce, pack: {pack}, filename: {preview_filename}, width: {file_sauce.width}", wait_time=100)
            if file_sauce.width != None:
                if file_sauce.width > 0 and file_sauce.width < load_width:
                    load_width = file_sauce.width
                elif file_sauce.width > load_width:
                    load_width = file_sauce.width

            diz_frame = dur_ansiparse.parse_ansi_escape_codes(file_data, filename = None, appState=self.appState, caller=self, debug=self.appState.debug, maxWidth=load_width)
            self.appState.sixteenc_dizcache[pack] = diz_frame
    #time.sleep(0.50)    # sleep for 1/2 second betwewen each pack, to prevent throttling

    def thread_update_user(self, message):
        # print status update
        progress_string = message
        progress_column = self.appState.realmaxX - len(progress_string)   # anchor right
        progress_line = self.appState.realmaxY  # bottom
        #self.addstr(progress_line, progress_column, progress_string, curses.color_pair(self.appState.theme['menuItemColor']))
        #self.notify(progress_string, wait_time=0)
        #self.stdscr.refresh()

    def sixteenc_update_diz_cache(self, year):
        """ cache file_id.diz files for the packs in a given year.
          Populate self.appState.sixteenc_dizcache with {"packname": diz_data_frame}
          diz_data_frame is type Dur Frame
        """

        # print status update
        #self.thread_update_user("Downloading previews... 2")

        url = None
        file_data = None
        preview_mov = None
        packs = []  #packs to cache

        if year in self.appState.sixteenc_cached_years:
            return False
        else:
            self.appState.sixteenc_cached_years.append(year)

        # Get list of packs for given year from 16c
        year_packs = self.sixteenc_api.list_packs_for_year(year)
        if year_packs == False:
            # There was a problem getting the packs. HTTP error
            return False
        # For each pack in the returned list, see if self.appState.sixteenc_dizcache has
        # the pack as a key.
        # If not, download the file_id.diz and populate self.appState.sixteenc_dizcache.
        for pack in year_packs:
            if pack not in self.appState.sixteenc_dizcache:
                packs.append(pack)

        # Launch concurrent threads for downloading diz files in parallel
        max_threads = 10
        with ThreadPoolExecutor(max_workers=max_threads) as self.appState.pool_executor:
            res = self.appState.pool_executor.map(self.sixteenc_cache_diz_for_pack, packs, timeout=15)
            #for r in res:
            #    print(r.status_code)

    def localFileSortKey(self, current_directory, name):
        clean_name = name.rstrip(os.path.sep)
        sort_by = "name"
        if getattr(self.appState, "usingDirMode", False):
            sort_by = getattr(self.appState, "dirSort", "name")
        if sort_by == "size":
            try:
                return (-os.path.getsize(os.path.join(current_directory, clean_name)), clean_name.lower())
            except OSError:
                return (0, clean_name.lower())
        if sort_by == "mtime":
            try:
                return (-os.path.getmtime(os.path.join(current_directory, clean_name)), clean_name.lower())
            except OSError:
                return (0, clean_name.lower())
        return (clean_name.lower(),)

    def sortLocalNames(self, current_directory, names):
        return sorted(names, key=lambda name: self.localFileSortKey(current_directory, name))

    def getLocalFolders(self, current_directory, include_hidden=False):
        patterns = [".*/", "*/"] if include_hidden else ["*/"]
        folders = []
        for pattern in patterns:
            folders += filter(os.path.isdir, glob.glob(os.path.join(current_directory, pattern)))
        folder_names = []
        for path_string in folders:
            folder_names.append(os.path.sep.join(path_string.split(os.path.sep)[-2:]))
        return ["../"] + self.sortLocalNames(current_directory, folder_names)

    def localFileMatchesMasks(self, name, masks):
        for mask in masks:
            if fnmatch.fnmatch(name.lower(), mask.lower()):
                return True
        return False

    def getLocalFileNames(self, current_directory, masks, include_hidden=False):
        matched_files = []
        if getattr(self.appState, "flattenDirs", False):
            for root, dirs, files in os.walk(current_directory):
                if not include_hidden:
                    dirs[:] = [dirname for dirname in dirs if not dirname.startswith(".")]
                for filename in files:
                    if self.localFileMatchesMasks(filename, masks):
                        full_path = os.path.join(root, filename)
                        matched_files.append(os.path.relpath(full_path, current_directory))
        else:
            for filename in os.listdir(current_directory):
                full_path = os.path.join(current_directory, filename)
                if self.localFileMatchesMasks(filename, masks) and os.path.isfile(full_path):
                    matched_files.append(filename)
        return self.sortLocalNames(current_directory, matched_files)

    def getLocalFileList(self, current_directory, masks, include_hidden=False):
        folders = []
        if not getattr(self.appState, "flattenDirs", False):
            folders = self.getLocalFolders(current_directory, include_hidden=True)
        return folders + self.getLocalFileNames(current_directory, masks, include_hidden=include_hidden), folders

    def setLocalPlayQueue(self, current_directory, file_list, folders, selected_name):
        selected_path = os.path.join(current_directory, selected_name)
        play_queue = []
        for name in file_list:
            if name in folders:
                continue
            full_path = os.path.join(current_directory, name)
            if os.path.isfile(full_path):
                play_queue.append(full_path)
        self.appState.play_queue = play_queue
        self.appState.play_queue_auto_advance = False
        self.appState.play_queue_direction = 0
        try:
            self.appState.play_queue_position = play_queue.index(selected_path)
        except ValueError:
            self.appState.play_queue_position = None

    def setSixteenColorsPlayQueue(self, pack, file_list, folders, selected_name):
        selected_item = ("16colo.rs", pack, selected_name)
        play_queue = []
        for name in file_list:
            if name in folders:
                continue
            play_queue.append(("16colo.rs", pack, name))
        self.appState.play_queue = play_queue
        self.appState.play_queue_auto_advance = False
        self.appState.play_queue_direction = 0
        try:
            self.appState.play_queue_position = play_queue.index(selected_item)
        except ValueError:
            self.appState.play_queue_position = None

    def filterFileNames(self, names, masks):
        matched_files = []
        for file in names:
            for mask in masks:
                if fnmatch.fnmatch(file.lower(), mask.lower()):
                    matched_files.append(file)
                    break
        return matched_files

    def buildSixteenColorsFileList(self, folders, names, masks):
        return list(folders) + sorted(self.filterFileNames(names, masks))

    def findLocalFiles(self, current_directory, folders, masks, include_hidden=False):
        # update file list
        self.log.debug('finding local files!!!', {'current_directory': current_directory, 'folders': folders, 'masks': masks})
        if self.appState.sixteenc_browsing:
            return list(folders)
        else:
            file_list = list(folders) + self.getLocalFileNames(current_directory, masks, include_hidden=include_hidden)
        self.log.debug('repopulated file list', {'file_list': file_list})
        return file_list

    def openFilePicker(self, examples=False):
        """ Draw UI for selecting a file to load, return the filename """
        # get file list
        self.stdscr.nodelay(0) # wait for input when calling getch
        self.disableMouseReporting()
        self.cursorOff()
        folders =  ["../"]
        default_masks = DEFAULT_LOAD_FILE_MASKS
        masks = default_masks
        matched_files = []
        file_list = []
        preview_mov = None
        old_color_mode = self.appState.colorMode    # in case we switch while file picker is open
        #self.selected_item_number = 0
        self.sixteenc_api = None

        # set correct color mode for initial picker opening
        if examples:
            self.appState.sixteenc_browsing = False
            self.selected_item_number = 0
        if self.appState.sixteenc_browsing:
            if self.appState.colorMode != "16":
                self.switchTo16ColorMode()
        elif not self.appState.sixteenc_browsing:
            # IF we aren't in the original mode, switch back
            if old_color_mode != self.appState.colorMode:
                if old_color_mode == "256":
                    self.switchTo256ColorMode()

        # Set the directory listing for local files
        examples_path = pathlib.Path(__file__).parent.joinpath("examples/")
        if examples:
            current_directory = examples_path
        else:
            if self.appState.workingLoadDirectory: 
                if os.path.exists(self.appState.workingLoadDirectory):
                    current_directory = self.appState.workingLoadDirectory
                else:
                    current_directory = os.getcwd()
            else:
                current_directory = os.getcwd()

        if not self.appState.sixteenc_browsing:
            file_list, folders = self.getLocalFileList(current_directory, masks)
            if examples:
                folders = [folder for folder in folders if folder != "../"]
                file_list = [name for name in file_list if name != "../"]
        elif self.appState.sixteenc_browsing:
            self.sixteenc_api = SixteenColorsAPI()
            if self.sixteenc_years == None:
                self.sixteenc_years = self.sixteenc_api.list_years()
            # Set the initial listing/UI for 16colo.rs browsing
            if self.sixteenc_levels[self.sixteenc_level] == "root":
                self.appState.sixteenc_year = None
                sixteenc_packs = None
                folders = self.sixteenc_years
                file_list = []
                full_file_list = file_list
                search_files_list = file_list
                matched_files = search_files_list

            elif self.sixteenc_levels[self.sixteenc_level] == "year":
                sixteenc_packs = self.sixteenc_api.list_packs_for_year(self.appState.sixteenc_year)
                folders = ['../'] + sixteenc_packs
                #file_list = folders
                file_list = []
                file_list += folders
                full_file_list = file_list
                search_files_list = file_list

            elif self.sixteenc_levels[self.sixteenc_level] == "pack":
                sixteenc_files = self.sixteenc_api.list_files_for_pack(self.appState.sixteenc_pack)
                folders = ['../']
                file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                full_file_list = file_list
                search_files_list = file_list



        if not self.appState.sixteenc_browsing and file_list == []:
            for dirname in folders:
                file_list.append(dirname)

        file_list += self.sortLocalNames(current_directory, matched_files)

        # stash away file list so we can use it for search, and pop it back
        # in when user hits esc
        full_file_list = file_list
        black_frame = durmovie.Frame(80, 25)  # easy way to clear parts of the screen?

        # draw ui
        #self.selected_item_number = 0
        current_line_number = 0
        search_string = ''
        mask_all = False
        #tabbed = False
        #sections = ["main", "showall", "sixteenc"]  # Different sections of the UI we can tab through
        sections = ["main", "showall"]
        if self.appState.sixteenc_available:
            sections.append("sixteenc")
        current_section = 0
        show_modtime = True     # show a column for file modified times
        top_line = 0    # topmost viewable line, for scrolling
        showall_column = 0  # column for [X] Show All Files checkbox
        sixteen_column = 21 # Column for [X] 16colo.rs Archive
        prompting = True
        # Turn on keyboard buffer waiting here, if necessary..
        self.stdscr.nodelay(0)
        self.stdscr.clear()

        # stuff for 16colo.rs - caches to avoid hitting API repeatedly
        sixteenc_packs = []
        sixteenc_files = [] # cache for current file listing
        sixteenc_current_file = None

        while prompting:

            #file_list = []
            #full_file_list = []
            # If we need to cache 16c years, make it so.
            if self.appState.sixteenc_browsing:
                show_modtime = False
                # If there's no 16c cache, make a new API object and cache the years
                if self.sixteenc_api == None:
                    self.sixteenc_api = SixteenColorsAPI()
                if self.sixteenc_years == None:
                    self.sixteenc_years = self.sixteenc_api.list_years()
                # If we aren't in a year, then populate the directory list with years
                if self.appState.sixteenc_year == None:
                    # We are at the top level, so list the years.
                    folders = ["../"]
                    folders += self.sixteenc_years
                    file_list = self.sixteenc_years
                    full_file_list = file_list

            # Set search matching
            #filtered_list = [item for item in full_file_list if search_string.lower() in item.lower()]
            if search_string != '':
                file_list = [item for item in full_file_list if search_string.lower() in item.lower()]
                if len(file_list) == 0:
                    file_list = ["../"]
            else:
                file_list = full_file_list

            # draw list of files from top of the window to bottom
            realmaxY,realmaxX = self.realstdscr.getmaxyx()
            page_size = realmaxY - 4
            current_line_number = 0
            file_column_number = 0
            if show_modtime:
                file_column_number = 20
            if self.selected_item_number > top_line + page_size-1 or self.selected_item_number < top_line: # item is off the screen
                top_line = self.selected_item_number - int(page_size-3) # scroll so it's at the bottom
            # remove any files we can't open
            if not self.appState.sixteenc_browsing:
                for filename in file_list:
                    full_path = f"{current_directory}/{filename}"
                    try:
                        file_modtime_string = durfile.get_file_mod_date_time(full_path)
                    except FileNotFoundError:   # Probably a dead symlink.
                        # Access problems. Remove from list.
                        file_list = [item for item in file_list if filename not in item]

            for filename in file_list:
                if current_line_number >= top_line and current_line_number - top_line < page_size:  # If we're within screen size
                    if  self.selected_item_number == current_line_number and sections[current_section] == "main":    # if file is selected
                        if file_list[current_line_number] in folders:
                            self.addstr(current_line_number - top_line, 0, file_list[current_line_number], curses.A_REVERSE)
                        else:
                            # not a folder, print modified column
                            if show_modtime and not self.appState.sixteenc_browsing:
                                full_path = f"{current_directory}/{file_list[current_line_number]}"
                                file_modtime_string = durfile.get_file_mod_date_time(full_path)
                                self.addstr(current_line_number - top_line, 0, file_modtime_string, curses.color_pair(self.appState.theme['menuItemColor']))
                            self.addstr(current_line_number - top_line, file_column_number, file_list[current_line_number], curses.A_REVERSE)
                    else:
                        if file_list[current_line_number] in folders:
                            if file_list[current_line_number] in self.appState.sixteenc_dizcache and self.appState.sixteenc_browsing:
                                # file_id has been downloaded, so draw in bold
                                self.addstr(current_line_number - top_line, 0, file_list[current_line_number], curses.color_pair(self.appState.theme['menuTitleColor']) | curses.A_BOLD)
                            else:
                                self.addstr(current_line_number - top_line, 0, file_list[current_line_number], curses.color_pair(self.appState.theme['menuTitleColor']))
                        else:
                            if show_modtime and self.appState.sixteenc_browsing == False:
                                full_path = f"{current_directory}/{file_list[current_line_number]}"
                                file_modtime_string = durfile.get_file_mod_date_time(full_path)
                                self.addstr(current_line_number - top_line, 0, file_modtime_string, curses.color_pair(self.appState.theme['menuItemColor']))
                            self.addstr(current_line_number - top_line, file_column_number, file_list[current_line_number], curses.color_pair(self.appState.theme['promptColor']))
                current_line_number += 1

            if mask_all:
                if sections[current_section] == "showall":
                    self.addstr(realmaxY - 4, showall_column, f"[X]", curses.A_REVERSE)
                else:
                    self.addstr(realmaxY - 4, showall_column, f"[X]", curses.color_pair(self.appState.theme['clickColor']))
            else:
                if sections[current_section] == "showall":
                    self.addstr(realmaxY - 4, showall_column, f"[ ]", curses.A_REVERSE)
                else:
                    self.addstr(realmaxY - 4, showall_column, f"[ ]", curses.color_pair(self.appState.theme['clickColor']))
            self.addstr(realmaxY - 4, showall_column + 4, f"Show All Files", curses.color_pair(self.appState.theme['menuItemColor']))

            if self.appState.sixteenc_available:
                if self.appState.sixteenc_browsing:
                    if sections[current_section] == "sixteenc":
                        self.addstr(realmaxY - 4, sixteen_column, f"[X]", curses.A_REVERSE)
                    else:
                        self.addstr(realmaxY - 4, sixteen_column, f"[X]", curses.color_pair(self.appState.theme['clickColor']))
                else:
                    if sections[current_section] == "sixteenc":
                        self.addstr(realmaxY - 4, sixteen_column, f"[ ]", curses.A_REVERSE)
                    else:
                        self.addstr(realmaxY - 4, sixteen_column, f"[ ]", curses.color_pair(self.appState.theme['clickColor']))
                self.addstr(realmaxY - 4, sixteen_column + 4, f"16colo.rs Archive", curses.color_pair(self.appState.theme['menuItemColor']))

            #self.addstr(realmaxY - 4, 20, f"[PGUP]", curses.color_pair(self.appState.theme['clickColor']))
            #self.addstr(realmaxY - 4, 27, f"[PGDOWN]", curses.color_pair(self.appState.theme['clickColor']))
            #self.addstr(realmaxY - 4, 36, f"[OK]", curses.color_pair(self.appState.theme['clickColor']))
            #self.addstr(realmaxY - 4, 41, f"[CANCEL]", curses.color_pair(self.appState.theme['clickColor']))
            if self.appState.sixteenc_browsing:
                self.addstr(realmaxY - 3, 0, f"Year: {self.appState.sixteenc_year}, Pack: {self.appState.sixteenc_pack}, Level: {self.sixteenc_levels[self.sixteenc_level]}", curses.color_pair(self.appState.theme['menuTitleColor']))
            else:
                self.addstr(realmaxY - 3, 0, f"Folder: {current_directory}", curses.color_pair(self.appState.theme['menuTitleColor']))
            if search_string != "":
                self.addstr(realmaxY - 2, 0, f"search: ")
                self.addstr(realmaxY - 2, 8, f"{search_string}", curses.color_pair(self.appState.theme['menuItemColor']))

            if self.selected_item_number > len(file_list) - 1:
                self.selected_item_number = 0

            self.log.debug('selected item number', {'selected_item_number': self.selected_item_number, 'n_files': len(file_list)})

            #if not self.appState.sixteenc_browsing:
            #    try:
            #        filename = file_list[self.selected_item_number]
            #    except:
            #        pdb.set_trace()
            filename = None
            if len(file_list) > 0:
                filename = file_list[self.selected_item_number]

            if self.appState.sixteenc_browsing or filename is None:
                full_path = ''
            else:
                full_path = f"{current_directory}/{file_list[self.selected_item_number]}"
                
            if filename not in folders and filename is not None :
                # read sauce, if available
                #file_sauce = dursauce.SauceParser(full_path)
                file_sauce = dursauce.SauceParser()
                file_sauce.parse_file(full_path)
                sauce_title = file_sauce.title
                sauce_author = file_sauce.author
                sauce_width = file_sauce.width
                sauce_height = file_sauce.height
                sauce_date = file_sauce.date
                sauce_year = file_sauce.year
                sauce_month = file_sauce.month
                sauce_day = file_sauce.day
                sauce_width = file_sauce.width
                sauce_height = file_sauce.height
            else:
                file_sauce = dursauce.SauceParser() # empty placeholder sauce
                sauce_title = None
                sauce_author = None
                #sauce_width = file_sauce.width
                #sauce_height = file_sauce.height

            if self.appState.sixteenc_browsing or filename is None:
                file_size = None
                file_modtime_string = ""
            else:
                file_size = os.path.getsize(full_path)
                file_modtime_string = durfile.get_file_mod_date_time(full_path)

            # display file info - format data
            file_info = f"File: {filename}, Size: {file_size}, Modified: {file_modtime_string}"
            if file_sauce.sauce_found:
                file_info = f"{sauce_title}, Artist: {sauce_author}, Date: {sauce_year}/{sauce_month}/{sauce_day}, Width: {sauce_width}, Height: {sauce_height}, Size: {file_size}" 
            # show it on screen
            self.addstr(realmaxY - 1, 0, f"{file_info}")

            if self.appState.thread_update_string != None:
                self.thread_update_user(thread_update_string)


            # If there is a preview to load, load it
            if self.appState.sixteenc_browsing:
                selected_item = file_list[self.selected_item_number]
                if self.sixteenc_levels[self.sixteenc_level] == "year":
                    # If a pack is selected, download the file_id.diz and preview it
                    if selected_item != '../':
                        if selected_item not in self.appState.sixteenc_dizcache:
                            self.drawFrame(frame=black_frame, col_offset=40, preview=True)
                            #pass
                            #self.stdscr.clear()
                            #self.stdscr.refresh()
                            #self.sixteenc_update_diz_cache(self.appState.sixteenc_year)
                        if selected_item in self.appState.sixteenc_dizcache:
                            preview_frame = self.appState.sixteenc_dizcache[selected_item]
                            left_diz_column = max(40, realmaxX - preview_frame.sizeX - 3)  # anchor right
                            self.drawFrame(frame=preview_frame, col_offset=left_diz_column, preview=True)
                elif self.sixteenc_levels[self.sixteenc_level] == "pack":
                    if self.appState.sixteenc_pack in self.appState.sixteenc_dizcache:
                        preview_frame = self.appState.sixteenc_dizcache[self.appState.sixteenc_pack]
                        left_diz_column = max(40, realmaxX - preview_frame.sizeX - 3)  # anchor right
                        self.drawFrame(frame=preview_frame, col_offset=left_diz_column, preview=True)



            #self.stdscr.refresh()

            # Read keyboard input
            c = self.stdscr.getch()


            if c == curses.KEY_MOUSE:
                try:
                    _, mouseCol, mouseLine, _, mouseState = curses.getmouse()
                    #self.notify(f"Got mouse event state. {mouseState}")
                    #self.notify(f"curses BUTTON1_PRESSED. {curses.BUTTON1_PRESSED}")
                except:
                    pass
                if mouseState in [curses.BUTTON1_CLICKED, curses.BUTTON1_PRESSED, curses.BUTTON1_DOUBLE_CLICKED]:
                    if mouseLine < realmaxY - 4:     # above the 'status bar,' in the file list
                        current_section = 0 # switch to "main" section
                        if mouseLine < len(file_list) - top_line:   # clicked item line
                            if mouseCol < len(file_list[top_line+mouseLine] + file_modtime_string): # clicked within item width
                                self.selected_item_number = top_line+mouseLine
                                if mouseState == curses.BUTTON1_DOUBLE_CLICKED:
                                    #self.notify("Double Clicked on item")
                                    if file_list[self.selected_item_number] in folders:  # clicked directory
                                        if not self.appState.sixteenc_browsing:
                                            # change directories. holy fuck this is deep
                                            if file_list[self.selected_item_number] == "../":
                                                # "cd .."
                                                if self.appState.sixteenc_browsing:
                                                    if self.sixteenc_level > 0:
                                                        self.sixteenc_level = self.sixteenc_level - 1
                                                else:
                                                    current_directory = os.path.split(current_directory)[0]
                                            else:
                                                current_directory = f"{current_directory}/{file_list[self.selected_item_number]}"
                                                if current_directory[-1] == "/":
                                                    current_directory = current_directory[:-1]
                                            if mask_all:
                                                masks = ALL_FILE_MASKS
                                            else:
                                                masks = default_masks
                                            file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                                            # reset ui
                                            self.selected_item_number = 0
                                            search_string = ""
                                        elif self.appState.sixteenc_browsing:
                                            #self.notify("Double Clicked on 16c item")
                                            search_string = ""
                                            # Clicked a year or pack name in 16c, so navigate in.
                                            if self.sixteenc_levels[self.sixteenc_level] == "root":
                                                # Enter into a year
                                                #if file_list[current_line_number] != '../':
                                                try:
                                                    self.appState.sixteenc_year = file_list[self.selected_item_number]
                                                except:
                                                    pdb.set_trace()
                                                sixteenc_packs = self.sixteenc_api.list_packs_for_year(self.appState.sixteenc_year)
                                                try:
                                                    folders = ['../'] + sixteenc_packs
                                                except:
                                                    pdb.set_trace()
                                                file_list = folders
                                                full_file_list = file_list
                                                search_files_list = file_list
                                                self.sixteenc_level += 1    # from "root" to "year"
                                                self.selected_item_number = 0
                                                top_line = 0
                                                c = None

                                            elif self.sixteenc_levels[self.sixteenc_level] == "year":
                                                if file_list[self.selected_item_number] == '../':
                                                    # Navigate back down into root
                                                    self.sixteenc_level = 0    # from "year" to "root"
                                                    self.selected_item_number = 0
                                                    #self.selected_item_number = 0
                                                    self.appState.sixteenc_year = None
                                                    sixteenc_packs = None
                                                    #folders = ['../'] + self.sixteenc_years
                                                    folders = self.sixteenc_years
                                                    file_list = []
                                                    full_file_list = file_list
                                                    search_files_list = file_list
                                                    top_line = 0
                                                    c = None
                                                else:    
                                                    # Navigate from year into the pack
                                                    self.appState.sixteenc_pack = file_list[self.selected_item_number]
                                                    try:
                                                        sixteenc_files = self.sixteenc_api.list_files_for_pack(self.appState.sixteenc_pack)
                                                    except:
                                                        pdb.set_trace()
                                                    self.selected_item_number = 0
                                                    folders = ['../']
                                                    file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                                                    full_file_list = file_list
                                                    search_files_list = file_list
                                                    self.sixteenc_level += 1    # from "year" to "pack"
                                                    top_line = 0
                                                    search_string = ""
                                            # Because 16c files are being added to the directory list, for some reason:
                                            elif self.sixteenc_levels[self.sixteenc_level] == "pack":
                                                # Picked a file, so download and load it
                                                self.promptPrint("Loading...")
                                                self.refresh()
                                                filename = file_list[self.selected_item_number]
                                                self.setSixteenColorsPlayQueue(self.appState.sixteenc_pack, full_file_list, folders, filename)
                                                url = self.sixteenc_api.get_url_for_file(self.appState.sixteenc_pack, filename)
                                                self.cursorOn()
                                                return url, "remote"

                                    else:   # clicked a file, try to load it
                                        if self.appState.sixteenc_browsing:
                                            # Picked a file, so download and load it 
                                            self.promptPrint("Loading...")
                                            self.refresh()
                                            filename = file_list[self.selected_item_number]
                                            self.setSixteenColorsPlayQueue(self.appState.sixteenc_pack, full_file_list, folders, filename)
                                            url = self.sixteenc_api.get_url_for_file(self.appState.sixteenc_pack, filename)
                                            self.cursorOn()
                                            return url, "remote"
                                        else:
                                            full_path = f"{current_directory}/{file_list[self.selected_item_number]}"
                                            if not examples:
                                                self.appState.workingLoadDirectory = current_directory
                                                self.setLocalPlayQueue(current_directory, full_file_list, folders, file_list[self.selected_item_number])
                                            else:
                                                self.selected_item_number = 0
                                            self.cursorOn()
                                            return full_path, "local"
                    if mouseLine == realmaxY - 4:    # on the button bar
                        if mouseCol in range(showall_column,showall_column+3):  # clicked [X] All

                            # Check or uncheck Show All Files
                            mask_all = not mask_all
                            if mask_all:
                                masks = ALL_FILE_MASKS
                            else:
                                masks = default_masks
                            # update file list
                            matched_files = []
                            file_list = []
                            full_file_list = []
                            if self.appState.sixteenc_browsing:
                                if self.sixteenc_levels[self.sixteenc_level] == "pack":
                                    file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                                else:
                                    file_list = list(folders)
                            else:
                                file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                            # reset ui
                            self.selected_item_number = 0
                            search_string = ""
                            full_file_list = file_list

                        elif self.appState.sixteenc_available and mouseCol in range(sixteen_column,sixteen_column+3):  # clicked [X] 16c
                            self.appState.sixteenc_browsing = not self.appState.sixteenc_browsing
                            if not self.appState.sixteenc_browsing:
                                file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                            else:
                                if self.sixteenc_levels[self.sixteenc_level] == "pack":
                                    file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                                else:
                                    file_list = list(folders)
                        # reset ui
                        self.selected_item_number = 0
                        search_string = ""
                        full_file_list = file_list
                        self.log.debug('repopulated file list', {'file_list': file_list})

                if not self.appState.hasMouseScroll:
                    curses.BUTTON5_PRESSED = 0
                    curses.BUTTON4_PRESSED = 0
                try:
                    curses.BUTTON5_PRESSED
                except:
                    curses.BUTTON5_PRESSED = 0
                try:
                    curses.BUTTON4_PRESSED
                except:
                    curses.BUTTON4_PRESSED = 0
                if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                    # scroll up
                    # if the item isn't at the top of teh screen, move it up
                    current_section = 0
                    if self.selected_item_number > top_line:
                        self.selected_item_number -= 1
                    elif top_line > 0:
                        top_line -= 1
                elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                    # scroll down 
                    current_section = 0
                    if self.selected_item_number < len(file_list) - 1:
                        self.selected_item_number += 1
                        if self.selected_item_number == len(file_list) - top_line:
                            top_line += 1
                
            elif sections[current_section] == "showall":  # show all files checkbox
                # Change focus from files to other elements, ie: Show All Files checkbox
                #c = self.stdscr.getch()
                if c in [9]:       # 9 = Tab 
                    current_section += 1
                    if current_section > len(sections) - 1: # If we've tabbed through all sections,
                        current_section = 0     # circle back to 0 (main file selector)
                if c in [curses.KEY_UP, curses.KEY_DOWN]:       # 9 = Tab    
                    # Change focus away, back to file lister
                    current_section = 0
                elif c in [ord(' '), 13, curses.KEY_ENTER]:     # 13 = enter
                    # Check or uncheck Show All Files
                    mask_all = not mask_all
                    if mask_all:
                        masks = ALL_FILE_MASKS
                    else:
                        masks = default_masks
                    # update file list
                    matched_files = []
                    file_list = []
                    full_file_list = []
                    if self.appState.sixteenc_browsing:
                        if self.sixteenc_levels[self.sixteenc_level] == "pack":
                            file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                        else:
                            file_list = list(folders)
                    else:
                        file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                    # reset ui
                    self.selected_item_number = 0
                    search_string = ""
                    full_file_list = file_list
                elif c in [ord('|')]:     # debug
                    pdb.set_trace()
                elif c in [27]:     # esc
                    prompting = False
                c = None

            elif sections[current_section] == "sixteenc":  # show all files checkbox
                if c in [9]:       # 9 = Tab 
                    current_section += 1
                    if current_section > len(sections) - 1: # If we've tabbed through all sections,
                        current_section = 0     # circle back to 0 (main file selector)
                if c in [curses.KEY_UP, curses.KEY_DOWN]:       # 9 = Tab    
                    current_section = 0
                elif c in [ord(' '), 13, curses.KEY_ENTER]:     # 13 = enter
                    self.appState.sixteenc_browsing = not self.appState.sixteenc_browsing

                    # set correct color mode
                    if self.appState.sixteenc_browsing:
                        if self.appState.colorMode != "16":
                            self.switchTo16ColorMode()
                    elif not self.appState.sixteenc_browsing:
                        # IF we aren't in the original mode, switch back
                        if old_color_mode != self.appState.colorMode:
                            if old_color_mode == "256":
                                self.switchTo256ColorMode()


                    # update file list
                    matched_files = []
                    file_list = []
                    full_file_list = []
                    if self.appState.sixteenc_browsing:
                        # Just turned on sixteenc browsing
                        self.sixteenc_level = 0
                        self.selected_item_number = 0

                        # If there's no 16c cache, make a new API object and cache the years
                        if self.sixteenc_api == None:
                            self.sixteenc_api = SixteenColorsAPI()
                        if self.sixteenc_years == None:
                            self.sixteenc_years = self.sixteenc_api.list_years()

                        # If we're at the root, navigate into the selected year
                        if self.sixteenc_levels[self.sixteenc_level] == "root":
                            #self.notify("Root of all 16colors evil")
                            # Update the file or directory listing
                            #if file_list[current_line_number] != '../':
                            self.appState.sixteenc_year = None
                            sixteenc_packs = None
                            #folders = ['../'] + self.sixteenc_years
                            folders = self.sixteenc_years
                            file_list = []
                            full_file_list = file_list
                            search_files_list = file_list
                        elif self.sixteenc_levels[self.sixteenc_level] == "year":
                            pass
                        elif self.sixteenc_levels[self.sixteenc_level] == "pack":
                            pass


                    else:   # update with files, not 16c

                        # update file list
                        matched_files = []
                        file_list = []
                        full_file_list = []

                        file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                        self.log.debug('found', {'file_list': file_list, 'folders': folders, 'current_directory': current_directory, 'masks': masks})
                        # reset ui
                        self.selected_item_number = 0
                        search_string = ""
                        full_file_list = file_list

                         # file_list = folders
                        full_file_list = file_list
                        search_files_list = file_list

                if c in [27]:     # esc
                    prompting = False
                c = None



            elif sections[current_section] == "main":  # show all files checkbox
                if c == curses.KEY_LEFT:
                    pass
                elif c == curses.KEY_RIGHT:
                    pass
                elif c in [9]:  # 9 == tab key
                    current_section += 1
                    if current_section > len(sections) - 1: # If we've tabbed through all sections,
                        current_section = 0     # circle back to 0 (main file selector)

                elif c == curses.KEY_UP:
                    # move cursor up
                    if self.selected_item_number > 0:
                        if self.selected_item_number == top_line and top_line != 0:
                            top_line -= 1
                        self.selected_item_number -= 1
                    pass
                elif c == curses.KEY_DOWN:
                    if self.selected_item_number < len(file_list) - 1:
                        # move cursor down
                        self.selected_item_number += 1
                        # if we're at the bottom of the screen...
                        if self.selected_item_number - top_line == page_size and top_line < len(file_list) - page_size:
                            top_line += 1
                elif c in [339, curses.KEY_PPAGE]:  # page up
                    if self.selected_item_number - top_line > 0:  # first go to the top of the page
                        self.selected_item_number = top_line
                    else:   # if already there, go up a full page
                        self.selected_item_number -= page_size
                        top_line -= page_size 
                    # correct any overflow
                    if self.selected_item_number < 0:
                        self.selected_item_number = 0
                    if top_line < 0:
                        top_line = 0
                elif c in [338, curses.KEY_NPAGE]:  # page down
                    if self.selected_item_number - top_line < page_size - 1: # first go to bottom of the page
                        self.selected_item_number = page_size + top_line - 1
                    else:   # if already there, go down afull page
                        self.selected_item_number += page_size
                        top_line += page_size
                    # correct any overflow
                    if self.selected_item_number >= len(file_list):
                        self.selected_item_number = len(file_list) - 1
                    if top_line >= len(file_list):
                        top_line = len(file_list) - page_size
                elif c in [339, curses.KEY_HOME]:  # 339 = home
                    self.selected_item_number = 0
                    top_line = 0
                elif c in [338, curses.KEY_END]:   # 338 = end
                    self.selected_item_number = len(file_list) - 1
                    top_line = self.selected_item_number - page_size + 1
                    if top_line < 0:    # for small file lists
                        top_line = 0
                elif c in [13, curses.KEY_ENTER]:
                    # Pressed enter on a file or directory.
                    if self.appState.sixteenc_browsing:
                        # If we're at the root, navigate into the selected year
                        if self.sixteenc_levels[self.sixteenc_level] == "root":
                            # Enter into a year
                            #if file_list[current_line_number] != '../':
                            try:
                                self.appState.sixteenc_year = file_list[self.selected_item_number]
                            except:
                                pdb.set_trace()
                            sixteenc_packs = self.sixteenc_api.list_packs_for_year(self.appState.sixteenc_year)
                            try:
                                folders = ['../'] + sixteenc_packs
                            except:
                                pdb.set_trace()
                            file_list = folders
                            full_file_list = file_list
                            search_files_list = file_list
                            self.sixteenc_level += 1    # from "root" to "year"
                            self.selected_item_number = 0
                            top_line = 0
                            search_string = ""
                            # run caching thread to update file_id.diz's for the selected year
                            if self.appState.sixteenc_year not in self.appState.sixteenc_cached_years:
                                self.sixteenc_update_diz_cache_start_thread(self.appState.sixteenc_year)
                            #self.sixteenc_update_diz_cache(self.appState.sixteenc_year)
                            c = None
                        elif self.sixteenc_levels[self.sixteenc_level] == "year":
                            if file_list[self.selected_item_number] == '../':
                                # Navigate back down into root
                                self.sixteenc_level = 0    # from "year" to "root"
                                self.selected_item_number = 0
                                #self.selected_item_number = 0
                                self.appState.sixteenc_year = None
                                sixteenc_packs = None
                                #folders = ['../'] + self.sixteenc_years
                                folders = self.sixteenc_years
                                file_list = []
                                full_file_list = file_list
                                search_files_list = file_list
                                top_line = 0
                                search_string = ""
                                c = None
                            else:
                                # Navigate from year into the pack
                                self.appState.sixteenc_pack = file_list[self.selected_item_number]
                                try:
                                    sixteenc_files = self.sixteenc_api.list_files_for_pack(self.appState.sixteenc_pack)
                                except:
                                    pdb.set_trace()
                                self.selected_item_number = 0
                                folders = ['../']
                                file_list = self.buildSixteenColorsFileList(folders, sixteenc_files, masks)
                                full_file_list = file_list
                                search_files_list = file_list
                                self.sixteenc_level += 1    # from "year" to "pack"
                                top_line = 0
                                search_string = ""
                            c = None
                        elif self.sixteenc_levels[self.sixteenc_level] == "pack":
                            if file_list[self.selected_item_number] == '../':
                                # Navigating back down from pack into year
                                self.selected_item_number = 0
                                sixteenc_packs = self.sixteenc_api.list_packs_for_year(self.appState.sixteenc_year)
                                try:
                                    folders = ['../'] + sixteenc_packs
                                except:
                                    pdb.set_trace()
                                file_list = folders
                                full_file_list = file_list
                                search_files_list = file_list
                                self.sixteenc_level = 1    # from "root" to "year"
                                top_line = 0
                                search_string = ""
                            else:
                                # Picked a file, so download and load it :)
                                self.promptPrint("Loading...")
                                self.refresh()
                                filename = file_list[self.selected_item_number]
                                #pdb.set_trace()
                                self.setSixteenColorsPlayQueue(self.appState.sixteenc_pack, full_file_list, folders, filename)
                                url = self.sixteenc_api.get_url_for_file(self.appState.sixteenc_pack, filename)
                                self.cursorOn()
                                return url, "remote"
                            c = None


                    elif file_list[self.selected_item_number] in folders:
                        # change directories
                        if file_list[self.selected_item_number] == "../":
                            # "cd .."
                            if self.appState.sixteenc_browsing:
                                # Navigate "up" in 16c land...
                                pass
                            else:
                                current_directory = os.path.split(current_directory)[0]
                        else:
                            if not self.appState.sixteenc_browsing:
                                current_directory = f"{current_directory}/{file_list[self.selected_item_number]}"
                                if current_directory[-1] == "/":
                                    current_directory = current_directory[:-1]
                        if mask_all:
                            masks = ALL_FILE_MASKS
                        else:
                            masks = default_masks
                        matched_files = []
                        file_list = []
                        if self.appState.sixteenc_browsing:
                            folders = ["../"]
                            if self.appState.sixteenc_pack:
                                search_files_list = sixteenc_files
                            elif self.appState.sixteenc_year:
                                search_files_list = sixteenc_packs
                            else:
                                search_files_list = self.sixteenc_years
                            for file in search_files_list:
                                for mask in masks:
                                    if fnmatch.fnmatch(file.lower(), mask.lower()):
                                        matched_files.append(file)
                                        break
                            for dirname in folders:
                                file_list.append(dirname)
                            file_list += self.sortLocalNames(current_directory, matched_files)
                        else:
                            file_list, folders = self.getLocalFileList(current_directory, masks, include_hidden=mask_all)
                        # reset ui
                        top_line = 0
                        self.selected_item_number = 0
                        search_string = ""
                        full_file_list = file_list

                    else:
                        # return the selected file
                        self.stdscr.clear()
                        prompting = False
                        full_path = f"{current_directory}/{file_list[self.selected_item_number]}"
                        if not examples:
                            self.appState.workingLoadDirectory = current_directory
                            self.setLocalPlayQueue(current_directory, full_file_list, folders, file_list[self.selected_item_number])
                        else:
                            self.selected_item_number = 0
                        self.cursorOn()
                        return full_path, "local"
                    #self.filePickerOptionsPicker()
                elif c == 21:   # ^U or ctrl-u
                    # clear the search field
                    if search_string != "":
                        search_string = ""
                elif c == 27:   # esc key
                    if search_string != "":
                        search_string = ""
                    else:
                        # switch back to old color mode
                        if old_color_mode != self.appState.colorMode:
                            if old_color_mode == "256":
                                self.switchTo256ColorMode()

                        self.stdscr.clear()
                        prompting = False
                        if self.playing:
                            self.stdscr.nodelay(1)
                        self.cursorOn()
                        return False, "local"
                elif c in [' curses.KEY_BACKSPACE', 263, 127]: # backspace
                    if search_string != "":
                        # if string is not empty, remove last character
                        search_string = search_string[:len(search_string)-1]
                elif c == None:
                    pass
                elif c == 0x019A:    # getch() gets this when resizing window, for some reason.
                    # unicode Latin Small Letter L with Bar.
                    pass
                else: # add to search string
                    try:
                        search_string += chr(c)
                    except ValueError:  # unprintable characters inserted by terminal when resizing,
                        # so don't add to search string.
                        pass
                    self.selected_item_number = 0
                    current_line_number = 0
                    top_line = 0
                    for filename in file_list:  # search list for search_string
                        if filename not in folders and filename.startswith(search_string):
                            #self.selected_item_number = file_list.index(filename)
                            break   # stop at the first match

            self.stdscr.clear()
        self.cursorOn()

        # switch back to old color mode
        if old_color_mode != self.appState.colorMode:
            if old_color_mode == "256":
                self.switchTo256ColorMode()

        return False, False

    def convertToCurrentFormat(self, fileColorMode = None):   # should this and loadFromFile be in a
        # separate class for file operations? or into Movie() or Options() ?
        # then loadFromFile could return a movie object instead.
        """ If we load old .dur files, convert to the latest format """
        # aka "fill in the blanks"
        #if self.appState.debug: self.notify(f"Converting to new format. Current format: {self.opts.saveFileFormat}")
        if self.opts.saveFileFormat < 3:  # version 4 should rename saveFileFormat
            if self.appState.debug: self.notify(f"Upgrading to format 3. Making old color map.")
            # to saveFormatVersion
            # initialize color map for all frames:
            for frame in self.mov.frames:  
                frame.initColorMap()    
                self.opts.saveFileFormat = 3
        if self.opts.saveFileFormat < 4:
            if self.appState.debug: self.notify(f"Upgrading to format 4. Adding delays.")
            # old file, needs delay times populated.
            for frame in self.mov.frames:
                frame.setDelayValue(0)
                self.opts.saveFileFormat = 4
        if self.opts.saveFileFormat < 5:
            if self.appState.debug: self.notify(f"Upgrading to format 5. Making new color map.")
            for frame in self.mov.frames:
                frame.newColorMap = durmovie.convert_dict_colorMap(frame.colorMap, frame.sizeX, frame.sizeY)
            self.opts.saveFileFormat = 5
        if self.opts.saveFileFormat < 6:
            if self.appState.debug: self.notify(f"Upgrading to format 6. Making new color map.")
            for frame in self.mov.frames:
                frame.height = frame.sizeY
                frame.width = frame.sizeY
                for line in range(0, frame.height):
                    for col in range(0, frame.width):
                        oldPair = frame.newColorMap[line][col]
                        oldMode = self.appState.colorMode
            self.opts.saveFileFormat = 6
        convertedColorMap = False
        if self.opts.saveFileFormat < 7:
            if self.appState.debug: self.notify(f"Upgrading to format 7. Converting color map.")
            if self.mov.contains_high_colors():
                if self.appState.debug: self.notify(f"Old file format was 256 color.")
                self.ansi.convert_colormap(self.mov, dur_ansilib.legacy_256_to_256)
            else:
                if self.appState.colorMode == '16':
                    if self.appState.debug: self.notify(f"Old file format was 16 color. Converting to new 16.")
                    self.ansi.convert_colormap(self.mov, dur_ansilib.legacy_16_to_16)
                    convertedColorMap = True
                else:
                    if self.appState.debug: self.notify(f"Old file format was 16 color. Converting to new 256.")
                    self.ansi.convert_colormap(self.mov, dur_ansilib.legacy_16_to_256)
                    convertedColorMap = True
            self.opts.saveFileFormat = 7
        if self.opts.saveFileFormat < 8:
            self.opts.saveFileFormat = 8
        if fileColorMode == "16" and self.appState.colorMode == "256" and convertedColorMap == False:
            for frame in self.mov.frames:   # conert from 16 to 256 pallette
                for line in range(0, frame.height()):
                    for col in range(0, frame.width()):
                        if frame.newColorMap[line][col][0] == 1:   # convert black color
                            frame.newColorMap[line][col][0] = 16
                        frame.newColorMap[line][col][0] = frame.newColorMap[line][col][0] - 1   # convert rest of colors
                        if frame.newColorMap[line][col][1] == 1:   # convert black color
                            frame.newColorMap[line][col][1] = 16
                        frame.newColorMap[line][col][1] = frame.newColorMap[line][col][1] - 1   # convert rest of colors


        
        self.opts.saveFileFormat = self.appState.durFileVer

    def loadFromFile(self, shortfile, loadFormat):  # shortfile = non full path filename
        self.appState.remote_url = None
        filename = os.path.expanduser(shortfile)
        if loadFormat == 'ascii': # or ANSI...
            try:
                if self.appState.debug2: self.notify("Trying to open() file as ascii.")
                f = open(filename, 'r')
                self.appState.curOpenFileName = os.path.basename(filename)

                shortpath = os.path.split(filename)[0]
                if len(os.path.split(shortpath)) > 1:
                    shortpath = os.path.split(shortpath)[1]
                self.appState.fileShortPath = shortpath
                #self.appState.fileLongPath = fullpath
            except Exception as e:
                #if self.appState.debug: self.notify(f"self.opts = pickle.load(f)")
                self.notify(f"Could not open file for reading: {e}")
                return None
            # here we add the stuff to load the file into self.mov.currentFrame.content[][]
            self.undo.push()
            if self.appState.colorMode == '256':
                fg, bg = 7, 0
            elif self.appState.colorMode == '16':
                fg, bg = 8, 0
            lineNum = 0
            colNum = 0
            i = 0
            try:
                raw_text = f.read() 
            except UnicodeDecodeError:
                f.close()
                if self.appState.charEncoding == 'utf-8':
                    if not self.appState.playOnlyMode and self.appState.debug:
                        self.notify("This appears to be a CP437 ANSI/ASCII - Converting to Unicode.")
                f = open(filename, 'r', encoding='cp437')
                raw_text = f.read()
            # Load file into a new frame, make a new movie,
            #default_width= 80   # default with for ANSI file
            if filename[-4].lower() == ".diz" or filename.lower().endswith("file_id.ans"):
                default_width = 44   # default with for file_id.diz
            newFrame = dur_ansiparse.parse_ansi_escape_codes(raw_text, filename = filename, appState=self.appState, caller=self, debug=self.appState.debug, maxWidth=self.appState.wrapWidth)
            self.appState.topLine = 0
            self.appState.firstCol = 0
            newMovieOpts = Options(width=newFrame.width(), height=newFrame.height())
            newMovie = Movie(newMovieOpts)
            # add the frame with the loaded ANSI file to the movie
            newMovie.addFrame(newFrame)
            newMovie.deleteCurrentFrame()   # remove the blank first frame

            self.mov = newMovie

            f.close()

            self.hardRefresh()

        elif loadFormat == 'dur':
            try:
                f = open(filename, 'rb')
            except Exception as e:
                self.notify(f"Could not open file for reading: {type(e)}: {e}")
                return None
            # check for gzipped file
            f.seek(0)
            fileHeader = f.read(2)
            if self.appState.debug2: self.notify(f"File header: {fileHeader.hex()}")
            if self.appState.debug2: self.notify(f"Checking for gzip file...")
            if fileHeader == b'\x1f\x8b': # gzip magic numbers
                if self.appState.debug2: self.notify(f"gzip found")
                # file == gzip compressed
                f.close()
                try:
                    f = gzip.open(filename, 'rb')
                    f.seek(0)
                    if self.appState.debug2: self.notify(f"Un-gzipped successfully")
                except Exception as e:
                    self.notify(f"Could not open file for reading as gzip: {type(e)}: {e}", pause=True)
            else:
                if self.appState.debug2: self.notify(f"gzip NOT found")
                #f.seek(0)
            # check for JSON Durdraw file
            #if (f.read(16) == b'\x7b\x0a\x20\x20\x22\x44\x75\x72\x64\x72\x61\x77\x20\x4d\x6f\x76'): # {.  "Durdraw Mov
            if self.appState.debug2: self.notify(f"Checking for JSON file.")
            f.seek(0)
            #if f.read(12) == b'\x7b\x0a\x20\x20\x22\x44\x75\x72\x4d\x6f\x76\x69': # {.  "DurMov
            isValidJSONDur = False
            try:
                import json
                json_data = json.load(f)
                if "DurMovie" in json_data:
                    isValidJSONDur = True
            except (ValueError, json.JSONDecodeError):
                pass
            if isValidJSONDur:
                if self.appState.debug2: self.notify(f"JSON found. Loading JSON dur file.")
                f.seek(0)
                fileColorMode, fileCharEncoding = durfile.get_dur_file_colorMode_and_charMode(f)
                self.appState.fileColorMode = fileColorMode

                if fileColorMode == "256" and fileColorMode != self.appState.colorMode and self.appState.maxColors == 16:
                    if not self.appState.playOnlyMode:
                        self.notify(f"Loaded 256 color file in 16 color mode.")
                if fileColorMode == "256" and fileColorMode != self.appState.colorMode and self.appState.maxColors > 255:
                    #self.notify(f"Warning: Loading a 256 color file in 16 color mode. Some colors may not be displayed.")
                    if self.appState.debug:
                        self.notify(f"256 color file. Switching to 256 color mode.")
                    self.switchTo256ColorMode()
                    self.loadFromFile(shortfile, 'dur')

                #if fileCharEncoding != self.appState.charEncoding:
                #    self.notify(f"Warning: File uses {fileCharEncoding} character encoding, but Durdraw is in {self.appState.charEncoding} mode.")
                newMovie =  durfile.open_json_dur_file(f, self.appState)
                self.opts = newMovie['opts']
                self.mov = newMovie['mov']
                self.setPlaybackRange(1, self.mov.frameCount)
                if self.appState.debug2: self.notify(f"{self.opts}")
                if self.appState.debug2: self.notify(f"Finished loading JSON dur file")
                self.appState.curOpenFileName = os.path.basename(filename)
                self.appState.modified = False
                #self.setWindowTitle(shortfile)
                self.convertToCurrentFormat(fileColorMode = fileColorMode)

                # Convert palettes as necessary
                if fileColorMode == "xterm-256" and fileColorMode != self.appState.colorMode:
                    # Old file format, does not specify whether it's 16 or 256 colors.
                    fileColorMode = "256"
                    pass
                if fileColorMode == "16" and fileColorMode != self.appState.colorMode:
                    #self.notify(f"Warning: Loading 16 color ANSI in {self.appState.colorMode} color mode will lose background colors.", pause=True)
                    if self.appState.debug:
                        self.notify(f"16 color file. Switching to 16 color mode.")
                    self.switchTo16ColorMode()
                    self.loadFromFile(shortfile, 'dur')
                self.hardRefresh()

                shortpath = os.path.split(filename)[0]
                if len(os.path.split(shortpath)) > 1:
                    shortpath = os.path.split(shortpath)[1]
                self.appState.fileShortPath = shortpath
                #self.appState.fileLongPath = fullpath

                if self.appState.colorMode == "256":
                    if self.mov.contains_background_colors():
                        self.mov.strip_backgrounds()

                # Remove un-printable characters, eg: errant \n from old .dur files, where enter accidentally inserted ^Ms.
                self.mov.strip_unprintable_characters()
                
                return True


            pickle_fail = True
            if durfile.is_pickle_file(filename):
                self.promptPrint("WARNING: This is a pickle file which can execute code, and may be from an old version of Durdraw. Only open if you trust the file! Proceed? (Y/N)")
                self.stdscr.nodelay(0) # do not wait for input when calling getch
                prompting = True
                pickle_proceed = False
                while prompting:
                    c = self.stdscr.getch()
                    time.sleep(0.01)
                    if c in [ord('y'), ord('Y')]:
                        pickle_proceed = True
                        prompting = False
                    elif c in [ord('n'), ord('N')]:
                        pickle_proceed = False
                        prompting = False
                        return None
                if pickle_proceed:
                    try:    # Maybe it's a really old Pickle file...
                        pickle_fail = False
                        if self.appState.debug2: self.notify(f"Unpickling..")
                        f.seek(0)
                        unpickler = durfile.DurUnpickler(f)
                        if self.appState.debug2: self.notify(f"self.opts = unpickler.load()")
                        self.opts = unpickler.load()
                        if self.appState.debug2: self.notify(f"self.mov = unpickler.load()")
                        self.mov = unpickler.load()
                        if self.appState.debug2: self.notify(f"self.appState.curOpenFileName = os.path.basename(filename)")
                        self.appState.curOpenFileName = os.path.basename(filename)
                        if self.appState.debug2: self.notify(f"self.appState.playbackRange = (1,self.mov.frameCount)")
                        self.appState.playbackRange = (1,self.mov.frameCount)
                    except Exception as e:
                        pickle_fail = True
                        if self.appState.debug2:
                            self.notify(f"Exception in unpickling: {type(e)}: {e}")
                    # If the first unpickling fails, try looking for another pickle format
                    if pickle_fail:
                        try:
                            f.seek(0)
                            if self.appState.debug2: self.notify(f"self.opts = pickle.load(f ")
                            self.opts = pickle.load(f)
                            if self.appState.debug2: self.notify(f"self.mov = pickle.load(f ")
                            self.mov = pickle.load(f)
                            self.appState.playbackRange = (1,self.mov.frameCount)
                            pickle_fail = False
                        except Exception as e:
                            if self.appState.debug2:
                                self.notify(f"Exception in unpickling other format: {type(e)}: {e}")
                            pickle_fail = True

            if pickle_fail: # pickle loading failed, or file is not pickle
                loadFormat = 'ascii'    # loading .dur format failed, so assume it's ascii instead.
                # change this to ANSI once ANSI file loading works, stripping out ^M in newlines
                # change this whole method to call loadDurFile(), loadAnsiFile(),
                # etc, checking for faiulre.
            self.convertToCurrentFormat()
            f.close()
            if loadFormat == 'ascii':  # loading as dur failed, so load as ascii instead.
                self.loadFromFile(shortfile, loadFormat)
            self.appState.modified = False
        #self.setWindowTitle(shortfile)

        shortpath = os.path.split(filename)[0]
        if len(os.path.split(shortpath)) > 1:
            shortpath = os.path.split(shortpath)[1]
        self.appState.fileShortPath = shortpath
        #self.appState.fileLongPath = fullpath

        self.mov.gotoFrame(1)
        self.hardRefresh()


    
    def save(self, saveFormat = ""):
        if saveFormat == "":
            self.clearStatusLine()
            self.move(self.mov.sizeY, 0)
            self.promptPrint("File format? [D]UR, [A]NSI, A[N]SIMATION, ASCI[I], [M]IRC, [J]SON, [H]TML, [P]NG, [G]IF: ")
            self.stdscr.nodelay(0) # do not wait for input when calling getch
            prompting = True
        else:
            prompting = False
        saved = False
        while prompting:
            c = self.stdscr.getch()
            time.sleep(0.01)
            if c in [105, 73]:   # 105 i = ascii
                saveFormat = 'ascii'
                prompting = False
            elif c in [100, 68]: # 100 = d = dur, 68 = D
                saveFormat = 'dur'
                prompting = False
            elif c in [106, 74]:  # 106 = j, 74 = J
                saveFormat = 'json'
                prompting = False
            elif c in [104, 63]:  # 106 = h, 74 = H
                saveFormat = 'html'
                prompting = False
            elif c in [97, 65]: # a = ansi
                saveFormat = 'ansi'
                prompting = False
            elif c in [110, 78]:  # 110 = n, 78 = N, ansimation
                saveFormat = 'ansimation'
                prompting = False
            elif c in [109]: # m = mIRC
                prompting = False
                if self.mov.contains_high_colors():
                    self.notify("Sorry, mIRC export only works for 16 colors, but this art contains extended colors.", pause=True)
                    return None
                else:
                    saveFormat = 'irc'
            elif c in [112, 80]: # p = png
                saveFormat = 'png'
                prompting = False
            elif c in [103, 71]: # g = gif
                saveFormat = 'gif'
                prompting = False
            elif c == 27: # 27 = esc = cancel
                self.clearStatusLine()
                prompting = False
                return None
        self.clearStatusLine()
        if saveFormat == 'ascii' or saveFormat == 'ansi' or saveFormat == 'ansimation':  # ansi = escape codes for colors+ascii
            prompting = True
            while prompting:
                # Ask if they want CP437 or Utf-8 encoding
                self.clearStatusLine()
                self.promptPrint(f"Character encoding to save with? [C]P437, [U]tf-8? (default: {self.appState.charEncoding}): ")
                c = self.stdscr.getch()
                time.sleep(0.01)
                if c == ord('c'): 
                    encoding = "cp437"
                    prompting = False
                elif c == ord('u'): 
                    encoding = "utf-8"
                    prompting = False
                elif c in [13, curses.KEY_ENTER]:
                    encoding = self.appState.charEncoding
                    prompting = False
                elif c == 27: # 27 = esc = cancel
                    self.notify("Canceled. File not saved.")
                    prompting = False
                    return False
        if saveFormat == 'ansimation':
            prompting = True
            repeat = False
            while prompting:
                # Ask if they want CP437 or Utf-8 encoding
                self.clearStatusLine()
                self.promptPrint("Repeat or loop animation? [no]: ")
                c = self.stdscr.getch()
                if c == ord('y'): 
                    repeat = True
                    prompting = False
                elif c == ord('n'): 
                    repeat = False
                    prompting = False
                elif c in [13, curses.KEY_ENTER]:
                    repeat = False
                    prompting = False
                elif c == 27: # 27 = esc = cancel
                    self.notify("Canceled. File not saved.")
                    prompting = False
                    return False
            if repeat:
                self.clearStatusLine()
                self.promptPrint("Repeat how many times? ")
                curses.echo()
                repeat_string = str(self.stdscr.getstr().decode('utf-8'))
                curses.noecho()
                try:
                    repeat = int(repeat_string)
                except ValueError:
                    self.notify("Error: Repeat value must be an integer. File not saved.")
                    return False
        if saveFormat in ['png', 'gif']:
            PIL_found = False
            try:
                import PIL
                PIL_found = True
            except ImportError:
                PIL_found = False
            if not PIL_found:
                self.notify("Error: PNG and GIF export requires the Pillow module for Python.")
                return False
            self.promptPrint("Which font? IBM PC [A]NSI, AM[I]GA: ")
            prompting = True
            while prompting:
                time.sleep(0.01)
                c = self.stdscr.getch()
                time.sleep(0.01)
                if c in [97, 65]: # a/A = ansi
                    saveFont = 'ansi'
                    prompting = False
                elif c in [105, 68]:   # 105 i/I = amiga
                    saveFont = 'amiga'
                    prompting = False
                elif c == 27: # 27 = esc = cancel
                    self.clearStatusLine()
                    prompting = False
                    return None
            if saveFont == 'amiga':
                self.clearStatusLine()
                self.promptPrint("Which amiga font? 1=topaz 2=b-strict, 3=microknight, 4=mosoul, 5=pot-noodle: ")
                prompting = True
                while prompting:
                    c = self.stdscr.getch()
                    time.sleep(0.01)
                    if c == 49: # 1 = topaz
                        saveFont = 'topaz'
                        prompting = False
                    if c == 50: # 2 = b-strict
                        saveFont = 'b-strict'
                        prompting = False
                    if c == 51: # 3 = microknight
                        saveFont = 'microknight'
                        prompting = False
                    if c == 52: # 4 = mosoul
                        saveFont = 'mosoul'
                        prompting = False
                    if c == 53: # 5 = pot-noodle
                        saveFont = 'pot-noodle'
                        prompting = False
                    elif c == 27: # 27 = esc = cancel
                        self.clearStatusLine()
                        prompting = False
                        return None
        self.clearStatusLine()
        if saveFormat == "ansi" or saveFormat == "ansimation":
            self.promptPrint(f"Enter file name to save as ({saveFormat}/{encoding}) [{self.appState.curOpenFileName}]: ")
        else:
            self.promptPrint(f"Enter file name to save as ({saveFormat}) [{self.appState.curOpenFileName}]: ")
        curses.echo()
        filename = str(self.stdscr.getstr().decode('utf-8'))
        curses.noecho()
        if filename.replace(' ', '') == '':
            if saveFormat == "dur":
                filename = self.appState.curOpenFileName
            else:
                self.notify("File name cannot be empty.")
                return False
        try:
            filename = os.path.expanduser(filename)
        except: # possibly due to funk in filename, prevent possible crash
            self.promptPrint("There was an error saving to that file.")
            return False
        # If file exists.. ask if it should overwrite.
        if os.path.exists(filename):
            self.clearStatusLine()
            self.promptPrint(f"This file already exists. Overwrite? ")
            prompting = True
            while prompting:
                c = self.stdscr.getch()
                time.sleep(0.01)
                if c in [121, 89]: # y or Y
                    prompting = False
                if c in [110, 78]: # n or N
                    prompting = False
                    self.notify("Canceled. File not saved.")
                    return False
        if saveFormat == 'ascii':
            saved = self.saveAsciiFile(filename, encoding=encoding)
        if saveFormat == 'durOld':   # dur Old = pickled python objects (ew)
            saved = self.saveDurFile(filename)
        if saveFormat == 'dur':   # dur2 = serialized json gzipped
            saved = self.saveDur2File(filename)
        if saveFormat == 'json':   # dur2 = serialized json, plaintext
            saved = self.saveDur2File(filename, gzipped=False)
        if saveFormat == 'html':   # dur2 = serialized json, plaintext
            saved = self.saveHtmlFile(filename, gzipped=False)
        if saveFormat == 'ansi':  # ansi = escape codes for colors+ascii
            saved = self.saveAnsiFile(filename, encoding=encoding)
        if saveFormat == 'ansimation':  # ansi = escape codes for colors+ascii
            saved = self.saveAnsimationFile(filename, encoding=encoding, play_times=repeat)
        if saveFormat == 'irc':  # ansi = escape codes for colors+ascii
            saved = self.saveAnsiFile(filename, ircColors = True)
        if saveFormat == 'png':  # png = requires ansi love
            saved = self.savePngFile(filename, font=saveFont)
        if saveFormat == 'gif':  # gif = requires PIL
            saved = self.saveGifFile(filename, font=saveFont)
        if saved:
            if saveFormat == 'dur':
                self.notify("*Saved* (Press any key to continue)", pause=True)
                self.appState.curOpenFileName = os.path.basename(filename)
                self.appState.modified = False
                self.undo.modifications = 0
            else:
                self.notify("*Exported* (Press any key to continue)", pause=True)
            #self.setWindowTitle(self.appState.curOpenFileName)
        elif not saved:
            self.notify("Save failed.")

    def saveDurFile(self, filename):
        # open and write file
        try:
            f = gzip.open(filename, 'wb')
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        pickle.dump(self.opts, f)
        pickle.dump(self.mov, f)
        f.close()
        return True

    def saveHtmlFile(self, filename, gzipped=False):
        # open and write file
        try:
            f = gzip.open(filename, 'w')
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        f.close()
        durfile.write_frame_to_html_file(self.mov, self.appState, self.mov.currentFrame, filename, gzipped=gzipped)
        return True

    def saveDur2File(self, filename, gzipped=True):
        # open and write file
        try:
            f = gzip.open(filename, 'w')
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        f.close()
        if gzipped:
            durfile.serialize_to_json_file(self.opts, self.appState, self.mov, filename)
        else:
            durfile.serialize_to_json_file(self.opts, self.appState, self.mov, filename, gzipped=False)
        return True

    def saveAsciiFile(self, filename, encoding = "default"):
        """ Saves to ascii file, strips trailing blank lines """
        try:
            if encoding == "default":
                f = open(filename, 'w')
            elif encoding == "cp437":
                f = open(filename, 'w', encoding="cp437")
            elif encoding == "utf-8":
                f = open(filename, 'w', encoding="utf-8")
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        # rewrite this. rstrip(' ') looks cool, though.
        outBuffer = '\n'.join(''.join(line).rstrip(' ') for line in self.mov.currentFrame.content).rstrip('\n')
        try:
            f.write(outBuffer + '\n\n')
        except UnicodeEncodeError:
            self.notify(f"Error - some characters cannot be saved using encoding {encoding}. (Press any key to continue)", pause=True)
            f.close()
            return False
        f.close()
        return True

    def frameToAnsiCodes(self, frame):
        """ Takes a Durdraw frame, returns a string of escape codes which can be written to a file """
        pass

    def saveAnsimationFile(self, filename, lastLineNum=False, lastColNum=False, firstColNum=False, firstLineNum=None, ircColors=False, encoding="default", play_times=False):
        """ Saves current frame of current movie to ansi file """
        # some escape codes from https://stackoverflow.com/questions/4842424/list-of-ansi-color-escape-sequences
        #print("\\033[<L>;<C>H or \\033[<L>;<C>f  - Put the cursor at line L and column C.")
        #print("\\033[<N>A                        - Move the cursor up N lines")
        #print("\\033[<N>B                        - Move the cursor down N lines")
        #print("\\033[<N>C                        - Move the cursor forward N columns")
        #print("\\033[<N>D                        - Move the cursor backward N columns\n")
        #print("\\033[2J                          - Clear the screen, move to (0,0)")
        ESC_CLS = "\033[2J"
        ESC_TOPLEFT = "\033[0;0H"

        if play_times == False:
            play_times = 1

        try:
            if encoding == "default":
                f = open(filename, 'w')
            elif encoding == "cp437":
                f = open(filename, 'w', encoding="cp437")
            elif encoding == "utf-8":
                f = open(filename, 'w', encoding="utf-8")
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        string = ''
        string = string + ESC_CLS
        string = string + ESC_TOPLEFT
        if not lastLineNum: # if we weren't told what lastLineNum is...
            # find it (last line we should save)
            lastLineNum = self.findFrameLastLine(self.mov.currentFrame)
            for frame in self.mov.frames:
                newLastLineNum = self.findFrameLastLine(frame)
                lastLineNum = max(newLastLineNum, lastLineNum)
                #if newLastLineNum > lastLineNum:
                #    lastLineNum = newLastLineNum
        if not lastColNum:
            lastColNum = self.findFrameLastCol(self.mov.currentFrame)
            for frame in self.mov.frames:
                newLastColNum = self.findFrameLastCol(frame)
                lastColNum = max(newLastColNum, lastColNum)
        if not firstColNum:
            firstColNum = 0 # Don't crop leftmost blank columns
        if not firstLineNum:
            #firstLineNum = self.findFrameFirstLine(self.mov.currentFrame)
            firstLineNum = 0

        for repeat_count in range(0, play_times):
            frameNum = 0
            for frame in self.mov.frames:
                string = string + ESC_TOPLEFT
                for lineNum in range(firstLineNum, lastLineNum):  # y == lines
                    for colNum in range(firstColNum, lastColNum):
                        char = self.mov.frames[frameNum].content[lineNum][colNum]
                        color = self.mov.frames[frameNum].newColorMap[lineNum][colNum]
                        colorFg = color[0]
                        colorBg = color[1]
                        if self.appState.colorMode == "256":
                            if self.appState.showBgColorPicker == False:
                                colorBg = 0 # black, I hope
                        try:
                            if ircColors:
                                colorCode = self.ansi.getColorCodeIrc(colorFg,colorBg)
                            else:
                                if self.appState.colorMode == "256":
                                    colorCode = self.ansi.getColorCode256(colorFg,colorBg)
                                else:
                                    colorCode = self.ansi.getColorCode(colorFg,colorBg)
                        except KeyError:
                            if ircColors:   # problem? set a default color
                                colorCode = self.ansi.getColorCodeIrc(1,0)
                            else:
                                colorCode = self.ansi.getColorCode(1,0)
                        # If we don't have extended ncurses 6 color pairs,
                        # we don't have background colors.. so write the background as black/0
                        string = string + colorCode + char
                    if ircColors:
                        string = string + '\n'
                    else:
                        string = string + '\r\n'
                frameNum += 1


        try:
            f.write(string)
            saved = True
        except UnicodeEncodeError as encodeError:
            self.notify("Error: Some characters were not compatible with this encoding. File not saved.", pause=True)
            self.notify(f"{encodeError}", pause=True)
            saved = False
            #f.close()
            #return False
        if ircColors:
            string2 = string + '\n'
        else:
            f.write('\033[0m') # color attributes off
            string2 = string + '\r\n'   # final CR+LF (DOS style newlines)
        f.close()
        #return True
        return saved

    def saveAnsiFile(self, filename, lastLineNum=False, lastColNum=False, firstColNum=False, firstLineNum=None, ircColors=False, encoding="default"):
        """ Saves current frame of current movie to ansi file """
        try:
            if encoding == "default":
                f = open(filename, 'w')
            elif encoding == "cp437":
                f = open(filename, 'w', encoding="cp437")
            elif encoding == "utf-8":
                f = open(filename, 'w', encoding="utf-8")
        except:
            self.notify("Could not open file for writing. (Press any key to continue)", pause=True)
            return False
        string = []
        if not lastLineNum: # if we weren't told what lastLineNum is...
            # find it (last line we should save)
            lastLineNum = self.findFrameLastLine(self.mov.currentFrame)
        if not lastColNum:
            lastColNum = self.findFrameLastCol(self.mov.currentFrame)
        if not firstColNum:
            firstColNum = 0 # Don't crop leftmost blank columns
        if not firstLineNum:
            #firstLineNum = self.findFrameFirstLine(self.mov.currentFrame)
            firstLineNum = 0    # also don't crop leading blank lines. rude
        error_encoding = False
        for lineNum in range(firstLineNum, lastLineNum):  # y == lines
            if lineNum % 1000 == 0 or lineNum == lastLineNum-1:
                self.log.debug(
                    'writing ansi',
                    {'lineNum': lineNum+1, 'total': lastLineNum, 'pct': round(((lineNum+1)/lastLineNum)*100, 2), 'colorMode': self.appState.colorMode}
                )
            for colNum in range(firstColNum, lastColNum):
                char = self.mov.currentFrame.content[lineNum][colNum]
                color = self.mov.currentFrame.newColorMap[lineNum][colNum]
                colorFg = color[0]
                colorBg = color[1]
                if self.appState.colorMode == "256":
                    if self.appState.showBgColorPicker == False:
                        colorBg = 0 # black, I hope
                try:
                    if ircColors:
                        colorCode = self.ansi.getColorCodeIrc(colorFg,colorBg)
                    else:
                        if self.appState.colorMode == "256":
                            colorCode = self.ansi.getColorCode256(colorFg,colorBg)
                        else:
                            colorCode = self.ansi.getColorCode(colorFg,colorBg)
                except KeyError:
                    if ircColors:   # problem? set a default color
                        colorCode = self.ansi.getColorCodeIrc(1,0)
                    else:
                        colorCode = self.ansi.getColorCode(1,0)
                # Make sure encoding this character encodes correctly
                try:
                    #char.encode('cp437')
                    char.encode(encoding)
                except UnicodeEncodeError as encodeError:
                    self.notify("Error: Some characters were not compatible with this encoding. File not saved.", pause=True)
                    self.notify(f"line: {lineNum}, col: {colNum} ", pause=True)
                    saved = False
                    error_encoding = True
                    break
                # If we don't have extended ncurses 6 color pairs,
                # we don't have background colors.. so write the background as black/0
                string.append(colorCode + char)
            if ircColors:
                string.append('\n')
            else:
                string.append('\n')
        if not error_encoding:
            try:
                f.write(''.join(string))
                saved = True
            except UnicodeEncodeError as encodeError:
                self.notify("Error: Some characters were not compatible with this encoding. File not saved.", pause=True)
                self.notify(f"{encodeError}", pause=True)
                saved = False
                #f.close()
                #return False
        f.write('\033[0m') # color attributes off
        f.close()
        #return True
        return saved

    def findLastMovieLine(self, movie):    
        """ Cycle through the whole movie, figure out the lowest numbered
            line that == blank on all frames, return that #. Used to trim blank
            lines when saving. """
        movieLastLine = 1
        for frame in movie.frames:
            frameLastLine = self.findFrameLastLine(frame)
            if frameLastLine > movieLastLine:
                movieLastLine = frameLastLine
        return movieLastLine

    def findFirstMovieLine(self, movie):    
        """ Cycle through the whole movie, figure out the highest numbered
            line that == blank on all frames, return that #. Used to trim blank
            lines when saving. """
        movieFirstLine = movie.sizeY
        for frame in movie.frames:
            frameFirstLine = self.findFrameFirstLine(frame)
            if frameFirstLine < movieFirstLine:
                movieFirstLine = frameFirstLine
        return movieFirstLine

    def findFirstMovieCol(self, movie):    
        """ Cycle through the whole movie, figure out the leftmost column that
            == blank on all frames, return that #. Used to trim blank lines
            when saving. """
        movieFirstCol = movie.sizeX
        for frame in movie.frames:
            frameFirstCol = self.findFrameFirstCol(frame)
            if frameFirstCol < movieFirstCol:
                movieFirstCol = frameFirstCol
        return movieFirstCol

    def findLastMovieCol(self, movie):    
        """ Cycle through the whole movie, figure out the rightmost column
            that == blank on all frames, return that #. Used to trim blank
            lines when saving. """
        movieLastCol = 1
        for frame in movie.frames:
            frameLastCol = self.findFrameLastCol(frame)
            if frameLastCol > movieLastCol:
                movieLastCol = frameLastCol
        return movieLastCol

    def findFrameFirstLine(self, frame):
        """ For the given frame, figure out the first non-blank line, return
            that # (aka, first used line of the frame) """
        # start at the first line, work up until we find a character.
        for lineNum in range(0, frame.sizeY):
            for colNum in range(0, frame.sizeX):
                try:
                    if not frame.content[lineNum][colNum] in [' ', '']:
                        return lineNum  # we found a non-empty character
                except Exception as E:
                    pdb.set_trace()
        return 1 # blank frame, only save the first line.

    def findFrameLastLine(self, frame):
        """ For the given frame, figure out the last non-blank line, return
            that # + 1 (aka, last used line of the frame) """
        # start at the last line, work up until we find a character.
        for lineNum in reversed(list(range(0, self.mov.sizeY))):
            #for colNum in range(0, frame.sizeX):
            for colNum in range(0, len(frame.content[lineNum])):
                if not frame.content[lineNum][colNum] in [' ', '']:
                    return lineNum + 1  # we found a non-empty character
        return 1 # blank frame, only save the first line.

    def findFrameLastCol(self, frame):
        """ For the given frame, figure out the last non-blank column, return
            that # + 1 (aka, last used column of the frame) """
        # start at the last column, work back until we find a character.
        #for colNum in reversed(list(range(0, frame.sizeX))):
        #    for lineNum in reversed(list(range(0, frame.sizeY))):
        for colNum in reversed(range(0, self.mov.sizeX)):
            for lineNum in reversed(range(0, self.mov.sizeY)):
                try:
                    if not frame.content[lineNum][colNum] in [' ', '']:
                        return colNum + 1  # we found a non-empty character
                except Exception as E:
                    return colNum - 1
        #pdb.set_trace()
        return 1 # blank frame, only save the first line.

    def findFrameFirstCol(self, frame):
        """ For the given frame, figure out the first non-blank column, return
            that # (aka, first used column of the frame) """
        # start at the first column, work forward until we find a character.
        for colNum in range(0, self.mov.sizeX):
            for lineNum in range(0, self.mov.sizeY):
                if not frame.content[lineNum][colNum] in [' ', '']:
                    return colNum  # we found a non-empty character
        return 1 # blank frame, only save the first line.

    def savePngFile(self, filename, lastLineNum=None, firstLineNum=None, firstColNum=None, lastColNum=None, font='ansi'):
        """ Save to ANSI then convert to PNG """
        if not self.appState.isAppAvail("ansilove"):   # ansilove not found
            self.notify("Ansilove not found in path. Please find it at https://www.ansilove.org/", pause=True)
            return False
        PIL_found = False
        try:
            import PIL
            PIL_found = True
        except ImportError:
            PIL_found = False
        if not PIL_found:
            self.notify("Error: PNG and GIF export requires the Pillow module for Python.")
            return False
        tmpAnsiFileName = filename + '.tmp.ans' # remove this file when done
        tmpPngFileName = filename + '.tmp.ans.png' # remove this file when done
        if not self.saveAnsiFile(tmpAnsiFileName, lastLineNum=lastLineNum, firstLineNum=firstLineNum, firstColNum=firstColNum, lastColNum=lastColNum, encoding="cp437"):
            self.notify("Saving ansi failed, make sure you can write to current directory.")
            return False
        devnull = open('/dev/null', 'w')
        if font == 'ansi':
            ansiLoveReturn = subprocess.call(['ansilove', '-c', str(self.mov.sizeX + 1), tmpAnsiFileName, tmpPngFileName], stdout=devnull)
        else:   # amiga font
            ansiLoveReturn = subprocess.call(['ansilove', '-c', str(self.mov.sizeX + 1), tmpAnsiFileName, "-f", font], stdout=devnull)
        devnull.close()
        os.remove(tmpAnsiFileName)
        if ansiLoveReturn == 0: # this doesnt seem right either, as ansilove always
            pass                  # returns True. 
        else:
            self.notify("Ansilove didn't return success.")
            return False    # stop trying to save png
        # crop out rightmost blank space
        if not lastColNum:
            lastColNum = self.findFrameLastCol(self.mov.currentFrame)
        if not firstColNum:
            #firstColNum = self.findFrameFirstCol(self.mov.currentFrame)    
            # ^ don't truncate the first columns. That's rude.
            firstColNum = 0
        characterWidth = 8  # 9 pixels wide
        from PIL import Image
        cropImage = Image.open(tmpPngFileName)
        cropWidthPixels = (lastColNum - firstColNum) * characterWidth # right
        w,h = cropImage.size
        cropBox = (0, 0, cropWidthPixels, h)  # should be right
        cropImage = cropImage.crop(cropBox)
        finalImage = open(filename, 'wb')
        try:
            cropImage.save(finalImage, "png")
            #self.notify("Saved successfully!")
            finalImage.close()
        except:
            self.notify("Error: Could not crop png.")
            os.remove(tmpPngFileName)
            return False
        os.remove(tmpPngFileName)
        return True


    def saveGifFile(self, filename, font="ansi"):
        try:    # check for PIL/pillow
            import PIL
        except ImportError:
            self.notify("Error: Please install the PIL python module.")
            return False
        tmpPngNames = []
        # switch to first frame
        self.mov.currentFrameNumber = 1
        self.mov.currentFrame = self.mov.frames[self.mov.currentFrameNumber - 1]
        self.refresh()
        firstMovieLineNum = self.findFirstMovieLine(self.mov) # so we can trim
        lastMovieLineNum = self.findLastMovieLine(self.mov) 
        firstMovieColNum = self.findFirstMovieCol(self.mov)
        lastMovieColNum = self.findLastMovieCol(self.mov) 
        for num in range(1, self.mov.frameCount + 1):   # then for each frame
            # make a temp png filename and add it to the list
            tmpPngName = filename + "." + str(num) + ".png"
            tmpPngNames.append(tmpPngName)
            # save the png
            if not self.savePngFile(tmpPngName, lastLineNum=lastMovieLineNum, firstLineNum=firstMovieLineNum, firstColNum=firstMovieColNum, lastColNum=lastMovieColNum, font=font):
                return False
            # If frame has a delay, copy saved file FPS times and add new
            # file names to tmpPngNames.
            if self.mov.currentFrame.delay > 0:
                numOfDelayFramesToAdd = int(self.mov.currentFrame.delay) * int(self.opts.framerate)
                for delayFrameNum in range(1,int(self.mov.currentFrame.delay) * \
                        int(self.opts.framerate)):
                    # eg: 2 second delay, 8fps, means add 16 frames.
                    delayFramePngName = tmpPngName + str(delayFrameNum) + ".png"
                    shutil.copy(tmpPngName, delayFramePngName)
                    tmpPngNames.append(delayFramePngName)
            # go to next frame
            self.mov.nextFrame()
            self.refresh()
        # open all the pngs so we can save them to gif
        from PIL import Image
        pngImages = [Image.open(fn) for fn in tmpPngNames]
        self.appState.sleep_time = (1000.0 / self.opts.framerate) / 1000.0    # or 0.1 == good, too
        self.pngsToGif(filename, pngImages, self.appState.sleep_time)
        for rmFile in tmpPngNames:
            os.remove(rmFile)
        return True

    def pngsToGif(self, outfile, pngImages, sleeptime):
        # create frames
        frames = []
        for frame in pngImages:
            frames.append(frame)
        # Save into a GIF file that loops forever
        frames[0].save(outfile, format='GIF',
               append_images=frames[1:],
               save_all=True,
               duration=sleeptime * 1000, loop=0)

    def showHelp(self):
        self.stopPlaying()
        self.disableMouseReporting()
        self.statusBar.mouseBar.hide()
        self.stdscr.clear()
        if self.appState.hasHelpFile:
            #self.showAnimatedHelpScreen()
            #self.showAnimatedHelpScreen(page=2)
            self.showScrollingHelpScreen()
        else:
            self.showStaticHelp()    

    def showStaticHelp(self):
        self.cursorOff()
        self.stdscr.nodelay(0)
        helpScreenText = '''
                  __                __
                _|  |__ __ _____ __|  |_____ _____ __ __ __
               / _  |  |  |   __|  _  |   __|  _  |  |  |  |\\
              /_____|_____|__|__|_____|__|___\\____|________| |  Durr....
              \\_____________________________________________\\|  v %s

      alt-k - next frame                  alt-' - delete current line
      alt-j - prev frame                  alt-/ - insert line
      alt-n - iNsert current frame clone  alt-, - delete current column.
      alt-N - appeNd empty frame          alt-. - insert new column
      alt-p - start/stop Playback         alt-c - Color picker (256 only)
      alt-d - Delete current frame        alt-m - Menu
      alt-D - set current frame Delay     F1-F10 - insert character
      alt-+/alt-- increase/decrease FPS   alt-z - undo
      alt-M - Move current frame          alt-r - Redo
      alt-up - next fg color              alt-s - Save
      alt-down - prev fg color            alt-o - Open
      alt-right - next bg color           alt-q - Quit
      alt-left - prev bg color            alt-h - Help
      alt-R - set playback/edit Range     alt-pgdn - next character set
      alt-g - Go to frame #               alt-pgup - prev character set

Help file could not be found or hasn't loaded yet.
If this persists, You might want to reinstall Durdraw...
''' % self.appState.durVer 
        # remove the blank first line from helpScreenText..
        # it's easier to edit here with the blank first line.
        helpScreenText = '\n'.join(helpScreenText.split('\n')[1:]) 
        self.clearStatusLine()
        self.addstr(0, 0, helpScreenText)
        self.promptPrint("* Press the ANY key (or click) to continue *")
        self.stdscr.getch()
        self.stdscr.clear()
        self.cursorOn()
        if self.playing == True:
            self.stdscr.nodelay(1)

    def activate_heat_code(self):
        # hell's inferno
        if self.appState.inferno == None:
            inferno_fullpath = pathlib.Path(__file__).parent.joinpath("help/inferno.dur")
            self.appState.inferno, self.appState.inferno_opts = self.appState.loadDurFileToMov(inferno_fullpath)
        self.enterViewMode(mov=self.appState.inferno, opts=self.appState.inferno_opts)
        #self.notify("heat code activated")

    def hardRefresh(self):
        #self.stdscr.clear()
        self.stdscr.redrawwin()
        self.refresh()

    def drawFrame(self, refreshScreen=True, frame=None, topLine = 0, col_offset = 0, line_offset = 0, preview=False):          # rename to redraw()?
        """ Like refresh() below, but only draws the frame passed in, not a whole movie. """
        #topLine = self.appState.topLine
        topLine = 0
        # Figure out the last line to draw
        lastLineToDraw = topLine + self.appState.realmaxY - 3 # right above the status line
        if lastLineToDraw > frame.sizeY:
            lastLineToDraw = frame.sizeY
        screenLineNum = 0
        firstCol = self.appState.firstCol
        lastCol = min(frame.sizeX, self.appState.realmaxX + firstCol)
        # Draw each character
        for linenum in range(topLine, lastLineToDraw):
            line = frame.content[linenum]
            for colnum in range(firstCol, lastCol):
                charColor = frame.newColorMap[linenum][colnum]
                charContent = str(line[colnum])
                try:
                    # set ncurss color pair
                    cursesColorPair = self.ansi.colorPairMap[tuple(charColor)] 
                except: # Or if we can't, fail to the terminal's default color
                    cursesColorPair = 0
                if charColor[0] > 8 and charColor[0] <= 16 and self.appState.colorMode == "16":    # bright color
                    self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair) | curses.A_BOLD)
                elif charColor[0] > 7 and charColor[0] <= 15 and self.appState.colorMode == "256":    # bright color
                    self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair) | curses.A_BOLD)
                # If the mouse cursor is over Fg: 1 Bg:1 in 16 color mode, aka Black on Black
                # then print with defualt charaacters instead. This should prevent the cursor from
                # disappearing, as well as let you preview "invisible" text under the cursor.
                else:
                    self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair))
            # draw border on right edge of line
            if not preview and self.appState.drawBorders and screenLineNum + topLine < self.frame.sizeY:
                self.addstr(screenLineNum, frame.sizeX, ": ", curses.color_pair(self.appState.theme['borderColor']))
            screenLineNum += 1
        # draw bottom border
        #if self.appState.drawBorders and screenLineNum < self.realmaxY - 3 :
        if not preview and self.appState.drawBorders and screenLineNum + topLine == frame.sizeY:
            if screenLineNum < self.statusBarLineNum:
                borderWidth = min(frame.sizeX, self.realmaxX)
                self.addstr(screenLineNum, 0, "." * borderWidth, curses.color_pair(self.appState.theme['borderColor']))
                self.addstr(screenLineNum, frame.sizeX, ": ", curses.color_pair(self.appState.theme['borderColor']))
        screenLineNum += 1
        #spaceMultiplier = mov.sizeX + 1
        spaceMultiplier = self.realmaxY
        #for x in range(screenLineNum, self.realmaxY - 2):
        #    self.addstr(x, 0, " " * spaceMultiplier)
        #curses.panel.update_panels()
        if refreshScreen:
            self.stdscr.refresh()

    def refresh(self, refreshScreen=True, mov=None, col_offset = 0, line_offset = 0, preview=False, topLine=None):          # rename to redraw()?
        """Refresh the screen"""
        if topLine == None:
            topLine = self.appState.topLine
        if self.appState.playingHelpScreen_2:
            mov = self.appState.helpMov_2
        elif self.appState.playingHelpScreen:
            mov = self.appState.helpMov
        else:
            if mov == None:
                mov = self.mov
        # Figure out the last line to draw
        lastLineToDraw = topLine + self.appState.realmaxY - 2 # right above the status line
        if self.appState.playOnlyMode:
            lastLineToDraw += 2
        if lastLineToDraw > mov.sizeY:
            lastLineToDraw = mov.sizeY
        screenLineNum = 0
        firstCol = self.appState.firstCol
        lastCol = min(mov.sizeX, self.appState.realmaxX + firstCol)
        #if not self.appState.playOnlyMode:
        #    self.cursorOff()
        # Draw each character
        for linenum in range(topLine, lastLineToDraw):
            line = mov.currentFrame.content[linenum]
            for colnum in range(firstCol, lastCol):
                charColor = mov.currentFrame.newColorMap[linenum][colnum]
                charContent = str(line[colnum])

                if self.appState.cursorMode == "Paint" and not self.playing and not self.appState.playingHelpScreen:
                    if self.appState.brush != None:
                        # draw brush preview
                        # If we're drawing within the brush area:
                        new_sizeX = self.appState.brush.sizeX 
                        half_brush_height = int(new_sizeX  / 2) 
                        new_sizeY = self.appState.brush.sizeY 
                        half_brush_width = int(new_sizeY  / 2) 
                        if linenum in range(self.appState.mouse_line + topLine - half_brush_height, self.appState.mouse_line + self.appState.brush.sizeX + topLine - half_brush_height):
                            if colnum in range(self.appState.mouse_col + self.appState.firstCol - half_brush_width, self.appState.mouse_col + self.appState.brush.sizeY + self.appState.firstCol - half_brush_width):
                                brush_line = linenum - self.appState.mouse_line - topLine + half_brush_height 
                                brush_col = colnum - self.appState.mouse_col - self.appState.firstCol + half_brush_width
                                try:
                                    brushChar = self.appState.brush.content[brush_col][brush_line]
                                except IndexError:
                                    # This should really never happen now.
                                    self.notify(f"Index error: bcol: {brush_col}, bline: {brush_line}, col: {colnum}, line: {linenum}, mcol: {self.appState.mouse_col}, {self.appState.mouse_line}", pause=False)
                                    brushChar = ' '
                                # invisible background for brushes
                                if brushChar == ' ':
                                    pass
                                else:
                                    # It's a character that we should draw as a brush preview
                                    if self.appState.renderMouseCursor:
                                        charContent = brushChar
                                        charColor = self.appState.brush.newColorMap[brush_col][brush_line]

                elif self.appState.cursorMode == "ABrush" and not self.playing and not self.appState.playingHelpScreen:
                    if self.appState.animBrush.is_set():
                        # draw animation brush preview
                        # If we're drawing within the brush area:
                        half_brush_height = int(self.appState.animBrush.current_frame().sizeX  / 2)
                        half_brush_width = int(self.appState.animBrush.current_frame().sizeY  / 2)
                        if linenum in range(self.appState.mouse_line + topLine - half_brush_height, self.appState.mouse_line + self.appState.animBrush.current_frame().sizeX + topLine - half_brush_height):
                            if colnum in range(self.appState.mouse_col + self.appState.firstCol - half_brush_width, self.appState.mouse_col + self.appState.animBrush.current_frame().sizeY + self.appState.firstCol - half_brush_width):
                                brush_line = linenum - self.appState.mouse_line - topLine + half_brush_height 
                                brush_col = colnum - self.appState.mouse_col - firstCol + half_brush_width 
                                try:
                                    brushChar = self.appState.animBrush.current_frame().content[brush_col][brush_line]
                                except IndexError:
                                    # This should really never happen now.
                                    #self.notify(f"Index error: bcol: {brush_col}, bline: {brush_line}, col: {colnum}, line: {linenum}, mcol: {self.appState.mouse_col}, {self.appState.mouse_line}", pause=False)
                                    brushChar = ' '
                                # invisible background for brushes
                                if brushChar == ' ':
                                    pass
                                else:
                                    charContent = brushChar
                                    charColor = self.appState.animBrush.current_frame().newColorMap[brush_col][brush_line]


                if linenum == self.appState.mouse_line + topLine and colnum == self.appState.mouse_col + self.appState.firstCol:
                    if self.appState.cursorMode == "Draw" and not self.playing and not self.appState.playingHelpScreen:  # Drawing preview instead
                        if self.appState.renderMouseCursor:
                            charContent = self.appState.drawChar
                            charColor = [self.colorfg, self.colorbg]
                try:
                    # set ncurss color pair
                    cursesColorPair = self.ansi.colorPairMap[tuple(charColor)] 
                except: # Or if we can't, fail to the terminal's default color
                    cursesColorPair = 0
                injecting = False
                if self.appState.can_inject and self.appState.colorMode == "256":
                    injecting = True
                if charColor[0] > 8 and charColor[0] <= 16 and self.appState.colorMode == "16":    # bright color
                    self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair) | curses.A_BOLD)
                elif charColor[0] > 7 and charColor[0] <= 15 and self.appState.colorMode == "256":    # bright color
                    # Let's try injecting!
                    if injecting:
                        moveCode = f"\x1b[{screenLineNum + 1};{colnum - self.appState.firstCol + 1}H"
                        colorCode = self.ansi.getColorCode256(charColor[0],charColor[1])
                        sys.stdout.write(moveCode)
                        sys.stdout.write(colorCode)
                        sys.stdout.write(charContent)
                        pass
                        #self.addstr(screenLineNum, colnum - self.appState.firstCol, charContent)
                    else:
                        self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair) | curses.A_BOLD)
                # If the mouse cursor is over Fg: 1 Bg:1 in 16 color mode, aka Black on Black
                # then print with defualt charaacters instead. This should prevent the cursor from
                # disappearing, as well as let you preview "invisible" text under the cursor.
                elif not self.appState.playOnlyMode and colnum + 1 == self.xy[1] and linenum == self.xy[0]:    # under the cursor
                    if self.appState.colorMode == "16":
                        visible_color_pair = self.ansi.colorPairMap[(self.appState.defaultFgColor, self.appState.defaultBgColor)] 
                        #self.addstr(screenLineNum, colnum, "X", visible_color_pair)
                        # black on black
                        if charColor[0] == 1 and charColor[1] == 0 or \
                          charColor[0] == 1 and charColor[1] == 8:
                            # make it show
                            self.addstr(screenLineNum, colnum, charContent, visible_color_pair)
                        # not black on black
                        else:   # 16 color Normal character, under the cursor. No funny business. Print to the screen
                            self.addstr(screenLineNum, colnum - self.appState.firstCol, charContent, curses.color_pair(cursesColorPair))
                    else:   # 256 color Normal character, under the cursor. No funny business. Print to the screen
                        self.addstr(screenLineNum, colnum - self.appState.firstCol, charContent, curses.color_pair(cursesColorPair))
                else:   # Normal character. No funny business. Print to the screen
                    #injecting = True
                    if injecting and charColor[1] != 0:
                        #self.stdscr.move(screenLineNum, colnum - self.appState.firstCol)
                        #self.stdscr.refresh()
                        moveCode = f"\x1b[{screenLineNum + 1};{colnum - self.appState.firstCol + 1}H"
                        colorCode = self.ansi.getColorCode256(charColor[0],charColor[1])
                        #sys.stdout.write(f"\x1b[38:5:{charColor[0]}m")   # FG
                        sys.stdout.write(moveCode)
                        sys.stdout.write(colorCode)
                        #sys.stdout.write(f"\x1b[48:5:{charColor[1]}m")   # BG
                        sys.stdout.write(charContent)
                        #time.sleep(0.001)
                        #self.stdscr.refresh()
                        #self.notify("Injected", wait_time=40)
                        #sys.stdout.write("\x1b[48:5:46m")
                        #sys.stdout.write("\x1b[38:5:19m")
                        #self.addstr(screenLineNum, colnum - self.appState.firstCol, f"{charContent}")
                        pass
                        #self.addstr(screenLineNum, colnum - self.appState.firstCol, charContent)
                    else:
                        self.addstr(screenLineNum + line_offset, colnum - self.appState.firstCol + col_offset, charContent, curses.color_pair(cursesColorPair))
            # draw border on right edge of line
            if not preview and self.appState.drawBorders and screenLineNum + topLine < self.mov.sizeY:
                self.addstr(screenLineNum, mov.sizeX, ": ", curses.color_pair(self.appState.theme['borderColor']))
            screenLineNum += 1
        # draw bottom border
        #if self.appState.drawBorders and screenLineNum < self.realmaxY - 3 :
        if not preview and self.appState.drawBorders and screenLineNum + topLine == self.mov.sizeY:
            if screenLineNum < self.statusBarLineNum:
                borderWidth = min(mov.sizeX, self.realmaxX)
                self.addstr(screenLineNum, 0, "." * borderWidth, curses.color_pair(self.appState.theme['borderColor']))
                self.addstr(screenLineNum, mov.sizeX, ": ", curses.color_pair(self.appState.theme['borderColor']))
                self.addstr(screenLineNum + 1, 0, " " * borderWidth, curses.color_pair(self.appState.theme['borderColor']))
                self.addstr(screenLineNum + 1, mov.sizeX, "  ", curses.color_pair(self.appState.theme['borderColor']))
        screenLineNum += 1
        #spaceMultiplier = mov.sizeX + 1
        spaceMultiplier = self.realmaxY
        for x in range(screenLineNum, self.realmaxY - 2):
            self.addstr(x, 0, " " * spaceMultiplier)
        if not preview:
            curses.panel.update_panels()
        if self.appState.playingHelpScreen:
            self.addstr(self.statusBarLineNum + 1, 0, "Up/Down, Pgup/Pgdown, Home/End or Mouse Wheel to scroll. Enter or Esc to exit.", curses.color_pair(self.appState.theme['promptColor']))
        #if not self.appState.playOnlyMode:
        #    self.cursorOn()
        if refreshScreen:
            self.stdscr.refresh()

    def addColToCanvas(self):
        self.undo.push()    # window is big enough
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        for frameNum in range(0, len(self.mov.frames)):
            for x in range(len(self.mov.frames[frameNum].content)):
                self.mov.frames[frameNum].content[x].insert(self.xy[1] - 1, ' ')
                self.mov.frames[frameNum].newColorMap[x].insert(self.xy[1] - 1, [fg,bg])
                self.mov.frames[frameNum].sizeX += 1
        self.mov.sizeX += 1
        #self.mov.currentFrame.sizeX += 1
        self.opts.sizeX += 1
        self.hardRefresh()

    def delColFromCanvas(self):
        if self.mov.sizeX > 1 and self.xy[1] <= self.mov.sizeX:
            self.undo.push()
            for frameNum in range(0, len(self.mov.frames)):     # Pop current column from every
                for x in range(len(self.mov.frames[frameNum].content)):     # line
                    self.mov.frames[frameNum].content[x].pop(self.xy[1] - 1)
                    self.mov.frames[frameNum].newColorMap[x].pop(self.xy[1] - 1)
                self.mov.frames[frameNum].sizeX -= 1
            self.mov.sizeX -= 1
            #self.mov.currentFrame.sizeX -= 1
            self.opts.sizeX -= 1
            self.hardRefresh()
        if self.xy[1] == self.mov.sizeX + 1:
            self.move_cursor_left()
        self.hardRefresh()

    def addLineToCanvas(self):
        self.undo.push()
        fg = self.appState.defaultFgColor
        bg = self.appState.defaultBgColor
        for frameNum in range(0, len(self.mov.frames)):
            self.mov.frames[frameNum].content.insert(self.xy[0], list(' ' * self.mov.sizeX))
            self.mov.frames[frameNum].newColorMap.insert(self.xy[0], [[fg,bg]] * self.mov.sizeX)
            self.mov.frames[frameNum].sizeY += 1
        self.mov.sizeY += 1
        #self.mov.currentFrame.sizeY += 1
        self.opts.sizeY += 1

    def delLineFromCanvas(self):
        if self.mov.sizeY > 1 and self.xy[0] != self.mov.sizeY:
            self.undo.push()
            for frameNum in range(0, len(self.mov.frames)):
                self.mov.frames[frameNum].content.pop(self.xy[0])
                self.mov.frames[frameNum].newColorMap.pop(self.xy[0])
                self.mov.frames[frameNum].sizeY -= 1
            self.mov.sizeY -= 1
            #self.mov.currentFrame.sizeY -= 1
            self.opts.sizeY -= 1
            self.hardRefresh()
        if self.xy[0] == self.mov.sizeY: # We're on the last line, and just deleted it.
            self.move_cursor_up()

    def addCol(self, frange=None):
        """Insert column at position of cursor"""
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        self.undo.push()
        if frange:  # framge range
            for frameNum in range(frange[0] - 1, frange[1]):
                for x in range(len(self.mov.frames[frameNum].content)):
                    self.mov.frames[frameNum].content[x].insert(self.xy[1] - 1, ' ')
                    self.mov.frames[frameNum].content[x].pop()
                    self.mov.frames[frameNum].newColorMap[x].insert(self.xy[1] - 1, [fg,bg])
                    self.mov.frames[frameNum].newColorMap[x].pop()
        else:
            for x in range(len(self.mov.currentFrame.content)):
                self.mov.currentFrame.content[x].insert(self.xy[1] - 1, ' ')
                self.mov.currentFrame.content[x].pop()
                self.mov.currentFrame.newColorMap[x].insert(self.xy[1] - 1, [fg,bg])
                self.mov.currentFrame.newColorMap[x].pop()
        # insert bit here to shift color map to the right from the column
        # onward. how: start at top right character, work down to bottom 
        # copying the color from the character to the left.
        # Then move left a column and repeat, etc, until you're at self.xy[1] -1 :).
        self.refresh()

    def delCol(self, frange=None):
        """Erase column at position of cursor"""
        self.undo.push()
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        if frange:  # framge range
            for frameNum in range(frange[0] - 1, frange[1]):
                for x in range(len(self.mov.frames[frameNum].content)):     # Pop current column from every
                    self.mov.frames[frameNum].content[x].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].content[x].append(' ')         # at the end of each line.
                    self.mov.frames[frameNum].newColorMap[x].pop(self.xy[1] - 1)     # line & add a blank
                    self.mov.frames[frameNum].newColorMap[x].append([fg,bg])         # at the end of each line.
        else:
            for x in range(len(self.mov.currentFrame.content)):         # Pop current column from every
                self.mov.currentFrame.content[x].pop(self.xy[1] - 1)     # line & add a blank
                self.mov.currentFrame.content[x].append(' ')         # at the end of each line.
                self.mov.currentFrame.newColorMap[x].pop(self.xy[1] - 1)     # line & add a blank
                self.mov.currentFrame.newColorMap[x].append([fg,bg])         # at the end of each line.
        self.hardRefresh()

    def delLine(self, frange=None):
        """delete current line""" 
        self.undo.push()
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        if frange:
            for frameNum in range(frange[0] - 1, frange[1]):
                self.mov.frames[frameNum].content.pop(self.xy[0])
                self.mov.frames[frameNum].content.append([])
                self.mov.frames[frameNum].content[len(self.mov.frames[frameNum].content) - 1] = list(' ' * self.mov.sizeX)
                self.mov.frames[frameNum].newColorMap.pop(self.xy[0])
                self.mov.frames[frameNum].newColorMap.append([])
                self.mov.frames[frameNum].newColorMap[len(self.mov.frames[frameNum].newColorMap) - 1] = [[fg,bg]] * self.mov.sizeX
        else:
            self.mov.currentFrame.content.pop(self.xy[0])
            self.mov.currentFrame.content.append([])
            self.mov.currentFrame.content[len(self.mov.currentFrame.content) - 1] = list(' ' * self.mov.sizeX)
            self.mov.currentFrame.newColorMap.pop(self.xy[0])
            self.mov.currentFrame.newColorMap.append([])
            self.mov.currentFrame.newColorMap[len(self.mov.currentFrame.newColorMap) - 1] = [[fg,bg]] * self.mov.sizeX
        self.hardRefresh()

    def addLine(self, frange=None):
        """Insert new line"""   
        fg, bg = self.appState.defaultFgColor, self.appState.defaultBgColor
        self.undo.push()
        if frange:
            for frameNum in range(frange[0] - 1, frange[1]):
                self.mov.frames[frameNum].content.insert(self.xy[0], list(' ' * self.mov.sizeX))
                self.mov.frames[frameNum].content.pop()
                self.mov.frames[frameNum].newColorMap.insert(self.xy[0], [[fg,bg]] * self.mov.sizeX)
                self.mov.frames[frameNum].newColorMap.pop()
                self.refresh()
        else:
            self.mov.currentFrame.content.insert(self.xy[0], list(' ' * self.mov.sizeX))
            self.mov.currentFrame.content.pop()
            self.mov.currentFrame.newColorMap.insert(self.xy[0], [[fg,bg]] * self.mov.sizeX)
            self.mov.currentFrame.newColorMap.pop()
        self.refresh()

    def startSelecting(self, firstkey=None, mouse=False):   # firstkey is the key the user was
        #pressing. left, right, etc
        """Mark selection for copy/cut/move - trigger with shift-arrow-keys"""
        # any other key returns (cancels)
        # print message: "Select mode - Enter to select, Esc to cancel"
        self.undo.push()
        #if mouse:
        #    _, mouseX, mouseY, _, mouseState = curses.getmouse()
        #    startPoint = [mouseY, mouseX]
        #else:
        #    startPoint =  [self.xy[0],  self.xy[1]]   # set to wherever the cursor is
        startPoint =  [self.xy[0],  self.xy[1]]   # set to wherever the cursor is
        endPoint = startPoint
        selecting = True
        self.stdscr.nodelay(0)  # wait for getch input
        c = firstkey
        if mouse:
            self.pressingButton = True
            self.enableMouseReporting()
        else:
            self.clearStatusBar()
        while selecting:
            endPoint =  [self.xy[0],  self.xy[1]]   # set to wherever the cursor is
            self.refresh()
            if not mouse:
                self.addstr(self.statusBarLineNum + 1, 0, f"Use arrow keys to make selection, enter when done.")
            # draw block area on top of drawing area
            mov = self.mov
            if endPoint[0] >= startPoint[0]:    # if we're moving right of start point
                firstLineNum = startPoint[0]
                lastLineNum = endPoint[0]
            else:   # otherwise, we're moving left
                lastLineNum = startPoint[0]
                firstLineNum = endPoint[0]
            if endPoint[1] >= startPoint[1]:    # we're moving down from start point
                firstColNum = startPoint[1]
                lastColNum = endPoint[1]
            else:   # we're moving up from start point
                lastColNum = startPoint[1]
                firstColNum = endPoint[1]
            # draw selected area inverse
            for linenum in range(firstLineNum, lastLineNum + 1):
                for colnum in range(firstColNum - 1, lastColNum):
                    #if colnum == self.mov.sizeX - 1:   # prevent overflow on last line
                    #    colnum -= 1
                    try:
                        charColor = mov.currentFrame.newColorMap[linenum][colnum]
                    except Exception as E:
                        self.notify(f"Exception E: {E}")
                        linenum = linenum - 1
                        charColor = mov.currentFrame.newColorMap[linenum][colnum]
                        #pdb.set_trace()
                    try: # set ncurss color pair
                        cursesColorPair = self.ansi.colorPairMap[tuple(charColor)] 
                    except: # Or if we can't, fail to the terminal's default color
                        cursesColorPair = 0
                    self.addstr(linenum - self.appState.topLine, colnum - self.appState.firstCol, mov.currentFrame.content[linenum][colnum], curses.color_pair(cursesColorPair) | curses.A_REVERSE)
            width = lastColNum - firstColNum + 1
            height = lastLineNum - firstLineNum + 1
            # end draw block area
            #self.stdscr.redrawwin()
            c = self.stdscr.getch()
            if c in [98, curses.KEY_LEFT, curses.KEY_SLEFT]:
                self.move_cursor_left()
            elif c in [98, curses.KEY_RIGHT, curses.KEY_SRIGHT]:
                #if colnum == self.mov.sizeX - 1:   # prevent overflow on last line
                self.move_cursor_right()
            # 337 and 520 - shift-up, 336 and 513 = shift-down
            elif c in [339, curses.KEY_PPAGE]:  # page up
                self.move_cursor_pgup()
            elif c in [338, curses.KEY_NPAGE]:  # page down
                self.move_cursor_pgdown()
            elif c in [98, curses.KEY_UP, 337, 520]:
                self.move_cursor_up()
            elif c in [98, curses.KEY_DOWN, 336, 513]:
                self.move_cursor_down()
            elif c in [339, curses.KEY_HOME]:  # 339 = home
                self.xy[1] = 1
            elif c in [338, curses.KEY_END]:   # 338 = end
                self.xy[1] = self.mov.sizeX - 1
            elif c in [13, curses.KEY_ENTER]:
                self.disableMouseReporting()
                self.selectedPrompt([firstLineNum, firstColNum], height, width)
                selecting = False
            elif c == curses.KEY_MOUSE:
                try:
                    _, mouseX, mouseY, _, mouseState = curses.getmouse()
                except:
                    pass
                realmaxY,realmaxX = self.realstdscr.getmaxyx()
                # enable mouse tracking only when the button is pressed
                if not self.appState.hasMouseScroll:
                    curses.BUTTON5_PRESSED = 0
                    curses.BUTTON4_PRESSED = 0
                try:
                    curses.BUTTON5_PRESSED
                except:
                    curses.BUTTON5_PRESSED = 0
                try:
                    curses.BUTTON4_PRESSED
                except:
                    curses.BUTTON4_PRESSED = 0
                if mouseState & curses.BUTTON4_PRESSED:   # wheel up
                    if mouseY < self.mov.sizeY and mouseX < self.mov.sizeX \
                        and mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum:
                        # We're in in edit/canvas area
                        self.move_cursor_up()
                elif mouseState & curses.BUTTON5_PRESSED:   # wheel down
                    if mouseY < self.mov.sizeY and mouseX < self.mov.sizeX \
                        and mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum:
                        # We're in in edit/canvas area
                        self.move_cursor_down()
                if mouseState & curses.BUTTON1_CLICKED or mouseState & curses.BUTTON1_DOUBLE_CLICKED:
                    self.pressingButton = False
                    selecting = False
                    break
                elif mouseState & curses.BUTTON1_PRESSED:
                    if mouseY < self.mov.sizeY and mouseX < self.mov.sizeX \
                        and mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum:
                        if not self.pressingButton:
                            newPointCol = mouseX + self.appState.firstCol # set cursor position
                            newPointLine = mouseY + self.appState.topLine
                            startPoint =  [newPointLine,  newPointCol]   # set to wherever the cursor is
                        # We're in in edit/canvas area
                        self.enableMouseReporting()
                        #self.pressingButton = True
                elif mouseState & curses.BUTTON1_RELEASED:
                    self.pressingButton = False
                    self.disableMouseReporting()
                    prompt_result = self.selectedPrompt([firstLineNum, firstColNum], height, width)
                    if prompt_result:
                        mouseX, mouseY = prompt_result
                        newPointCol = mouseX + self.appState.firstCol # set cursor position
                        newPointLine = mouseY + self.appState.topLine
                        startPoint =  [newPointLine,  newPointCol]   # set to wherever the cursor is
                        self.enableMouseReporting()
                        self.pressingButton = True
                        # If selectedPrompt returns True, user clicked the mouse to redo selection.
                    else:
                        # Otherwise, assume prompt completed or canceled.
                        selecting = False
                if self.pressingButton:
                    if mouseY < self.mov.sizeY and mouseX < self.mov.sizeX \
                        and mouseY + self.appState.topLine < self.appState.topLine + self.statusBarLineNum:
                        # We're in in edit/canvas area
                        self.xy[1] = mouseX + self.appState.firstCol # set cursor position
                        self.xy[0] = mouseY + self.appState.topLine
                            

            elif c == 27:   # esc
                selecting = False
        if self.playing:
            self.stdscr.nodelay(1)
        else:
            self.stdscr.nodelay(0)

    def selectedPrompt(self, origin, height, width):
        # Ask user what operation they want, and then do it on the selected area
        # copy, cut, fill, or copy into all frames :)
        #pdb.set_trace()
        prompting = True
        firstLineNum = origin[0]
        firstColNum = origin[1]
        self.clearStatusBar()
        self.promptPrint("[C]opy, Cu[t], [D]elete, [F]ill, Co[l]or, Flip [X/Y], Make [B]rush, Copy Ani[m]ation, copy to [A]ll Frames in range? " )

        firstLineNum = origin[0]
        firstColNum = origin[1]
        lastLineNum = firstLineNum + height
        lastColNum = firstColNum + width 
        # draw selected area inverse
        for linenum in range(firstLineNum, lastLineNum):
            for colnum in range(firstColNum - 1, lastColNum - 1):
                #if colnum == self.mov.sizeX - 1:   # prevent overflow on last line
                #    colnum -= 1
                try:
                    charColor = self.mov.currentFrame.newColorMap[linenum][colnum]
                except Exception as E:
                    self.notify(f"Exception E: {E}")
                    linenum = linenum - 1
                    charColor = self.mov.currentFrame.newColorMap[linenum][colnum]
                    #pdb.set_trace()
                try: # set ncurss color pair
                    cursesColorPair = self.ansi.colorPairMap[tuple(charColor)] 
                except: # Or if we can't, fail to the terminal's default color
                    cursesColorPair = 0
                self.addstr(linenum - self.appState.topLine, colnum - self.appState.firstCol, self.mov.currentFrame.content[linenum][colnum], curses.color_pair(cursesColorPair) | curses.A_REVERSE)


        while prompting:
            prompt_ch = self.stdscr.getch()
            if prompt_ch == curses.KEY_MOUSE:
                _, mouseX, mouseY, _, mouseState = curses.getmouse()
                # Button clicked...
                if mouseState & curses.BUTTON1_CLICKED or mouseState & curses.BUTTON1_DOUBLE_CLICKED or mouseState:
                    # clicked, so set position and cancel.
                    self.xy[1] = mouseX + self.appState.firstCol # set cursor position
                    self.xy[0] = mouseY + self.appState.topLine
                    prompting = False
                    self.pressingButton = False
                elif mouseState & curses.BUTTON1_PRESSED:
                    # dragged, so return to selecting
                    if mouseY + self.appState.topLine < self.mov.sizeY and mouseX + self.appState.firstCol < self.mov.sizeX and mouseY < self.statusBarLineNum:
                        return mouseX, mouseY
                    # otherwise, cancel.
                    else:
                        prompting = False
            try:
                if chr(prompt_ch) in ['c', 'C']:    # Copy
                    self.copySegmentToClipboard([firstLineNum, firstColNum], height, width)
                    prompting = False
            except ValueError:
                break
            if chr(prompt_ch) in ['m', 'M']:    # Copy Animation
                self.copyAnimToClipboard([firstLineNum, firstColNum], height, width)
                prompting = False
            if chr(prompt_ch) in ['b', 'B']:    # Make Brush
                self.clearStatusBar()
                self.promptPrint("Normal [B]rush, or [A]nimation brush? " )
                while prompting:
                    prompt_ch = self.stdscr.getch()
                    if chr(prompt_ch) in ['b', 'B']:    # Normal Brush
                        self.copySegmentToBrush([firstLineNum, firstColNum], height, width)
                        prompting = False
                    elif chr(prompt_ch) in ['a', 'A']:    # Animation Brush
                        #self.copySegmentToBrush([firstLineNum, firstColNum], height, width)
                        self.copyAnimToBrush([firstLineNum, firstColNum], height, width)
                        prompting = False
                    elif prompt_ch == 27:  # esc, cancel
                        prompting = False
                    prompting = False
                break   # to prevent triggering "a" copy to all frames
            #if chr(prompt_ch) in ['m', 'M']:    # move
            #    prompting = False
            elif chr(prompt_ch) in ['x', 'X']:    # flip horizontally
                self.flipSegmentHorizontal([firstLineNum, firstColNum], height, width)
                #prompting = False
                self.refresh()
            elif chr(prompt_ch) in ['y', 'Y']:    # flip vertically 
                self.flipSegmentVertical([firstLineNum, firstColNum], height, width)
                #prompting = False
                self.refresh()
            #    self.undo.push()
            #    self.mov.currentFrame.flip_horizontal()
            if chr(prompt_ch) in ['t', 'T']:    # Cut to clipboard
                self.clearStatusBar()
                if self.mov.hasMultipleFrames():
                    self.promptPrint("Cut across all frames in playback range (Y/N)? ")
                    askingAboutRange = True
                else:
                    self.copySegmentToClipboard([firstLineNum, firstColNum], height, width)
                    self.undo.push()
                    self.deleteSegment([firstLineNum, firstColNum], height, width)
                    askingAboutRange = False
                while askingAboutRange:
                    prompt_ch = self.stdscr.getch()
                    if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                        self.copySegmentToClipboard([firstLineNum, firstColNum], height, width)
                        self.undo.push()
                        self.deleteSegment([firstLineNum, firstColNum], height, width, frange=self.appState.playbackRange)
                        askingAboutRange = False
                    if chr(prompt_ch) in ['n', 'N']:    # No, only one frame
                        self.copySegmentToClipboard([firstLineNum, firstColNum], height, width)
                        self.undo.push()
                        self.deleteSegment([firstLineNum, firstColNum], height, width)
                        askingAboutRange = False
                    elif prompt_ch == 27:  # esc, cancel
                        askingAboutRange = False
                prompting = False
            elif chr(prompt_ch) in ['d', 'D']:    # delete/clear
                self.clearStatusBar()
                if self.mov.hasMultipleFrames():
                    self.promptPrint("Delete across all frames in playback range (Y/N)? ")
                    askingAboutRange = True
                else:
                    self.undo.push()
                    self.deleteSegment([firstLineNum, firstColNum], height, width)
                    askingAboutRange = False
                while askingAboutRange:
                    prompt_ch = self.stdscr.getch()
                    if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                        self.undo.push()
                        self.deleteSegment([firstLineNum, firstColNum], height, width, frange=self.appState.playbackRange)
                        askingAboutRange = False
                    if chr(prompt_ch) in ['n', 'N']:    # yes, all range
                        self.undo.push()
                        self.deleteSegment([firstLineNum, firstColNum], height, width)
                        askingAboutRange = False
                    elif prompt_ch == 27:  # esc, cancel
                        askingAboutRange = False
                prompting = False
            elif chr(prompt_ch) in ['l', 'L']:    # color
                self.clearStatusBar()
                if self.mov.hasMultipleFrames():
                    self.promptPrint("Color across all frames in playback range (Y/N)? ")
                    askingAboutRange = True
                else:
                    self.undo.push()
                    self.colorSegment([firstLineNum, firstColNum], height, width)
                    askingAboutRange = False
                while askingAboutRange:
                    prompt_ch = self.stdscr.getch()
                    if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                        self.undo.push()
                        self.colorSegment([firstLineNum, firstColNum], height, width, frange=self.appState.playbackRange)
                        askingAboutRange = False
                    if chr(prompt_ch) in ['n', 'N']:    # yes, all range
                        self.undo.push()
                        self.colorSegment([firstLineNum, firstColNum], height, width)
                        askingAboutRange = False
                    elif prompt_ch == 27:  # esc, cancel
                        askingAboutRange = False
                prompting = False
            elif chr(prompt_ch) in ['f', 'F']:    # fill
                self.clearStatusBar()
                self.promptPrint(f"Enter fill character, or press enter for {self.appState.drawChar}: ")
                askingAboutChar = True
                canceled = False
                drawChar = 'X'
                prompt_ch = self.stdscr.getch()
                if prompt_ch == 27:     # esc, cancel
                    canceled = True
                elif prompt_ch in [13, curses.KEY_ENTER]:
                    drawChar = self.appState.drawChar
                elif prompt_ch in [curses.KEY_F1]:
                    drawChar = chr(self.chMap['f1'])
                elif prompt_ch in [curses.KEY_F2]:
                    drawChar = chr(self.chMap['f2'])
                elif prompt_ch in [curses.KEY_F3]:
                    drawChar = chr(self.chMap['f3'])
                elif prompt_ch in [curses.KEY_F4]:
                    drawChar = chr(self.chMap['f4'])
                elif prompt_ch in [curses.KEY_F5]:
                    drawChar = chr(self.chMap['f5'])
                elif prompt_ch in [curses.KEY_F6]:
                    drawChar = chr(self.chMap['f6'])
                elif prompt_ch in [curses.KEY_F7]:
                    drawChar = chr(self.chMap['f7'])
                elif prompt_ch in [curses.KEY_F8]:
                    drawChar = chr(self.chMap['f8'])
                elif prompt_ch in [curses.KEY_F9]:
                    drawChar = chr(self.chMap['f9'])
                elif prompt_ch in [curses.KEY_F10]:
                    drawChar = chr(self.chMap['f10'])
                else:
                    drawChar = chr(prompt_ch)
                if canceled:
                    askingAboutRange = False
                    prompting = False
                else:
                    self.clearStatusBar()
                    if self.mov.hasMultipleFrames():
                        self.promptPrint("Fill across all frames in playback range (Y/N)? ")
                        askingAboutRange = True
                    else:   # Just one frame, so don't worry about the range.
                        self.undo.push()
                        self.fillSegment([firstLineNum, firstColNum], height, width, fillChar=drawChar)
                        askingAboutRange = False
                while askingAboutRange:
                    prompt_ch = self.stdscr.getch()
                    if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                        self.undo.push()
                        self.fillSegment([firstLineNum, firstColNum], height, width, frange=self.appState.playbackRange, fillChar=drawChar)
                        askingAboutRange = False
                    if chr(prompt_ch) in ['n', 'N']:    # yes, all range
                        self.undo.push()
                        self.fillSegment([firstLineNum, firstColNum], height, width, fillChar=drawChar)
                        askingAboutRange = False
                    elif prompt_ch == 27:  # esc, cancel
                        askingAboutRange = False
                prompting = False
            elif chr(prompt_ch) in ['a', 'A']:    # copy to all frames
                self.copySegmentToAllFrames([firstLineNum, firstColNum], height, width, frange=self.appState.playbackRange)
                prompting = False
            elif prompt_ch == 27:  # esc, cancel
                self.undo.undo()
                prompting = False
            elif prompt_ch in [13, curses.KEY_ENTER]: # enter
                # Confirm. Don't pop the clipboard like esc does.
                prompting = False

    def pasteFromMenu(self):
        if self.clipBoard:  # If there is something in the clipboard
            self.askHowToPaste()

    def pasteColorsFromMenu(self):
        self.askHowToPasteColors()

    def askHowToPasteColors(self):
        if self.clipBoard and isinstance(self.clipBoard, durmovie.Frame):
            frange=None
            if self.mov.hasMultipleFrames():
                self.promptPrint("Paste across all frames in playback range (Y/N)? ")
                askingAboutRange = True
                self.stdscr.nodelay(0) # wait for input when calling getch
            else:   # only one frame
                askingAboutRange = False
            while askingAboutRange:
                prompt_ch = self.stdscr.getch()
                if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                    frange=self.appState.playbackRange
                    ranged = True
                    askingAboutRange = False
                if chr(prompt_ch) in ['n', 'N']:    # no, single frame only
                    self.undo.push()
                    askingAboutRange = False
                elif prompt_ch == 27:  # esc, cancel
                    askingAboutRange = False
                    return False
            self.undo.push()
            self.pasteFromClipboard(frange=frange, colors_only=True)
        else:
            self.notify("To paste colors, first copy something to the clipboard.")

    def askHowToPaste(self):
        self.clearStatusBar()
        if isinstance(self.clipBoard, durmovie.Movie):
            transparent = False
            self.clearStatusBar()
            self.promptPrint("Transparent background paste (Y/N)? ")
            prompting = True
            transparent = True
            while prompting:
                prompt_ch = self.stdscr.getch()
                try:
                    if chr(prompt_ch) in ['y', 'Y']:
                        prompting = False
                    if chr(prompt_ch) in ['n', 'N']:
                        transparent = False
                        prompting = False
                    elif prompt_ch == 27:  # esc, cancel
                        return False
                except ValueError:
                    pass    # dgaf crash prevention on weird inputs

            self.clearStatusBar()
            self.promptPrint("Stop on last frame, or Loop back around (S/L)? ")
            prompting = True
            is_looping = True
            while prompting:
                prompt_ch = self.stdscr.getch()
                try:
                    if chr(prompt_ch) in ['s', 'S']:
                        is_looping = False
                        prompting = False
                    if chr(prompt_ch) in ['l', 'L']:
                        is_looping = True
                        prompting = False
                    elif prompt_ch == 27:  # esc, cancel
                        return False
                except ValueError:
                    pass    # dgaf crash prevention on weird inputs
            self.clearStatusBar()

            self.pasteMovFromClipboard(transparent=transparent, looping=is_looping)
        elif isinstance(self.clipBoard, durmovie.Frame):
            transparent = False
            frange=None
            if self.mov.hasMultipleFrames():
                self.promptPrint("Paste across all frames in playback range (Y/N)? ")
                askingAboutRange = True
            else:   # only one frame
                askingAboutRange = False
            while askingAboutRange:
                prompt_ch = self.stdscr.getch()
                if chr(prompt_ch) in ['y', 'Y']:    # yes, all range
                    frange=self.appState.playbackRange
                    ranged = True
                    askingAboutRange = False
                if chr(prompt_ch) in ['n', 'N']:    # no, single frame only
                    self.undo.push()
                    askingAboutRange = False
                elif prompt_ch == 27:  # esc, cancel
                    askingAboutRange = False
                    return False

            self.clearStatusBar()
            self.promptPrint("Transparent background paste (Y/N)? ")
            prompting = True
            transparent = True
            while prompting:
                prompt_ch = self.stdscr.getch()
                try:
                    if chr(prompt_ch) in ['y', 'Y']:
                        frange=self.appState.playbackRange
                        prompting = False
                    if chr(prompt_ch) in ['n', 'N']:
                        transparent = False
                        prompting = False
                    elif prompt_ch == 27:  # esc, cancel
                        return False
                except ValueError:
                    pass    # dgaf crash prevention on weird inputs

            self.undo.push()
            self.pasteFromClipboard(frange=frange, transparent=transparent)

    def pasteMovFromClipboard(self, startPoint=None, clipBuffer=None, frange=None, transparent=False, pushUndo=True, looping=False):
        # Reject if clipboard is empty or not a movie
        if not clipBuffer:
            clipBuffer = self.clipBoard
        if not clipBuffer:
            return False
        if not isinstance(self.clipBoard, durmovie.Movie):
            return False

        if pushUndo:
            self.undo.push()

        # For each frame in the clipboard,
        # paste it into the next frame of self.mov
        origFrame = self.mov.currentFrameNumber
        pasting = True
        for frame in clipBuffer.frames:
            if not pasting:
                break
            else:
                self.pasteFromClipboard(clipBuffer=frame, transparent=transparent, pushUndo=False)
            if not looping and self.mov.currentFrameNumber == len(self.mov.frames): # stop pasting on last frame
                pasting = False
            else:
                self.mov.nextFrame()
        #self.mov.gotoFrame(origFrame)   
    
    def pasteFromClipboard(self, startPoint=None, clipBuffer=None, frange=None, transparent=False, pushUndo=True, colors_only=False):
        """ Pastes a frame object into the canvas """
        # Reject if clipboard is empty or not a frame
        if not clipBuffer:
            clipBuffer = self.clipBoard
        if not clipBuffer:
            return False

        if pushUndo:
            self.undo.push()
        if not startPoint:
            startPoint = self.xy
        lineNum = 0
        colNum = 0
        #width = len(clipBuffer.content) - 1
        width = len(clipBuffer.content)
        #height = len(clipBuffer.content[0]) - 1
        height = len(clipBuffer.content[0])
        for lineNum in range(0, height):
            for colNum in range(0, width):
                charColumn = startPoint[1] + colNum
                charLine = startPoint[0] + lineNum
                character = ord(clipBuffer.content[colNum][lineNum])    
                cursesColorPair = clipBuffer.newColorMap[colNum][lineNum]
                charFg = cursesColorPair[0]
                charBg = cursesColorPair[1]
                if charColumn < self.mov.sizeX + 1 and charLine < self.mov.sizeY:
                    if not frange:
                        if transparent:
                            if chr(character) == ' ' and charBg == 0:
                                pass
                            else:
                                self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                        else:
                            if colors_only:
                                self.insertColor(fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                            else:
                                self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                    else:
                        if transparent:
                            if chr(character) == ' ' and charBg == 0:
                                pass
                            else:
                                self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)
                        else:
                            if colors_only:
                                self.insertColor(fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)
                            else:
                                self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)

    def copySegmentToClipboard(self, startPoint, height, width):
        """ startPoint is [line, column] """
        clipBoard = self.copySegmentToBuffer(startPoint, height, width)
        self.clipBoard = clipBoard

    def copySegmentToBrush(self, startPoint, height, width):
        """ startPoint is [line, column] """
        newBrush = self.copySegmentToBuffer(startPoint, height, width)
        self.appState.brush = newBrush

    def copySegmentToAllFrames(self, startPoint, height, width, frange=None):
        self.undo.push()
        tempFrame = self.copySegmentToBuffer(startPoint, height, width)
        # paste into each frame in range, at startPoint
        self.pasteFromClipboard(clipBuffer=tempFrame, startPoint=startPoint, frange=frange)

    def copyAnimToClipboard(self, startPoint, height, width):
        """ startPoint is [line, column] """
        animClipBoard = self.copyAnimToBuffer(startPoint, height, width)
        self.clipBoard = animClipBoard 

    def copyAnimToBrush(self, startPoint, height, width):
        """ startPoint is [line, column] """
        copied_mov = self.copyAnimToBuffer(startPoint, height, width)
        self.appState.animBrush.set_mov(copied_mov)


    def copyAnimToBuffer(self, startPoint, height, width):
        """ Copies the selected area from all frames in the current playback range into a movie object """
        opts = Options(width=width, height=height)
        first = self.appState.playbackRange[0]
        last = self.appState.playbackRange[1]
        # Copy animation into a new Movie object
        clip_mov = Movie(opts)
        currentFrameNumber = self.mov.currentFrameNumber
        for frameNum in range(first, last + 1):
            # For reach frame in the range..
            self.mov.gotoFrame(frameNum)
            frame = self.copySegmentToBuffer(startPoint, height, width)
            # add it to the clipboard movie.
            clip_mov.addFrame(frame)
        self.mov.gotoFrame(currentFrameNumber)
        # Delete initial blank frame from buffer
        clip_mov.gotoFrame(0)
        clip_mov.deleteCurrentFrame()
        return clip_mov

    def copySegmentToBuffer(self, startPoint, height, width):
        # Return a buffer, aka a frame or movie object
        # Buffer can be put into clipboard, or used to move
        # around screen, e, etc.

        firstLineNum = startPoint[0]
        firstColNum = startPoint[1]
        lastLineNum = firstLineNum + height
        lastColNum = firstColNum + width

        # Make a buffer for characters and color pairs big enough to store the
        # copied image segment.
        # This can be done by making a frame.
        bufferFrame = durmovie.Frame(height, width)

        newLineNum = 0
        newColNum = 0
        # For each character in the selection...
        for linenum in range(firstLineNum, lastLineNum):
            for colnum in range(firstColNum - 1, lastColNum - 1):
                # copy color from movie into buffer
                charColor = self.mov.currentFrame.newColorMap[linenum][colnum]
                try:
                    bufferFrame.newColorMap[newColNum][newLineNum] = charColor
                except Exception as E:
                    print(f"Exception: {str(E)}")
                    pdb.set_trace()
                # copy character from movie into buffer
                output_char = self.mov.currentFrame.content[linenum][colnum]
                try:
                    bufferFrame.content[newColNum][newLineNum] = output_char
                except Exception as E:
                    print(f"Exception: {str(E)}")
                    pdb.set_trace()
                newColNum += 1
            newLineNum += 1
            newColNum = 0
        return bufferFrame

    def flipSegmentVertical(self, startPoint, height, width, frange=None):
        """ Flip the contents horizontally in the current frame, or framge range """
        #self.undo.push()
        # make a reverse copy
        segment = self.copySegmentToBuffer(startPoint, height, width)
        segment.flip_vertical()

        # replace with our copy
        self.pasteFromClipboard(clipBuffer = segment, frange=frange, startPoint=startPoint)
        #self.pasteFromClipboard(frange=self.appState.playbackRange)


    def flipSegmentHorizontal(self, startPoint, height, width, frange=None):
        """ Flip the contents horizontally in the current frame, or framge range """
        #self.undo.push()
        # make a reverse copy
        segment = self.copySegmentToBuffer(startPoint, height, width)
        segment.flip_horizontal()

        # replace with our copy
        self.pasteFromClipboard(clipBuffer = segment, frange=frange, startPoint=startPoint)
        #self.pasteFromClipboard(frange=self.appState.playbackRange)

    def deleteSegment(self, startPoint, height, width, frange=None):
        """ Delete everyting in the current frame, or framge range """
        self.undo.push()
        for lineNum in range(0, height):
            for colNum in range(0, width):
                charColumn = startPoint[1] + colNum
                charLine = startPoint[0] + lineNum
                character = ord(" ")
                charFg = self.appState.defaultFgColor
                charBg = self.appState.defaultBgColor
                if charColumn < self.mov.sizeX + 1 and charLine < self.mov.sizeY:
                    if not frange:
                        self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                    else:
                        self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)

    def fillSegment(self, startPoint, height, width, frange=None, fillChar="X"):
        """ Fill everyting in the current frame, or framge range, with selected character+color """
        self.undo.push()
        for lineNum in range(0, height):
            for colNum in range(0, width):
                charColumn = startPoint[1] + colNum
                charLine = startPoint[0] + lineNum
                character = ord(fillChar)
                charFg = self.colorfg
                charBg = self.colorbg
                if charColumn < self.mov.sizeX + 1 and charLine < self.mov.sizeY:
                    if not frange:
                        self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                    else:
                        self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)

    def colorSegment(self, startPoint, height, width, frange=None):
        """ Color everyting in the current frame, or framge range, with selected color """
        self.undo.push()
        for lineNum in range(0, height):
            for colNum in range(0, width):
                charColumn = startPoint[1] + colNum
                charLine = startPoint[0] + lineNum
                if charColumn < self.mov.sizeX + 1 and charLine < self.mov.sizeY:
                    if not frange:
                        #self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False)
                        self.insertColor(fg=self.colorfg, bg=self.colorbg, x=charColumn, y=charLine, pushUndo=False)
                    else:
                        #self.insertChar(character, fg=charFg, bg=charBg, x=charColumn, y=charLine, pushUndo=False, frange=frange)
                        self.insertColor(fg=self.colorfg, bg=self.colorbg, x=charColumn, y=charLine, pushUndo=False, frange=frange)


    def clearStatusBarNoRefresh(self):
        self.addstr(self.statusBarLineNum, 0, " " * self.appState.realmaxX) # clear lower status bar
        self.addstr(self.statusBarLineNum + 1, 0, " " * self.appState.realmaxX) # clear upper status bar

   
    def clearStatusBar(self):
        self.addstr(self.statusBarLineNum, 0, " " * self.appState.realmaxX) # clear lower status bar
        self.addstr(self.statusBarLineNum + 1, 0, " " * self.appState.realmaxX) # clear upper status bar
        self.refresh()
 
    def parseArgs(self):
        """ do argparse stuff, get filename from user """
        pass

    def openEditorFromDurview(self):
        # get ready to open editor
        self.appState.playOnlyMode = False
        #self.appState.topLine = 0
        self.appState.firstCol = 0
        self.xy = [self.appState.topLine, 1]
        self.statusBar.show()
        self.appState.drawBorders = True
        self.cursorOn()
        #self.stdscr.clear()
        self.stopPlaying()
        self.stdscr.nodelay(0) # wait for input when calling getch
        self.statusBar.setCursorModeMove()
        self.hardRefresh()

        # open editor
        self.mainLoop()

        # get back to viewer
        self.statusBar.hide()
        self.appState.drawBorders = True

    def loadPlayQueuePosition(self):
        if self.appState.play_queue_position is None:
            return False
        if self.appState.play_queue_position < 0:
            return False
        if self.appState.play_queue_position >= len(self.appState.play_queue):
            return False
        queue_item = self.appState.play_queue[self.appState.play_queue_position]
        self.appState.remote_url = None
        if self.isSixteenColorsQueueItem(queue_item):
            _, pack, filename = queue_item
            if getattr(self, "sixteenc_api", None) is None:
                self.sixteenc_api = SixteenColorsAPI()
            self.appState.sixteenc_pack = pack
            url = self.sixteenc_api.get_url_for_file(pack, filename)
            return self.loadRemoteFile(url)
        self.clearCanvas(prompting=False)
        self.loadFromFile(queue_item, 'dur')
        self.move_cursor_topleft()
        self.stdscr.clear()
        self.hardRefresh()
        return True

    def runPlayQueue(self, load_current=True):
        if not self.appState.play_queue:
            return
        if self.appState.play_queue_position is None:
            self.appState.play_queue_position = 0
        while self.appState.durview_running:
            if load_current:
                if not self.loadPlayQueuePosition():
                    return
            self.enterViewMode()
            direction = self.appState.play_queue_direction
            self.appState.play_queue_direction = 0
            load_current = True
            if direction == 0:
                if not self.appState.play_queue_auto_advance:
                    return
                direction = 1
            next_position = self.appState.play_queue_position + direction
            if next_position < 0 or next_position >= len(self.appState.play_queue):
                return
            self.appState.play_queue_position = next_position

    def runDurView(self):
        """ Launch the UI for the DurView app """
        self.runPlayQueue()
        while self.appState.durview_running:
            #file = self.openFilePicker()
            opened = self.openFromMenu()
            if opened == False:
                # User exited file picker with esc, so exit DurView
                self.appState.durview_running = False
            elif self.appState.play_queue and self.appState.play_queue_position is not None:
                self.runPlayQueue(load_current=False)
            else:
                self.enterViewMode()
