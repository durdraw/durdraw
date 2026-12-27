# Manage tabs

import pdb
import textwrap

from durdraw.durdraw_ui_widgets import Menu

class TabsUI:
    def __init__(self, appState, tabs_manager):
        self.appState = appState
        self.tabs_manager = tabs_manager
        self.menu = None
        self.menu = Menu(self.appState.ui.stdscr, x=0, y=0, caller=self.appState.ui, appState=self.appState, name="TabSwitcher", narrow=True)
        self.refresh()

        if not self.appState.durview_running \
                and not self.appState.fetchMode \
                and not self.appState.playOnlyMode \
                and self.appState.editorRunning:
            self.menu.show_not_selected()

    def refresh(self):
        """ Update based on the open tabs. """
        #self.menu = None
        self.menu.items = {}
        self.menu.pinned_to_statusbar = False
        self.menu.set_title("Open Files")
        #self.mouseBar.set_highlighted_item('⬚')
        if len(self.tabs_manager.tabs) == 0:
            long_filename = self.appState.fileShortPath
            if not long_filename:
                long_filename = "Untitled"
            short_filename = textwrap.shorten(long_filename, width=10, placeholder="...")
        for tab in self.tabs_manager.tabs:
            long_filename = tab.fileName
            if not long_filename:
                long_filename = "Untitled"
            short_filename = textwrap.shorten(long_filename, width=10, placeholder="...")
        if long_filename == self.appState.fileShortPath:
            self.menu.add_item(short_filename, self.test, "")
            self.menu.set_highlighted_item(short_filename)
        else:
            self.menu.add_item(short_filename, self.test, "")
        

    def test(self):
        self.appState.ui.notify("Fnord!")
        pass


class TabsManager:
    def __init__(self, appState):
        self.tabs = []
        self.appState = appState
        #self.current_tab_index = None   # int of currently selected tab
        self.current_tab = None
        #self.tabs_ui = TabsUI(appState, self)

    #@property
    #def current_tab(self):
    #    return self.tabs[self.current_tab_index]

    def add_tab_to_list(self, tab):
        self.tabs.append(tab)

    def delete_tab_from_list(self, tab):
        if tab in self.tabs:
            self.tabs.remove(tab)

    def make_new_tab(self): 
        # If no tabs are open, make a new tab 
        # and save current state to it.
        if not self.tabs:
            first_tab = Tab(self.appState)
            first_tab.save_ui_state_to_tab()
            self.add_tab_to_list(first_tab)
        # Then make a new empty tab, 
        new_tab = Tab(self.appState)
        # make a new blank canvas, add it to the tab,
        self.appState.ui.clearCanvas(prompting=False)
        new_tab.save_ui_state_to_tab()
        self.add_tab_to_list(new_tab)
        # and switch to it.
        #self.tabs.append(tab)
        #self.current_tab_index = len(self.tabs) - 1
        self.current_tab = new_tab

    def current_tab_number(self):
        try:
            num = self.tabs.index(self.current_tab)
        except ValueError:
            num = None
        return num



    def close_current_tab(self):
        if not self.tabs or len(self.tabs) == 1:
            # no tabs are open, so do nothing
            self.appState.ui.notify("No other tabs open! Exit or clear the canvas to close.")
            return
        closing = self.appState.ui.close_tab_modified_check()
        if not closing:
            return
        tab_index = self.tabs.index(self.current_tab)
        self.tabs.remove(self.current_tab)
        #self.current_tab.clear()
        #self.appState.ui.mov = None
        tab_index -= 1
        if tab_index < 0:
            tab_index = 0
        self.current_tab = self.tabs[tab_index]
        self.current_tab.load_tab_state_to_ui()
        self.appState.ui.stdscr.clear()
        self.appState.ui.hardRefresh()

    def next_tab(self):
        if not self.tabs:
            return
        # save state
        self.current_tab.save_ui_state_to_tab()
        # next tab
        current_tab_index = self.tabs.index(self.current_tab)
        current_tab_index += 1
        if current_tab_index >= len(self.tabs):
            current_tab_index = 0
        #pdb.set_trace()
        self.current_tab = self.tabs[current_tab_index]
        self.current_tab.load_tab_state_to_ui()
        self.appState.ui.stdscr.clear()
        self.appState.ui.hardRefresh()

class Tab:
    def __init__(self, appState):
        # These are things that should be saved when switching from the tab,
        # and loaded when switching to the tab.
        self.mov = None
        self.opts = None
        self.playbackRange = None
        self.modified = None
        self.fileName = None
        self.undoState = None
        self.sauce = None
        self.colorMode = None
        self.xy = [0, 0] # cursor position
        self.topLine = None
        self.firstCol = None

        # Run-time tab stuff
        self.name = None
        self.appState = appState    # Contains the UI object which we'll be interacting with

    def clear(self):
        self.mov = None
        self.opts = None
        self.playbackRange = None
        self.modified = None
        self.fileName = None
        self.undoState = None
        self.sauce = None
        self.colorMode = None
        self.xy = [0, 0] # cursor position
        self.topLine = None
        self.firstCol = None

    def save_ui_state_to_tab(self):
        # Takes state from UI/appstate, saves it into tab object
        self.mov = self.appState.ui.mov
        self.opts = self.appState.ui.opts
        self.playbackRange = self.appState.playbackRange
        self.modified = self.appState.modified
        self.fileName = self.appState.curOpenFileName
        self.undoState = self.appState.ui.undo
        self.sauce = self.appState.sauce
        self.colorMode = self.appState.colorMode
        self.xy[0] = self.appState.ui.xy[0]
        self.xy[1] = self.appState.ui.xy[1]
        self.topLine = self.appState.topLine
        self.firstCol = self.appState.firstCol

    def load_tab_state_to_ui(self):
        # takes state from tab object, loads it into UI/appstate
        self.appState.ui.mov = self.mov
        self.appState.ui.opts = self.opts
        self.appState.playbackRange = self.playbackRange
        self.appState.modified = self.modified
        self.appState.curOpenFileName = self.fileName
        self.appState.ui.undo = self.undoState
        self.appState.sauce = self.sauce
        self.appState.topLine = self.topLine
        self.appState.firstCol = self.firstCol
        if self.appState.colorMode != self.colorMode:
            self.appState.ui.switchToColorMode(self.colorMode, tab_switching = True)
        self.appState.ui.xy[0] = self.xy[0]
        self.appState.ui.xy[1] = self.xy[1]


