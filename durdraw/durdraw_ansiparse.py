#!/usr/bin/env python3 

# Theory of operation notes:
# A code starts with '\x1B[' or ^[ and ends with a LETTER.
# The ltter is usually 'm' (for Select Graphic Rendition).
# Note that it may end with a letter other than 'm' for some features,
# like cursor movements. For example:
# ^[3A means "move cursor up 3 lines"
# A code looks like this: ^[1;32m for bold color 32. ^[0m for reset.
# ^[0;4;3;42m for reset (0), underline (4), italic (3), background color (42).
# We have a state machine that has attributes. Color, bold, underline, italic, etc.
#
# References:
# Escape code bible: https://en.wikipedia.org/wiki/ANSI_escape_code
# ANSI Sauce (metadata) spec: https://www.acid.org/info/sauce/sauce.htm


import sys
import struct
import pdb
import durdraw.durdraw_movie as durmovie
import durdraw.durdraw_color_curses as dur_ansilib
import durdraw.durdraw_sauce as dursauce
import durdraw.convert_charset as durchar
import durdraw.log as log

LOGGER = log.getLogger('ansiparse', level='ERROR', override=True)

def ansi_color_to_durcolor(ansiColor):
    colorName = ansi_color_to_durcolor_table[ansiColor]
    durColor = color_name_to_durcolor_table[colorName]
    return durColor

ansi_color_to_durcolor_table = {
    # foreground
    '30': 'Black',
    '31': 'Red',
    '32': 'Green',
    '33': 'Yellow',
    '34': 'Blue',
    '35': 'Magenta',
    '36': 'Cyan',
    '37': 'White',
    # background
    '40': 'Black',
    '41': 'Red',
    '42': 'Green',
    '43': 'Yellow',
    '44': 'Blue',
    '45': 'Magenta',
    '46': 'Cyan',
    '47': 'White'
}

color_name_to_durcolor_table = {
    'Black': 0,
    'Red': 5,
    'Green': 3,
    'Yellow': 7,
    'Blue': 2,
    'Magenta': 6,
    'Cyan': 4,
    'White': 8,
    
    'Black': 00,
    'Red': 00,
    'Green': 00,
    'Yellow': 00,
    'Blue': 00,
    'Magenta': 00,
    'Cyan': 00,
    'White': 00
}

def find_next_csi_final(text, i):
    for j in range(i, len(text)):
        if 0x40 <= ord(text[j]) <= 0x7e:
            return j
    return None


def csi_count(escape_sequence):
    if not escape_sequence:
        return 1
    try:
        return max(1, int(escape_sequence))
    except ValueError:
        return 1


def csi_cursor_position(escape_sequence):
    escape_codes = escape_sequence.split(';')
    row = 1
    col = 1
    if len(escape_codes) > 0 and escape_codes[0].isnumeric():
        row = int(escape_codes[0])
    if len(escape_codes) > 1 and escape_codes[1].isnumeric():
        col = int(escape_codes[1])
    return max(0, row - 1), max(0, col - 1)


def get_width_and_height_of_ansi_blob(text, width=80):
    i = 0   # index into the file blob
    col_num = 0
    line_num = 0
    saved_col_num = 0
    saved_line_num = 0
    max_col = 0
    max_line = 0    # lowest line with something on it
    while i < len(text):
        if i % 10_000 == 0 or i+1 == len(text):
            LOGGER.debug('scanning', {'i': i+1, 'total': len(text), 'pct': round((i+1)/len(text)*100, 2)})
        # If there's an escape code, extract data from it
        if text[i:i + 2] == '\x1B[':    # Match ^[
            match = find_next_csi_final(text, i+2)
            if match is None:
                i += 1 # move on to next byte
                continue
            end_index = match   # where the code ends
            if text[end_index] == 'A':      # Move the cursor up X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                line_num = max(0, line_num - move_by_amount)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'B':      # Move the cursor down X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                line_num += move_by_amount
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'C':      # Move the cursor forward X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                if col_num >= width:    # wrap like _parse_ansi_frame() does
                    col_num = 0
                    line_num += 1
                col_num += move_by_amount
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'D':      # Move the cursor back X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                col_num = max(0, col_num - move_by_amount)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] in ['H', 'f']:      # Move the cursor to row/column
                escape_sequence = text[i + 2:end_index]
                line_num, col_num = csi_cursor_position(escape_sequence)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'J':      # Clear screen
                # 0 or none = clear from cursor to end of screen
                # 1 = from cursor to top of screen
                # 2 = clear screen and move cursor to top left
                # 3 = clear entire screen and delete all lines saved in the scrollback buffer
                escape_sequence = text[i + 2:end_index]
                if len(escape_sequence) == 0:
                    escape_sequence = '0'   # default - clear from cursor to end
                if escape_sequence == '2':  # cls, move to top left
                    # using a sledgehammer to claer the screen
                    #new_frame = durmovie.Frame(width, height + 1)
                    col_num, line_num = 0, 0
                    max_line = 0
                i = end_index + 1   # move on to next byte
                continue
            elif text[end_index] == 's':    # save current position/state
                saved_col_num = col_num
                saved_line_num = line_num
            elif text[end_index] == 'u':    # restore saved position/state
                col_num = saved_col_num
                line_num = saved_line_num
            i = end_index + 1
            continue    # jump the while
        # Or, not an escape character
        elif text[i] == '\n':   # new line (LF)
            line_num += 1
            if col_num > max_col:
                max_col = col_num
            col_num = 0
        elif text[i] == '\r':  # windows style newline (CR)
            pass    # pfft
        elif text[i:i + 6] == '\x1aCOMNT':  # Sauce comments, not part of the art
            break
        elif text[i] in '\x00\x1a': # the parser skips these, too
            pass
        elif text[i:i + 5] == 'SAUCE' and len(text) - i == 128:   # SAUCE record found
            i += 128
            # Wee, I'm flying
        else:   # printable character (hopefully)
            if col_num >= width:
                col_num = 0
                line_num += 1
            max_line = max(max_line, line_num)
            col_num += 1
        i += 1
    width = max_col
    height = max(max_line, line_num)
    return width, height

def parse_ansi_escape_codes(text, filename = None, appState=None, caller=None, console=False, debug=False, convert_control_codes=True, maxWidth=80):
    """ Take an ANSI file blob, load it into a DUR frame object, return 
        frame """
    sauce = None

    if type(text) is bytes:
        text = text.decode('cp437')
    if filename:
        # If we can just pull it from the Sauce, cool
        sauce = dursauce.SauceParser()
        sauce.parse_file(filename)
        if sauce.sauce_found:
            appState.sauce = sauce
            if sauce.width == None:
                sauce.width = maxWidth
            maxWidth = sauce.width
            #caller.notify(f"Sauce pulled: author: {sauce.author}, title: {sauce.title}, width {width}, height {height}")
    width, height = get_width_and_height_of_ansi_blob(text, maxWidth)
    if sauce != None and sauce.sauce_found:
        width = sauce.width
        # The height in the Sauce is often missing, or only the 25 lines of a
        # screen. Never use less than the art needs, or the rest gets lost.
        if sauce.height <= 1200:    # more than that is probably wrong
            height = max(height, sauce.height)

    width = max(width, maxWidth)
    height += 1
    height = max(height, 25)

    if appState.wrapWidth == 80 and width > 750:
        # I think something is probably wrong. Bad width and/or height.
        # But, allow --wrap to override this check.
        width = 80
    if height > 8500:
        height = 1000

    defaults = (appState.defaultFgColor, appState.defaultBgColor)
    new_frame, has_indexed_colors = _parse_ansi_frame(
        text, appState, maxWidth, width, height,
        caller=caller, console=console, debug=debug,
    )
    if has_indexed_colors and appState.colorMode == "16":
        appState.ui.switchTo256ColorMode()
    elif not has_indexed_colors and appState.colorMode == "256":
        appState.ui.switchTo16ColorMode()
        if defaults != (appState.defaultFgColor, appState.defaultBgColor):
            # Implicit, bold and reset colors depend on the palette defaults.
            # Replay the same input after the mode switch has set those defaults.
            del new_frame
            new_frame, _ = _parse_ansi_frame(text, appState, maxWidth, width, height)
    return new_frame


def _parse_ansi_frame(
    text, appState, maxWidth, width, height, *, caller=None, console=False, debug=False
):
    new_frame = durmovie.Frame(width, height + 1)
    i = 0   # index into the file blob
    col_num = 0
    line_num = 0
    max_col = 0
    default_fg_color = appState.defaultFgColor
    default_bg_color = appState.defaultBgColor
    fg_color = default_fg_color
    bg_color = default_bg_color
    bold = False
    hi_color_codes_found = False # 256 color codes found
    current_code_high_color = False
    saved_col_num = 0
    saved_line_num = 0
    saved_byte_location = 0
    parse_error = False
    while i < len(text):
        if i % 10_000 == 0 or i+1 == len(text):
            LOGGER.debug('parsing', {'i': i+1, 'total': len(text), 'pct': round((i+1)/len(text)*100, 2)})
        # If there's an escape code, extract data from it
        if text[i:i + 2] == '\x1B[':    # Match ^[[
            match = find_next_csi_final(text, i+2)
            if match is None:
                i += 1 # move on to next byte
                continue
            end_index = match   # where the code ends
            current_code_high_color = False
            if text[end_index] == 'm':      # Color/SGR control code
                escape_sequence = text[i + 2:end_index]
                escape_codes = escape_sequence.split(';')
                codeList = []
                for code in escape_codes:
                    try:
                        codeList.append(int(code))
                    except:
                        if caller:
                            pass
                if len(codeList) > 2:
                    codeList_iter = iter(range(len(codeList)))
                    new_codes = []
                    for idx in codeList_iter:
                        code = codeList[idx]
                        if code in (38, 48) and idx + 2 < len(codeList) and codeList[idx+1] == 5:
                            hi_color_codes_found = True
                            current_code_high_color = True
                            color_256 = codeList[idx+2]
                            if code == 38:
                                fg_color = color_256
                            else:
                                bg_color = color_256
                            next(codeList_iter, None)  # skip the 5
                            next(codeList_iter, None)  # skip the color value
                        else:
                            new_codes.append(code)

                # Not a 256 color code - treat as 16 color  
                if not current_code_high_color:
                    for code in codeList:
                        if code == 0:   # reset
                            fg_color = default_fg_color
                            bg_color = default_bg_color
                            bold = False
                        if code == 1:   # bold
                            bold = True
                        # In case we're still using a previous color with new attributes
                        if fg_color < 9:  # sledgehammer
                            if bold:
                                fg_color += 8
                        # 16 Colors
                        if code > 29 and code < 38: # FG colors 0-8, or 30-37
                            if bold:
                                code += 60  # 30 -> 90, etc, for DOS-style bright colors that use bold
                                #bold = False
                            if appState.colorMode == "256":
                                fg_color = dur_ansilib.ansi_code_to_dur_16_color[str(code)] 
                            else:
                                fg_color = dur_ansilib.ansi_code_to_dur_16_color[str(code)] 
                            # fix for durdraw color pair stupidity
                            if fg_color == -1 or fg_color == 0: # black fg and bright black fg fix
                                if bold:
                                    fg_color = 9
                                else:
                                    fg_color = 1
                            if fg_color < 9:  # sledgehammer
                                if bold:
                                    fg_color += 8
                        elif code > 39 and code < 48: # BG colors 0-8, or 40-47
                            bg_color = dur_ansilib.ansi_code_to_dur_16_color[str(code)] - 1
                            if bg_color == -1:
                                bg_color = 0
                        if fg_color == -1 or fg_color == 0: # black fg and bright black fg fix
                            if bold:
                                fg_color = 9
                            else:
                                fg_color = 1
                try:
                    new_frame.newColorMap[line_num][col_num] = [fg_color, bg_color]
                except Exception as E:
                    if console:    
                        print(str(E))
                        print(f"line num: {line_num}")
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'A':      # Move the cursor up X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                line_num = max(0, line_num - move_by_amount)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'B':      # Move the cursor down X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                line_num += move_by_amount
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'C':      # Move the cursor forward X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                if col_num >= maxWidth:
                    col_num = 0
                    line_num += 1
                col_num += move_by_amount
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'D':      # Move the cursor back X spaces
                escape_sequence = text[i + 2:end_index]
                move_by_amount = csi_count(escape_sequence)
                col_num = max(0, col_num - move_by_amount)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] in ['H', 'f']:      # Move the cursor to row/column
                escape_sequence = text[i + 2:end_index]
                line_num, col_num = csi_cursor_position(escape_sequence)
                i = end_index + 1
                continue    # jump the while
            elif text[end_index] == 'J':      # Clear screen
                # 0 or none = clear from cursor to end of screen
                # 1 = from cursor to top of screen
                # 2 = clear screen and move cursor to top left
                # 3 = clear entire screen and delete all lines saved in the scrollback buffer
                escape_sequence = text[i + 2:end_index]
                if len(escape_sequence) == 0:
                    escape_sequence = '0'   # default - clear from cursor to end
                if escape_sequence == '2':  # cls, move to top left
                    # using a sledgehammer to claer the screen
                    new_frame = durmovie.Frame(width, height + 1)
                    col_num, line_num = 0, 0
                i = end_index + 1   # move on to next byte
                continue
            elif text[end_index] == 's':    # save current position/state
                saved_col_num = col_num
                saved_line_num = line_num
                i = end_index + 1   # move on to next byte
                continue
            elif text[end_index] == 'u':    # restore saved position/state
                col_num = saved_col_num
                line_num = saved_line_num
                #i = saved_byte_location
                i = end_index + 1   # move on to next byte
                continue
            else:   # Some other escape code, who cares for now
                if appState.debug and caller is not None:
                    caller.notify(f"Unknown escape character type encountered: {text[end_index]}")
                i = end_index + 1   # move on to next byte
                continue
        # Or, not an escape character
        elif text[i] == '\n':   # new line (LF)
            line_num += 1
            if col_num > max_col:
                max_col = col_num
            col_num = 0
        elif text[i] == '\r':  # windows style newline (CR)
            pass    # pfft
        elif text[i] == '\x00': # Null byte
            pass
        elif text[i:i + 6] == '\x1aCOMNT':  # Sauce comments, not part of the art
            break
        elif text[i] == '\x1a': # ctl-z code, EOF, just before the SAUCE
            pass
        elif text[i:i + 5] == 'SAUCE' and len(text) - i == 128:   # SAUCE record found
            i += 128
        else:   # printable character (hopefully)
            if col_num >= maxWidth:
                col_num = 0
                line_num += 1
            character = text[i]
            try:
                # Convert CP437 control codes
                if ord(character) < 0x19:
                    character = chr(durchar.cp437_control_codes_to_utf8[ord(character)])
                new_frame.content[line_num][col_num] = character
            except TypeError as E:
                print(f"Type error, likely on text: {E}")
                pdb.set_trace()
            except IndexError:
                parse_error = True
                if debug and caller is not None:
                    caller.notify(f"Error writing content. Width: {width}, Height: {height}, line: {line_num}, col: {col_num}, char: {character}, pos: {i}")
            try:
                new_frame.newColorMap[line_num][col_num] = [fg_color, bg_color]
            except IndexError:
                parse_error = True
                if debug and caller is not None:
                    caller.notify(f"Error writing color. Width: {width}, Height: {height}, line: {line_num}, col: {col_num}, pos: {i}")
            col_num += 1
        i += 1
    if console:    
        print("")
        print(f"Lines: {line_num}, Columns: {max_col}")
    if parse_error and appState.debug and caller is not None:
        caller.notify(f"Possible errors detected while loading this file. It may not display correctly.")
    return new_frame, hi_color_codes_found


if __name__ == "__main__":
    file_path = '../rainbow.ans'
    if len(sys.argv) > 1:
        file_path = sys.argv[1]

    with open(file_path, 'r') as file:
        try:
            text_with_escape_codes = file.read()
        except UnicodeDecodeError:
            file.close()
            file = open(file_path, "r", encoding="cp437")
            #file = open(file_path, "r", encoding="big5")
            text_with_escape_codes = file.read()
        newFrame = parse_ansi_escape_codes(text_with_escape_codes,  console=True)
        print(str(newFrame.newColorMap))
        print(str(newFrame.content))
        print(str(newFrame))
