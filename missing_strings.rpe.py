#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Находит в игре на Ren'Py текст, который не попал в game/tl/<язык>/, и
дописывает его в файлы перевода.

Ren'Py SDK при Generate Translations берёт только реплики (say), пункты
меню и строки в _("..."). Всё остальное он не видит: text "..." в экранах
без _(), имена Character("..."), подсказки и названия предметов в списках и
переменных, renpy.notify("...") и т. п. При этом во время игры Ren'Py такие
строки перевести МОЖЕТ: любой текст перед показом ищется в блоках
`translate <язык> strings:`. Нужно только, чтобы строка там была.

Что делает скрипт:
  1. Читает game/tl/<язык>/ — что уже есть.
  2. Разбирает .rpy игры: не «всё, что в кавычках», а по месту в коде —
     `text "..."` это текст, `idle "..."` картинка, `Jump("...")` метка.
  3. Дописывает найденное в файлы перевода — в тот же файл, куда его положил
     бы сам SDK (game/tl/<язык>/<как у исходника>.rpy), новым блоком в конце.
     Готовые переводы не трогает; повторный запуск добавляет только новое.
  4. Кладёт рядом перехватчик (HOOK_FILE): с ним переводятся и те строки,
     что попадают на экран через переменную — text "[desc]",
     "Статус: [status]". Без него такие строки останутся как в оригинале.
     Он же переводит текст, который игра склеивает на ходу:
     "Required desire " + str(n) — кусок "Required desire" идёт в tl обычной
     строкой, а перехватчик подставляет его перевод внутри склеенного.
  5. Пишет отчёт: что взято, что отброшено как сомнительное и почему.

ДВА СПОСОБА ЗАПУСКА

1. Встроенным в Ren'Py SDK (удобнее). Положите этот файл в корень SDK —
   туда, где лежат renpy.exe и папка launcher. Ren'Py сам загружает файлы
   *.rpe.py оттуда при каждом запуске. После этого кнопка лаунчера
   «Generate Translations» делает всё сама: сначала обычная генерация,
   затем этот скрипт дописывает пропущенное, кладёт перехватчик и пишет
   отчёт в папку проекта, рядом с game. Язык и «Generate empty strings»
   берутся из лаунчера. Удалите файл — и SDK снова работает как раньше.

2. Отдельно, как обычный скрипт Python (если игра запускается не из SDK):
       py missing_strings.rpe.py --game "D:/Games/MyGame" --lang russian
       py missing_strings.rpe.py --dry-run     только отчёт, без изменений
   Без --game игрой считается папка, в которой лежит скрипт.

НАСТРОЙКИ ДЛЯ ОДНОЙ ИГРЫ

Строки, которые нужно взять или пропустить вопреки фильтрам, и файлы,
которые не нужно просматривать, записываются в файл missing_strings.txt
рядом с папкой game этой игры (по строке на запись):
    + Hand            взять эту строку, даже если она показалась сомнительной
    - bg_room         никогда не брать
    ! gui/extra.rpy   не просматривать этот файл игры
Текст пишется как в коде, без кавычек; \\n означает перенос строки.
Строки, начинающиеся с #, — комментарии.
"""

import argparse
import datetime
import json
import os
import re
import sys
from collections import Counter, OrderedDict

# ================= НАСТРОЙКИ =================
LANG = "russian"                      # язык при запуске отдельно (в SDK его даёт лаунчер)
SINGLE_FILE = ""                      # "" — дописывать в файлы tl по исходникам, как SDK;
                                      # "missing_strings.rpy" — всё в один файл
WRITE_HOOK = True                     # класть перехватчик для текста из переменных
HOOK_FILE = "zz_translate_values.rpy"
REPORT_FILE = "missing_strings_report.txt"  # в папке игры, рядом с game
RULES_FILE = "missing_strings.txt"    # настройки для одной игры, рядом с game (см. выше)
INCLUDE_DOUBTFUL = False              # брать и сомнительные строки (см. отчёт)
EMPTY_NEW = False                     # при запуске отдельно. False: в new пишется оригинал (игра
                                      # покажет его, пока нет перевода); True: new "" — тогда до
                                      # перевода в игре на этом месте будет пусто. В SDK это
                                      # галочка лаунчера «Generate empty strings for translations»

# Файлы игры, которые не нужно просматривать ни в одной игре
IGNORE_FILES = {"gui.rpy"}
# =============================================


# ---------------------------------------------------------------- разбор файла

STRING = (r'(?:"""(?:\\.|[^\\])*?"""|\'\'\'(?:\\.|[^\\])*?\'\'\''
          r'|"(?:\\.|[^\\"])*"|\'(?:\\.|[^\\\'])*\'|`(?:\\.|[^\\`])*`)')
STRING_AT = re.compile(STRING, re.S)

TOKEN = re.compile(r'''
    (?P<str>(?:(?<![\w.])[rRuUbBfF]{1,2})?''' + STRING + r''')
  | (?P<name>[^\W\d]\w*(?:\s*\.\s*[^\W\d]\w*)*)
  | (?P<num>\d[\w.]*)
  | (?P<op>==|!=|<=|>=|\+=|-=|\*=|/=|->|[-+*/%=<>()\[\]{},:.@!|&^~;$])
  | (?P<ws>\s+)
  | (?P<other>.)
''', re.X | re.S)


def logical_lines(source):
    """Режет текст скрипта на логические строки, как это делает Ren'Py:
    строка продолжается, пока не закрыты скобки и кавычки, комментарии
    выбрасываются. Возвращает пары (номер первой строки, текст)."""
    source = source.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    pos, n, line = 0, len(source), 1
    while pos < n:
        start, buf, depth = line, [], 0
        while pos < n:
            c = source[pos]
            if c == "\n":
                pos += 1
                line += 1
                if depth > 0:
                    buf.append("\n")
                    continue
                break
            if c == "\\" and source[pos + 1:pos + 2] == "\n":
                pos += 2
                line += 1
                continue
            if c == "#":
                while pos < n and source[pos] != "\n":
                    pos += 1
                continue
            if c in "\"'`":
                m = STRING_AT.match(source, pos)
                if m:
                    buf.append(m.group())
                    line += m.group().count("\n")
                    pos = m.end()
                    continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth = max(0, depth - 1)
            buf.append(c)
            pos += 1
        text = "".join(buf)
        if text.strip():
            yield start, text


def split_token(tok):
    """Строковый токен -> (префикс, кавычки, содержимое)."""
    m = re.match(r'([rRuUbBfF]{0,2})("""|\'\'\'|"|\'|`)', tok)
    prefix, quote = m.group(1).lower(), m.group(2)
    return prefix, quote, tok[m.end():len(tok) - len(quote)]


def renpy_value(tok):
    """Значение строки по правилам сценария Ren'Py (реплики, пункты меню):
    пробелы и переводы строк схлопываются в один пробел, \\n — перенос,
    \\" — кавычка."""
    prefix, _, s = split_token(tok)
    if "r" in prefix:
        return s

    def dequote(m):
        c = m.group(1)
        if c == "{":
            return "{{"
        if c == "[":
            return "[["
        if c == "%":
            return "%%"
        if c == "n":
            return "\n"
        if c[0] == "u" and m.group(2):
            return chr(int(m.group(2), 16))
        return c

    s = re.sub(r"[ \n]+", " ", s)
    return re.sub(r"\\(u([0-9a-fA-F]{1,4})|.)", dequote, s, flags=re.S)


def python_value(tok):
    """Значение строки по правилам Python: всё, что вычисляется как выражение,
    — присваивания, аргументы, text "..." в экранах — и сами old/new в файлах
    перевода (Ren'Py читает их через literal_eval)."""
    import ast
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # "\ " и подобное: не ошибка, а обычный текст
            value = ast.literal_eval(tok)
        if isinstance(value, str):
            return value
    except Exception:
        pass
    return split_token(tok)[2]


def renpy_quote(s):
    """Записывает значение так, чтобы Ren'Py прочёл из old "..." ровно его
    (как renpy.translation.quote_unicode)."""
    for raw, escaped in (("\\", "\\\\"), ('"', '\\"'), ("\a", "\\a"), ("\b", "\\b"), ("\f", "\\f"),
                         ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t"), ("\v", "\\v")):
        s = s.replace(raw, escaped)
    return s


# ------------------------------------------------------- что считать текстом

# Строки в этих вызовах SDK находит сам
SDK_CALLS = {"_", "__", "___", "_p"}

# Вызовы, у которых строка — заведомо текст для игрока: номера аргументов
# (None — любые) и именованные аргументы.
TEXT_CALLS = {
    "Character": ((0,), ("name", "who_prefix", "who_suffix", "what_prefix", "what_suffix")),
    "ADVCharacter": ((0,), ("name", "who_prefix", "who_suffix", "what_prefix", "what_suffix")),
    "NVLCharacter": ((0,), ("name", "who_prefix", "who_suffix", "what_prefix", "what_suffix")),
    "renpy.notify": ((0,), ("message",)),
    "Notify": ((0,), ("message",)),
    "renpy.say": ((1,), ("what",)),
    "renpy.input": ((0,), ("prompt",)),
    "renpy.confirm": ((0,), ("message",)),
    "Confirm": ((0,), ("prompt",)),
    "Text": ((0,), ("text",)),
    "Tooltip": ((0,), ("default",)),
    "narrator": ((0,), ()),
    "centered": ((0,), ()),
    "extend": ((0,), ()),
}

# Вызовы, у которых строки — имена картинок, меток, экранов, файлов, каналов,
# переменных. Значение — номера аргументов, которые всё же могут быть текстом.
NON_TEXT_CALLS = {
    "renpy.show": (), "renpy.scene": (), "renpy.hide": (), "renpy.showing": (),
    "renpy.jump": (), "renpy.call": (), "renpy.call_in_new_context": (), "renpy.invoke_in_new_context": (),
    "renpy.has_label": (), "renpy.seen_label": (), "renpy.seen_image": (), "renpy.has_image": (),
    "renpy.image": (), "renpy.loadable": (), "renpy.file": (), "renpy.open_file": (), "renpy.exists": (),
    "renpy.play": (), "renpy.pause": (), "renpy.transition": (), "renpy.with_statement": (),
    "renpy.movie_cutscene": (), "renpy.get_screen": (), "renpy.hide_screen": (), "renpy.variant": (),
    "renpy.show_screen": "rest", "renpy.call_screen": "rest", "renpy.use_screen": "rest",
    "renpy.register_statement": (), "renpy.register_shader": (), "renpy.save": (), "renpy.load": (),
    "renpy.can_load": (), "renpy.rename_save": (), "renpy.unlink_save": (), "renpy.list_saved_games": (),
    "renpy.get_attributes": (), "renpy.set_tag_attributes": (), "renpy.layer_at_list": (),
    "renpy.start_predict": (), "renpy.stop_predict": (), "renpy.start_predict_screen": (),
    "renpy.mark_image_seen": (), "renpy.mark_label_seen": (), "renpy.get_widget": (),
    "renpy.set_style_preference": (), "renpy.change_language": (), "renpy.known_languages": (),
    "Jump": (), "Call": (), "Return": (), "Start": (), "ShowMenu": (), "Preference": (),
    "Show": "rest", "ShowTransient": "rest", "Hide": (), "ToggleScreen": (), "Screenshot": (),
    "Play": (), "Queue": (), "Stop": (), "PlayCharacterVoice": (), "SetMixer": (), "SetMute": (), "ToggleMute": (),
    "SetVariable": (1,), "ToggleVariable": (), "SetField": (2,), "ToggleField": (), "SetScreenVariable": (1,),
    "ToggleScreenVariable": (), "SetLocalVariable": (1,), "ToggleLocalVariable": (), "SetDict": (2,), "ToggleDict": (),
    "AddToSet": (), "RemoveFromSet": (), "ToggleSetMembership": (), "SetVoiceMute": (), "Language": (),
    "FileAction": (), "FileSave": (), "FileLoad": (), "FileDelete": (), "FilePage": (), "FileScreenshot": (),
    "FileSlotName": (), "FileTime": (0,), "FileSaveName": (), "FileLoadable": (), "FileTakeScreenshot": (),
    "Image": (), "Movie": (), "Solid": (), "Frame": (), "Transform": (), "At": (), "Animation": (),
    "Composite": (), "LiveComposite": (), "Crop": (), "LiveCrop": (), "Tile": (), "LiveTile": (), "Flatten": (),
    "AlphaMask": (), "Fixed": (), "ConditionSwitch": (), "ShowingSwitch": (), "DynamicImage": (),
    "DynamicDisplayable": (), "DynamicCharacter": (), "Borders": (), "Color": (), "Font": (), "FontGroup": (),
    "Dissolve": (), "ImageDissolve": (), "AlphaDissolve": (), "Fade": (), "MoveTransition": (), "Pixellate": (),
    "CropMove": (), "PushMove": (), "MultipleTransition": (), "ComposeTransition": (), "Swing": (),
    "Function": (), "Curried": (), "Gallery": (), "MusicRoom": (), "MouseDisplayable": (),
    "getattr": (), "setattr": (), "hasattr": (), "delattr": (), "isinstance": (), "open": (), "print": (),
    "globals": (), "locals": (), "eval": (), "exec": (), "compile": (), "__import__": (), "type": (),
    "Exception": (), "ValueError": (), "KeyError": (), "TypeError": (), "RuntimeError": (),
}
NON_TEXT_PREFIXES = (
    "renpy.music.", "renpy.sound.", "renpy.audio.", "renpy.display.", "renpy.easy.", "renpy.random.seed",
    "im.", "os.", "sys.", "re.", "json.", "pygame.", "achievement.", "config.", "build.", "gui.", "style.",
    "persistent._", "layout.", "theme.", "ui.", "iap.", "updater.", "director.", "_preferences.",
)
# Методы строк и словарей: их аргументы — ключи, разделители, подстроки
NON_TEXT_METHODS = {
    "startswith", "endswith", "split", "rsplit", "join", "replace", "strip", "lstrip", "rstrip", "find",
    "rfind", "index", "count", "get", "pop", "setdefault", "has_key", "encode", "decode", "format", "partition",
    "remove", "discard", "add_attribute", "add_property", "register", "getattr", "match", "search", "sub",
    "findall", "compile", "strftime", "strptime", "keys", "items", "update", "translate",
}

# Свойства и слова языка экранов, после которых строка — текст для игрока
SCREEN_TEXT = {"text", "textbutton", "label", "tooltip", "alt", "prompt", "message", "caption", "title", "default"}
# ...и после которых — картинка, стиль, идентификатор, клавиша
SCREEN_NON_TEXT = {
    "style", "style_prefix", "style_suffix", "style_group", "id", "font", "at", "as", "layer", "tag", "zorder",
    "add", "image", "background", "foreground", "idle", "hover", "selected_idle", "selected_hover", "insensitive",
    "selected_insensitive", "ground", "auto", "idle_background", "hover_background", "selected_background",
    "insensitive_background", "selected_idle_background", "selected_hover_background", "idle_foreground",
    "hover_foreground", "thumb", "base_bar", "left_bar", "right_bar", "top_bar", "bottom_bar", "left_gutter",
    "thumb_shadow", "child", "mouse", "focus", "key", "keysym", "alternate_keysym", "on", "size_group", "variant",
    "color", "idle_color", "hover_color", "selected_color", "insensitive_color", "text_color", "text_font",
    "text_style", "text_idle_color", "text_hover_color", "text_selected_color", "outlines", "text_outlines",
    "hover_sound", "activate_sound", "sound", "scrollbars", "layout", "side", "use", "screen", "transclude",
    "hotspot", "hotbar", "cache", "drag_name", "transform", "xysize", "pos", "anchor", "align", "area",
    "text_align", "language", "mipmap", "hyperlink_functions", "slow_abortable", "substitute", "justify",
    "caret", "allow", "exclude", "pixel_width", "mask", "focus_mask", "idle_child", "hover_child",
}
# Операторы сценария, у которых строки — не текст
SCRIPT_SKIP = {
    "show", "scene", "hide", "play", "queue", "stop", "voice", "with", "jump", "call", "return", "image",
    "transform", "style", "pause", "window", "nvl", "camera", "pass", "init", "label", "screen", "python",
    "menu", "translate", "rpy", "layeredimage", "testcase", "at", "onlayer", "behind", "as", "zorder", "early",
    "hide", "offset", "for",
}
KEYWORDS = {
    "if", "elif", "else", "while", "for", "in", "not", "and", "or", "is", "return", "yield", "lambda", "assert",
    "del", "import", "from", "as", "with", "def", "class", "raise", "except", "try", "finally", "pass", "True",
    "False", "None", "await", "async", "global", "nonlocal", "break", "continue", "print",
}
# Имена переменных и аргументов, в которых текста не бывает
NON_TEXT_NAME = re.compile(
    r"(img|image|sprite|pic|icon|thumb|bg|background|foreground|sound|music|sfx|audio|voice|channel|font|colou?r|"
    r"style|path|file|dir|folder|screen|label|layer|tag|transition|trans|keysym|url|link|ref|id|uid|"
    r"callback|function|func|kind|variant|shader|mask|cursor|mouse|anim|movie|video)s?$", re.I)

FILE_EXT = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif", ".bmp", ".ico", ".mp3", ".ogg", ".wav", ".opus",
    ".flac", ".mp4", ".webm", ".avi", ".mkv", ".ogv", ".mov", ".ttf", ".otf", ".ttc", ".woff", ".rpy", ".rpyc",
    ".rpym", ".rpa", ".py", ".txt", ".json", ".bak", ".save", ".dll", ".exe", ".zip", ".csv", ".xml", ".html",
)
MARKUP = re.compile(r"\{\{|\[\[|\{[^{}]*\}|\[[^\[\]]*\]")


def content_problem(value, strong):
    """Почему строка, скорее всего, не текст для игрока. "" — похожа на текст.
    Возвращает (приговор, причина): приговор "skip" — точно нет, "doubt" —
    сомнительно; strong — место в коде само говорит, что это текст."""
    s = value.strip()
    plain = MARKUP.sub(lambda m: m.group()[0] if m.group() in ("{{", "[[") else "", s).strip()
    low = s.lower()

    if not s:
        return "skip", "пусто"
    if not any(c.isalpha() for c in plain):
        if "[" in s and plain.strip(" .,:;!?()-+/*%$#") == "":
            return "skip", "текст целиком из переменной — переводится перехватчиком"
        return "skip", "нет букв"
    if low.startswith(("http://", "https://", "www.", "mailto:")):
        return "skip", "ссылка"
    if re.fullmatch(r"#[0-9a-fA-F]{3,8}", s) or (re.fullmatch(r"[0-9a-fA-F]{6}|[0-9a-fA-F]{8}", s) and re.search(r"\d", s)):
        return "skip", "цвет"
    if len(plain) < 2:
        return "skip", "одна буква"
    if strong:
        return "", ""

    # Дальше — догадки по виду строки, только для мест, где может быть что
    # угодно. Там, где место само говорит «это текст» (text "..." в экране,
    # имя персонажа), они не нужны: "Hand\nskill\n{b}[hand]{/b}/[max]" — не
    # путь, хотя в нём есть косая черта и нет ни одного пробела.
    one_word = not re.search(r"\s", plain)  # перенос строки тоже разделяет слова
    if low.endswith(FILE_EXT) or re.search(r"\.(png|jpe?g|webp|gif|ogg|mp3|wav|opus|webm|mp4|ttf|otf|rpyc?)\b", low):
        return "skip", "файл"
    if one_word and re.search(r"[/\\]", plain):
        return "skip", "путь"
    letters = [c for c in plain if c.isalpha()]
    cased = [c for c in letters if c.lower() != c.upper()]
    if len(cased) < len(letters):
        return "", ""  # письменность без регистра (японский, китайский…) — это текст
    if "_" in plain and one_word:
        return "doubt", "идентификатор (подчёркивание)"
    if re.search(r"[^\W\d_]\d+$", plain):
        return "doubt", "цифра приклеена к слову"
    if one_word:
        if re.fullmatch(r"[a-z]+[A-Z]\w*", plain):
            return "doubt", "идентификатор (camelCase)"
        if plain.islower():
            return "doubt", "одно слово строчными"
        if re.fullmatch(r"[A-Z]+_[A-Z_0-9]+|K_\w+", plain):
            return "doubt", "идентификатор (КАПС)"
        return "", ""
    if not any(c.isupper() for c in plain) and not re.search(r"[.!?,:;…'’\"()+%$]", plain):
        return "doubt", "слова строчными без знаков — похоже на имя картинки или ключ"
    return "", ""


class Found(object):
    """Строка, найденная в игре."""

    def __init__(self, value, path, line, verdict, reason, where, slot="", piece=False):
        self.value, self.path, self.line = value, path, line
        self.verdict, self.reason, self.where = verdict, reason, where
        self.slot = slot  # куда строка попадает: "имя переменной" или "функция#номер аргумента"
        self.piece = piece  # кусок, который код приклеивает к другому тексту через +


def call_name(name):
    return re.sub(r"\s+", "", name)


def scan_expression(text, first_line, mode, path, out):
    """Просматривает строки в выражении Python или в строке экрана и решает
    по месту каждой, текст ли это. mode: "python" или "screen"."""
    toks = [m for m in TOKEN.finditer(text) if m.lastgroup != "ws"]
    stack = []         # открытые скобки: {"br", "call", "sub", "cmp", "arg", "kw"}
    word = None        # последнее слово вне скобок: свойство экрана или оператор
    target = None      # чему присваивается выражение (вне скобок)

    for i, m in enumerate(toks):
        kind, t = m.lastgroup, m.group()
        prev = toks[i - 1] if i else None
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        prev_t = prev.group() if prev is not None else ""
        nxt_t = nxt.group() if nxt is not None else ""

        if kind == "name":
            if not stack:
                if nxt_t == "=" or nxt_t in ("+=",):
                    target = call_name(t)
                elif t not in KEYWORDS:
                    word = t
            continue

        if kind == "op":
            if t in "([{":
                frame = {"br": t, "call": None, "sub": False, "cmp": False, "arg": 0, "kw": None}
                if prev is not None and prev.lastgroup == "name":
                    if prev_t in ("in", "not") or prev_t in ("==", "!="):
                        frame["cmp"] = True
                    elif prev_t not in KEYWORDS:
                        if t == "(":
                            frame["call"] = call_name(prev_t)
                        elif t == "[" and (mode == "python" or stack):
                            frame["sub"] = True
                elif t == "[" and prev_t in (")", "]"):
                    frame["sub"] = True
                elif prev_t in ("==", "!="):
                    frame["cmp"] = True
                stack.append(frame)
            elif t in ")]}":
                if stack:
                    stack.pop()
            elif t == "," and stack:
                stack[-1]["arg"] += 1
                stack[-1]["kw"] = None
            elif t == "=" and stack and stack[-1]["br"] == "(" and prev is not None and prev.lastgroup == "name":
                stack[-1]["kw"] = prev_t
            continue

        if kind != "str":
            continue

        prefix, _, _ = split_token(t)
        line = first_line + text.count("\n", 0, m.start())
        value = python_value(t)

        # Вызов, внутри которого стоит строка, и её место в нём
        call, arg, kw, sub, cmp_, key = None, None, None, False, False, False
        for depth in range(len(stack) - 1, -1, -1):
            f = stack[depth]
            if f["cmp"]:
                cmp_ = True
                break
            if f["sub"]:
                sub = depth == len(stack) - 1
                break
            if f["br"] == "{" and depth == len(stack) - 1 and nxt_t == ":":
                key = True
            if f["call"]:
                call, arg, kw = f["call"], f["arg"], f["kw"]
                break
        method = call.rsplit(".", 1)[-1] if call else ""
        where = (call + "(…)") if call else (("" if mode == "python" else (word or "")) or (target or ""))
        if call:
            slot = "%s#%s" % (call, kw if kw else arg)
        else:
            slot = (target + ("[]" if stack else "")) if target else ""

        def add(verdict, reason, where=where):
            out.append(Found(value, path, line, verdict, reason, where, slot))

        if "b" in prefix:
            add("skip", "байтовая строка")
            continue
        if call in SDK_CALLS:
            add("skip", "в _() — это находит SDK")
            continue
        if sub or key:
            add("skip", "ключ словаря или индекс")
            continue
        not_in = nxt_t == "not" and i + 2 < len(toks) and toks[i + 2].group() == "in"
        if cmp_ or prev_t in ("==", "!=", "in", "is") or nxt_t in ("==", "!=", "in") or not_in:
            add("skip", "сравнение в условии")
            continue

        # Место в коде, которое само говорит, текст это или нет
        strong = False
        if call:
            if call in TEXT_CALLS or call.endswith(".Action") and call.split(".")[0] in ("tt", "tooltip"):
                args, kws = TEXT_CALLS.get(call, ((0,), ()))
                if (kw is None and arg in args) or (kw in kws):
                    strong = True
                elif kw is not None or call.startswith(("Character", "ADVCharacter", "NVLCharacter")):
                    add("skip", "служебный аргумент " + call)
                    continue
            elif call in NON_TEXT_CALLS or call.startswith(NON_TEXT_PREFIXES):
                allowed = NON_TEXT_CALLS.get(call, ())
                if not (allowed == "rest" and (arg or kw)) and not (allowed != "rest" and arg in allowed and kw is None):
                    add("skip", "имя для " + call)
                    continue
            elif method in NON_TEXT_METHODS:
                add("skip", "аргумент ." + method + "()")
                continue
            if kw and NON_TEXT_NAME.search(kw) and not strong:
                add("skip", "аргумент " + kw + "=")
                continue
        elif mode == "screen" and word:
            if word in SCREEN_TEXT:
                strong = True
            elif word in SCREEN_NON_TEXT or NON_TEXT_NAME.search(word) or re.search(r"(align|pos|size|offset|padding|margin|spacing|minimum|maximum)$", word):
                add("skip", "свойство " + word)
                continue
        elif target and NON_TEXT_NAME.search(target.rsplit(".", 1)[-1]) and not (
                # label — это и метка сценария, и подпись на экране:
                #     define step_labels = ["Pool", "Doing workout"]
                # Метка — идентификатор: start, chapter_2. Остальное — подписи.
                re.search(r"labels?$", target, re.I) and not re.fullmatch(r"[a-z_][a-z0-9_]*|\w*[_\d]\w*", value.strip())):
            add("skip", "переменная не для текста: " + target)
            continue
        elif target and target.startswith(("config.", "build.", "gui.", "style.", "persistent._", "_preferences.")):
            add("skip", "настройка " + target)
            continue

        verdict, reason = content_problem(value, strong)
        if verdict == "skip":
            add(verdict, reason)
            continue

        # Текст, который собирается из кусков уже в коде: таблица переводов
        # ищет строку целиком, а целиком её в коде нет
        after = toks[i + 2].group() if nxt_t == "." and i + 2 < len(toks) else ""
        if "f" in prefix and "{" in value:
            add("doubt", "f-строка: собирается в коде, через tl не переводится")
            continue
        if after == "format" or (nxt_t == "%" and mode == "python"):
            add("doubt", "шаблон для .format или %: собирается в коде, через tl не переводится")
            continue
        if after in ("join", "split", "strip"):
            add("skip", "разделитель")
            continue
        if prev_t in ("+", "+=") or nxt_t == "+":
            # "Required desire " + str(n): целиком такой строки нет, но кусок
            # идёт в перевод обычной строкой, а перехватчик подставит его
            # перевод внутри склеенного. Пробелы и переносы по краям куска —
            # клей между частями: они остаются в значении, в перевод не идут.
            out.append(Found(value.strip(), path, line, verdict or "text",
                             ("кусок склейки: " + reason) if verdict else "", where, slot, piece=True))
            continue

        add(verdict or "text", reason)


def block_kind(parent, head):
    """Вид вложенного блока по его заголовку: script, python, screen или skip."""
    first = head.split(None, 1)[0].rstrip(":") if head.split() else ""
    if parent == "python":
        return "python"
    if parent == "skip":
        return "skip"
    if re.match(r"(init\s+(-?\d+\s+)?)?python\b", head):
        return "python"
    if parent == "screen":
        return "skip" if first in ("transform", "at") else "screen"
    if first == "screen":
        return "screen"
    if first in ("translate", "style", "transform", "image", "layeredimage", "testcase", "show", "scene", "camera",
                 "hide", "with", "window", "play", "queue", "stop", "voice", "pause", "rpy"):
        return "skip"
    return "script"


def scan_file(path, rel, out):
    """Находит строки в одном файле игры."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        source = f.read()

    if rel.endswith("_ren.py"):
        # файл Python с заголовком Ren'Py в первой строке-комментарии
        source = re.sub(r'^\s*"""renpy.*?"""', "", source, count=1, flags=re.S)
        base = "python"
    else:
        base = "script"

    stack = []  # (отступ заголовка, вид блока)
    for lineno, text in logical_lines(source):
        indent = len(text) - len(text.lstrip(" \t"))
        body = text.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        kind = stack[-1][1] if stack else base
        if body.endswith(":"):
            stack.append((indent, block_kind(kind, body)))
        if kind == "skip":
            continue

        if kind == "python":
            if STRING_AT.fullmatch(body) or re.fullmatch(r"[rRuUbB]{1,2}" + STRING, body, re.S):
                continue  # docstring
            scan_expression(text, lineno, "python", rel, out)
            continue

        if kind == "screen":
            if body.startswith("$"):
                scan_expression(text.replace("$", " ", 1), lineno, "python", rel, out)
            elif re.match(r"(default|define)\b", body):
                scan_expression(re.sub(r"^(\s*)(default|define)\b", r"\1       ", text, count=1), lineno, "python", rel, out)
            elif re.match(r"(if|elif|for|while|showif)\b", body):
                scan_expression(text, lineno, "python", rel, out)
            else:
                scan_expression(text, lineno, "screen", rel, out)
            continue

        scan_script_line(text, body, lineno, rel, out)


SAY = re.compile(r'(?:[^\W\d]\w*(?:\s+[@\-]?[\w]+)*\s*)?(?:r?"|r?\'|r?`)')


def scan_script_line(text, body, lineno, rel, out):
    """Строка сценария Ren'Py вне python и экранов."""
    first = re.match(r"[^\W\d]\w*|\$", body)
    first = first.group() if first else ""
    blank = lambda n: " " * n  # noqa: E731

    if first == "$":
        scan_expression(text.replace("$", " ", 1), lineno, "python", rel, out)
        return
    if first in ("define", "default"):
        m = re.match(r"\s*(define|default)\s+(?:-?\d+\s+)?", text)
        scan_expression(blank(m.end()) + text[m.end():], lineno, "python", rel, out)
        return
    if first in ("if", "elif", "while"):
        scan_expression(text, lineno, "python", rel, out)
        return
    if first in ("call", "show") and re.match(r"(call|show)\s+screen\b", body):
        m = re.match(r"\s*(call|show)\s+screen\s+[\w.]+", text)
        if m:
            scan_expression(blank(m.end()) + text[m.end():], lineno, "python", rel, out)
        return
    if first == "call":
        m = re.match(r"\s*call\s+(expression\b)?", text)
        rest = re.sub(r"\bfrom\s+\w+\s*$", "", text[m.end():])
        scan_expression(blank(m.end()) + rest, lineno, "python", rel, out)
        return
    if first == "show" and re.match(r"show\s+text\s+[\"'`]", body):
        m = STRING_AT.search(text)
        if m:
            value = python_value(m.group())
            verdict, reason = content_problem(value, True)
            out.append(Found(value, rel, lineno, verdict or "text", reason, "show text"))
        return
    if first in SCRIPT_SKIP:
        return

    # Реплика или пункт меню: [кто [атрибуты]] "текст"
    if SAY.match(body):
        strings = [m for m in TOKEN.finditer(text) if m.lastgroup == "str"]
        # Две строки подряд — это "Кто" "Что": говорящий назван прямо в реплике,
        # без переменной персонажа. Реплику SDK кладёт в блок перевода, а вот
        # имя в нём остаётся как есть, по-английски. Перевести его можно только
        # отдельной строкой в `strings` — движок ищет там имя перед показом.
        named = len(strings) > 1 and not text[strings[0].end():strings[1].start()].strip() \
            and not text[:strings[0].start()].strip()
        for n, m in enumerate(strings):
            # текст — первая строка и та, что стоит сразу за ней;
            # дальше идут with, аргументы и условия пункта меню
            if n and text[strings[n - 1].end():m.start()].strip():
                break
            line = lineno + text.count("\n", 0, m.start())
            if named and n == 0:
                value = python_value(m.group())  # имя — выражение Python, а не строка сценария
                verdict, reason = content_problem(value, True)
                out.append(Found(value, rel, line, verdict or "text", reason, "имя говорящего"))
                continue
            value = renpy_value(m.group())
            verdict, reason = content_problem(value, True)
            out.append(Found(value, rel, line, verdict or "dialogue", reason, "реплика или пункт меню"))
        return
    # прочее (операторы, определённые игрой) — как выражение
    scan_expression(text, lineno, "python", rel, out)


# --------------------------------------------------------------- что уже есть

def read_translations(tl_dir):
    """Возвращает (множество текстов, которые уже есть в tl; сколько new пустых; сколько new = old)."""
    existing, empty, copied = set(), 0, 0
    for root, _, files in os.walk(tl_dir):
        for name in files:
            # перехватчик — не перевод: строки в его комментариях — примеры
            if not name.endswith((".rpy", ".rpym")) or name == HOOK_FILE:
                continue
            with open(os.path.join(root, name), "r", encoding="utf-8-sig", errors="replace") as f:
                old = None
                for raw in f:
                    line = raw.strip()
                    if line.startswith("#"):
                        # исходник реплики в комментарии:  # e "Hello"
                        found = list(STRING_AT.finditer(line[1:]))
                        # в  # "Кто" "Что"  первая строка — имя говорящего: оно
                        # стоит в блоке как есть и переводом имени не является
                        if len(found) > 1 and not line[1:][found[0].end():found[1].start()].strip() \
                                and not line[1:][:found[0].start()].strip():
                            found = found[1:]
                        for m in found:
                            existing.add(python_value(m.group()))
                        continue
                    m = re.match(r"(old|new)\s+(" + STRING + r")", line, re.S)
                    if not m:
                        continue
                    value = python_value(m.group(2))
                    if m.group(1) == "old":
                        old = value
                        existing.add(value)
                    else:
                        if value == "":
                            empty += 1
                        elif value == old:
                            copied += 1
    return existing, empty, copied


# -------------------------------------------------------------------- запись

HOOK = r'''# Создано скриптом поиска пропущенных строк. Файл можно удалить — игра
# от этого не сломается, просто часть текста останется непереведённой.
#
# Ren'Py переводит по блокам "translate ... strings" только тот текст, что
# написан в коде целиком: text "Привет". Если текст попадает на экран через
# переменную — text "[desc]", "Статус: [status]" — движок подставляет значение
# как есть и перевод не ищет (если автор игры не написал [desc!t]). Этот файл
# заставляет его искать перевод и для подставляемых значений, как будто !t
# стоит везде. Имена картинок ("bg [room]") он не трогает.
#
# Значение, которого целиком в переводе нет, переводится по частям: игра могла
# склеить его на ходу — "Required desire " + str(n) — или обернуть в теги.

init 999 python hide:
    import re
    import renpy.substitutions as _subs

    _MARK = "\x01"
    _TAGS = re.compile(r"(\{\{|\{[^{}]*\})")
    # значок или число по краям строки: "✓ Pool", "Pool: 3"
    _EDGES = re.compile(r"^([\W\d_]*)(.*?)([\W\d_]*)$", re.S | re.U)

    # Куски, которые игра приклеивает к другому тексту через +. Список составил
    # скрипт; переводы кусков лежат в tl вместе с остальными строками.
    _PIECES = ()

    def _pattern(piece):
        # кусок заменяется, только когда стоит отдельно: "Day" — не в "Birthday"
        letter = r"[^\W\d_]"
        return re.compile(("(?<!%s)" % letter if piece[:1].isalpha() else "")
                          + re.escape(piece)
                          + ("(?!%s)" % letter if piece[-1:].isalpha() else ""), re.U)

    _PIECES = [(p, _pattern(p)) for p in sorted(_PIECES, key=len, reverse=True)]
    _built = {}  # значения, уже переведённые по частям

    def _known(s):
        # Пустой перевод (new "") — это незаполненный шаблон, а не просьба
        # показать пустое место: тогда остаётся оригинал.
        return renpy.translation.translate_string(s) or s

    def _entry(s):
        # Перевод строки, если она есть в переводе на этот язык, иначе None.
        # translate_string не говорит, нашлась ли строка, а это важно: строку,
        # которая в переводе есть, но ещё стоит как в оригинале, по частям
        # переводить нельзя — вышло бы наполовину.
        try:
            table = renpy.game.script.translator.strings[renpy.game.preferences.language].translations
        except Exception:
            new = renpy.translation.translate_string(s)
            return new if new and new != s else None
        return table.get(s) or None

    def _text(text):
        # Текст между тегами: целиком; по строкам, если их склеили через "\n";
        # без значка или числа по краям.
        core = text.strip()
        if not core:
            return text
        new = _entry(core)
        if new is None and "\n" in core:
            return "\n".join(_text(line) for line in text.split("\n"))
        if new is None:
            lead, inner, trail = _EDGES.match(core).groups()
            if inner and inner != core:
                new = _entry(inner)
                if new is not None:
                    new = lead + new + trail
        return text if new is None else text.replace(core, new, 1)

    def _by_parts(value):
        # Куски, из которых значение склеено в коде:
        #     $ desc = "Required desire " + str(n) + "/" + str(need)
        for piece, pattern in _PIECES:
            if piece in value:
                new = _entry(piece)
                if new is not None and new != piece:
                    value = pattern.sub(lambda m: new, value)
        # Текст между тегами: игры часто оборачивают значение на ходу —
        #     $ name = "{color=#4083ff}" + name + "{/color}"
        parts = _TAGS.split(value)
        for i in range(0, len(parts), 2):  # на чётных местах текст, на нечётных теги
            parts[i] = _text(parts[i])
        return "".join(parts)

    def _translate_value(value):
        new = _known(value)
        if new != value or _entry(value) is not None:
            return new  # переведено целиком — или ждёт перевода, как есть
        key = (renpy.game.preferences.language, value)
        new = _built.get(key)
        if new is None:
            if len(_built) > 5000:
                _built.clear()
            new = _built[key] = _by_parts(value)
        return new

    def _install():
        if getattr(_subs, "_values_are_translated", False):
            return True
        if not all(hasattr(_subs, n) for n in ("parse", "convert", "substitute")):
            return False

        parse, convert, substitute = _subs.parse, _subs.convert, _subs.substitute
        state = {"translating": False}

        def new_substitute(s, scope=None, force=False, translate=True):
            was = state["translating"]
            # translate=False бывает в двух случаях. Реплика, у которой есть
            # блок перевода: сам текст уже переведён, но переменные в нём всё
            # ещё нужно перевести. И имя картинки, которое движок собирает с
            # force=True: там перевод сломал бы игру.
            state["translating"] = bool(translate) or not force
            try:
                return substitute(s, scope, force, translate)
            finally:
                state["translating"] = was

        def new_parse(s):
            # Движок запоминает разбор каждого шаблона, поэтому метка ставится
            # всегда, а переводить ли значение, решается в момент подстановки.
            for lit, expr, conv, fmt in parse(s):
                if expr is not None and not expr.rstrip().endswith("=") \
                        and "r" not in (conv or "") and "t" not in (conv or ""):
                    conv = (conv or "") + _MARK
                yield lit, expr, conv, fmt

        def new_convert(value, conv, scope):
            if _MARK in conv:
                conv = conv.replace(_MARK, "")
                if state["translating"] and isinstance(value, str) and value:
                    value = _translate_value(value)
                if not conv:
                    return value
            return convert(value, conv, scope)

        _subs.substitute, _subs.parse, _subs.convert = new_substitute, new_parse, new_convert
        # шаблоны, разобранные до этого места, запомнены без метки
        cache = getattr(_subs, "_parse_cached", None)
        if cache is not None and hasattr(cache, "cache_clear"):
            cache.cache_clear()
        _subs._values_are_translated = True
        return True

    try:
        installed = _install()
    except Exception:
        installed = False

    if not installed:
        # Другая версия Ren'Py: запасной способ. Переводит кусок текста, только
        # если он целиком совпал со строкой перевода.
        previous = config.replace_text

        def replace_text(s):
            if previous is not None:
                s = previous(s)
            return _known(s)

        config.replace_text = replace_text
'''


def hook_text(pieces):
    """Перехватчик, в который вписан список кусков склеенного текста."""
    if not pieces:
        return HOOK
    lines = "".join("        %s,\n" % json.dumps(p, ensure_ascii=False) for p in sorted(pieces, key=lambda p: (-len(p), p)))
    return HOOK.replace("    _PIECES = ()\n", "    _PIECES = (\n" + lines + "    )\n", 1)


def tl_path_for(rel):
    """Файл перевода для исходника, как его назвал бы SDK."""
    rel = rel.replace("\\", "/")
    if rel.endswith("_ren.py"):
        rel = rel[:-len("_ren.py")] + ".rpy"
    elif rel.endswith(".rpym"):
        rel = rel[:-1]
    return rel


def write_blocks(tl_dir, lang, found, empty_new, single_file, dry_run):
    """Дописывает найденное в файлы перевода. Возвращает {файл: сколько строк}."""
    groups = OrderedDict()
    for f in found:
        target = single_file or tl_path_for(f.path)
        groups.setdefault(target, []).append(f)

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    written = OrderedDict()
    for target, items in groups.items():
        written[target] = len(items)
        if dry_run:
            continue
        path = os.path.join(tl_dir, *target.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fresh = not os.path.exists(path)
        with open(path, "a", encoding="utf-8", newline="\n") as out:
            out.write(("\ufeff" if fresh else "\n") + "# TODO: Translation updated at %s (строки, которых не нашёл SDK)\n\n" % stamp)
            out.write("translate %s strings:\n\n" % lang)
            for f in items:
                out.write("    # game/%s:%d\n" % (f.path.replace("\\", "/"), f.line))
                out.write('    old "%s"\n' % renpy_quote(f.value))
                out.write('    new "%s"\n\n' % ("" if empty_new else renpy_quote(f.value)))
    return written


def write_report(path, taken, doubtful, skipped, fragments, pieces, hook, head=""):
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write(head)
        out.write("ВЗЯТО В ПЕРЕВОД: %d\n" % len(taken))
        for f in taken:
            out.write("  %s:%d  [%s]  %r\n" % (f.path, f.line, f.where, f.value))

        out.write("\n\nКУСКИ СКЛЕЕННОГО ТЕКСТА: %d\n" % len(pieces))
        out.write("Игра приклеивает их к числам и другому тексту: \"Required desire \" + str(n).\n")
        out.write("В tl они лежат обычными строками (новые — в списке выше), а перехватчик\n")
        out.write("подставляет их перевод внутри склеенного. Порядок частей остаётся как в оригинале.\n")
        if not hook:
            out.write("ВНИМАНИЕ: перехватчик выключен — без него эти куски в игре не переведутся.\n")
        for f in pieces:
            out.write("  %s:%d  [%s]  %r\n" % (f.path, f.line, f.where, f.value))

        out.write("\n\nСОМНИТЕЛЬНЫЕ — НЕ ВЗЯТЫ: %d\n" % len(doubtful))
        out.write("Похожи на имена картинок, ключи и идентификаторы. Если среди них есть текст,\n")
        out.write("впишите его строкой «+ текст» в %s рядом с папкой game.\n" % RULES_FILE)
        for reason in sorted(set(f.reason for f in doubtful)):
            out.write("\n  — %s\n" % reason)
            for f in doubtful:
                if f.reason == reason:
                    out.write("  %s:%d  [%s]  %r\n" % (f.path, f.line, f.where, f.value))

        out.write("\n\nНЕ ПЕРЕВЕДУТСЯ ЧЕРЕЗ tl: %d\n" % len(fragments))
        out.write("Шаблоны f-строк, .format и %: текст собирается в коде из шаблона и значений.\n")
        out.write("Перевести его можно, только поправив сам скрипт игры.\n")
        for f in fragments:
            out.write("  %s:%d  [%s]  %r\n" % (f.path, f.line, f.where, f.value))

        out.write("\n\nОТБРОШЕНО КАК НЕ ТЕКСТ (сколько и почему)\n")
        for reason, n in Counter(re.sub(r"(имя для |аргумент |свойство |переменная не для текста: |настройка |служебный аргумент ).*", r"\1…", f.reason) for f in skipped).most_common():
            out.write("  %6d  %s\n" % (n, reason))


# ----------------------------------------------------------------------- main

def say(*parts):
    """Сообщение о ходе работы. В Ren'Py вывод уходит в его журнал, а там,
    где вывода нет совсем, сообщение просто теряется — работа не должна
    падать из-за него."""
    try:
        print(*parts)
    except Exception:
        pass


def read_rules(base_dir):
    """Читает настройки одной игры из RULES_FILE рядом с папкой game.
    Возвращает (взять, не брать, файлы не просматривать, ошибки)."""
    take, skip, files, problems = set(), set(), set(), []
    path = os.path.join(base_dir, RULES_FILE)
    if not os.path.isfile(path):
        return take, skip, files, problems
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        for n, raw in enumerate(f, 1):
            line = raw.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            mark, text = line[:1], line[1:].lstrip(" ").replace("\\n", "\n")
            if mark == "+" and text:
                take.add(text)
            elif mark == "-" and text:
                skip.add(text)
            elif mark == "!" and text:
                files.add(text.strip().replace("\\", "/").lower())
            else:
                problems.append("%s:%d: строка должна начинаться с +, - или !" % (RULES_FILE, n))
    return take, skip, files, problems


def run(game_dir, lang, single_file=SINGLE_FILE, hook=WRITE_HOOK, doubtful=INCLUDE_DOUBTFUL,
        empty_new=EMPTY_NEW, dry_run=False, report=None):
    """Вся работа над одной игрой: game_dir — её папка game, lang — папка
    языка в game/tl. Возвращает 0, если всё прошло, и 1, если делать нечего
    или не с чем (нет папки перевода, нет исходников)."""
    base_dir = os.path.dirname(os.path.abspath(game_dir))
    say("Игра: %s" % base_dir)
    if not os.path.isdir(game_dir):
        say("\n[ОШИБКА] Не найдена папка game: %s" % game_dir)
        say("Положите скрипт рядом с папкой game или укажите игру: --game ПУТЬ")
        return 1
    tl_dir = os.path.join(game_dir, "tl", lang)
    if not os.path.isdir(tl_dir):
        say("\n[ОШИБКА] Не найдена папка перевода: %s" % tl_dir)
        say("Сначала сделайте Generate Translations в лаунчере Ren'Py, и проверьте имя языка (--lang).")
        return 1
    always_include, always_skip, ignore, rule_problems = read_rules(base_dir)
    for p in rule_problems:
        say("   [настройки] %s" % p)

    say("1. Читаю, что уже есть в tl/%s…" % lang)
    existing, _, _ = read_translations(tl_dir)
    say("   текстов в переводе: %d" % len(existing))

    say("2. Разбираю скрипты игры…")
    sources = []
    for root, dirs, files in os.walk(game_dir):
        dirs[:] = sorted(d for d in dirs if not (root == game_dir and d in ("tl", "cache", "saves")))
        for name in sorted(files):
            rel = os.path.relpath(os.path.join(root, name), game_dir).replace("\\", "/")
            if name.endswith((".rpy", ".rpym", "_ren.py")) and name not in IGNORE_FILES and rel.lower() not in ignore:
                sources.append(os.path.join(root, name))
    if not sources:
        compiled = any(n.endswith((".rpyc", ".rpa")) for _, _, fs in os.walk(game_dir) for n in fs)
        say("\n[ОШИБКА] В игре нет файлов .rpy.")
        if compiled:
            say("Есть только .rpyc/.rpa: сначала распакуйте архивы (unrpa) и декомпилируйте скрипты (unrpyc).")
        return 1

    found = []
    for path in sources:
        rel = os.path.relpath(path, game_dir).replace("\\", "/")
        try:
            scan_file(path, rel, found)
        except Exception as e:  # один странный файл не должен останавливать всё
            say("   [пропущен] %s: %s" % (rel, e))
    say("   файлов: %d, строк в кавычках: %d" % (len(sources), len(found)))

    # Сомнительная строка там, куда не раз попадает явный текст, — тоже текст:
    # "in couple" в той же переменной, что и "In couple with you."
    texts_in = {}
    for f in found:
        if f.verdict == "text" and f.slot:
            texts_in.setdefault(f.slot, set()).add(f.value)
    for f in found:
        # ...но не кусок склейки: " and ", " of " в чужом тексте заменять рискованно
        if f.verdict != "doubt" or len(texts_in.get(f.slot, ())) < 2 or "через tl" in f.reason or f.piece:
            continue
        if "идентификатор" in f.reason or (f.slot.endswith("[]") and "без знаков" not in f.reason):
            continue
        f.verdict, f.reason = "text", ""

    # Каждый текст берётся один раз — по первому месту, где он встретился как текст
    order = {"text": 0, "dialogue": 0, "doubt": 1, "skip": 2}
    best = OrderedDict()
    for f in found:
        if f.value in always_skip:
            f.verdict, f.reason = "skip", "не брать (%s)" % RULES_FILE
        elif f.value in always_include and f.verdict != "text":
            f.verdict, f.reason = "text", ""
        cur = best.get(f.value)
        if cur is None or order[f.verdict] < order[cur.verdict]:
            best[f.value] = f

    fragment = lambda f: "через tl не переводится" in f.reason  # noqa: E731
    taken, doubts, fragments, skipped, known = [], [], [], [], 0
    in_tl = set()  # что в переводе есть или сейчас в него попадёт
    for f in best.values():
        if f.verdict == "skip":
            skipped.append(f)
        elif f.value in existing:
            known += 1
            in_tl.add(f.value)
        elif fragment(f):
            fragments.append(f)
        elif f.verdict == "doubt" and not doubtful:
            doubts.append(f)
        else:
            taken.append(f)
            in_tl.add(f.value)
    by_variable = sum(1 for f in found if "целиком из переменной" in f.reason)

    # Куски склеек, у которых есть строка в переводе: их список нужен
    # перехватчику при каждом запуске, а не только когда кусок найден впервые
    pieces = OrderedDict()
    for f in found:
        if f.piece and f.value in in_tl:
            pieces.setdefault(f.value, f)
    pieces = list(pieces.values())

    say("   уже есть в переводе: %d" % known)
    say("   НОВОГО ТЕКСТА: %d   (из них реплик и пунктов меню: %d)" % (len(taken), sum(1 for f in taken if f.verdict == "dialogue")))
    say("   сомнительных, не взято: %d   шаблонов f-строк, .format и %%, tl не поможет: %d" % (len(doubts), len(fragments)))
    say("   мест, где текст целиком берётся из переменной (нужен перехватчик): %d" % by_variable)
    say("   кусков склеенного текста (их перевод подставляет перехватчик): %d" % len(pieces))
    if pieces and not hook:
        say("   [внимание] перехватчик выключен: куски склеенного текста в игре не переведутся")

    # что сделано — в начало отчёта: в SDK его больше негде увидеть
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    head = ["Язык: %s · %s%s\n" % (lang, stamp, " · пробный запуск, ничего не изменено" if dry_run else "")]
    if taken and not dry_run:
        n = len(taken)
        word = "строка" if n % 10 == 1 and n % 100 != 11 else "строки" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "строк"
        head.append("Дописано в tl/%s: %d %s.\n" % (lang, n, word))
    elif not dry_run:
        head.append("Новых строк нет — файлы перевода не тронуты.\n")
    for p in rule_problems:
        head.append("Ошибка в настройках: %s\n" % p)
    report = report or os.path.join(base_dir, REPORT_FILE)
    write_report(report, taken, doubts, skipped, fragments, pieces, hook, "".join(head) + "\n\n")
    say("3. Отчёт: %s" % report)

    if dry_run:
        say("\nПробный запуск: в игре ничего не изменено.")
        for target, n in write_blocks(tl_dir, lang, taken, True, single_file, True).items():
            say("   %5d  ->  tl/%s/%s" % (n, lang, target))
        return 0
    if not taken:
        say("\nНовых строк нет — файлы перевода не тронуты.")
    else:
        written = write_blocks(tl_dir, lang, taken, empty_new, single_file, False)
        say("\n[ГОТОВО] Дописано строк: %d, в файлы:" % len(taken))
        for target, n in written.items():
            say("   %5d  ->  tl/%s/%s" % (n, lang, target))

    if hook:
        hook_path = os.path.join(tl_dir, HOOK_FILE)
        text, old = hook_text([f.value for f in pieces]), ""
        if os.path.exists(hook_path):
            with open(hook_path, "r", encoding="utf-8") as f:
                old = f.read()
        if old != text:
            with open(hook_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            say("Перехватчик для текста из переменных: tl/%s/%s" % (lang, HOOK_FILE))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Дописывает в game/tl/<язык>/ текст, который не нашёл Ren'Py SDK.")
    ap.add_argument("--game", help="папка игры (в ней лежит game/); по умолчанию — папка скрипта")
    ap.add_argument("--lang", default=LANG, help="имя папки языка в game/tl/ (по умолчанию %s)" % LANG)
    ap.add_argument("--single-file", default=SINGLE_FILE, metavar="ИМЯ.rpy", help="писать всё в один файл в папке языка")
    ap.add_argument("--no-hook", action="store_true", help="не класть перехватчик для текста из переменных")
    ap.add_argument("--doubtful", action="store_true", help="брать и сомнительные строки")
    ap.add_argument("--empty", action="store_true", help='писать new "" вместо оригинала')
    ap.add_argument("--dry-run", action="store_true", help="ничего не менять в игре, только отчёт")
    ap.add_argument("--report", help="куда писать отчёт (по умолчанию в папку игры, рядом с game)")
    args = ap.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    base_dir = os.path.abspath(args.game) if args.game else script_dir
    game_dir = base_dir if os.path.basename(base_dir) == "game" and not os.path.isdir(os.path.join(base_dir, "game")) else os.path.join(base_dir, "game")
    return run(game_dir, args.lang, single_file=args.single_file, hook=WRITE_HOOK and not args.no_hook,
               doubtful=INCLUDE_DOUBTFUL or args.doubtful, empty_new=EMPTY_NEW or args.empty,
               dry_run=args.dry_run, report=args.report)


# -------------------------------------------------------------- Ren'Py SDK

def renpy_translate_args(argv):
    """Из командной строки Ren'Py, которой лаунчер запускает генерацию
    перевода (renpy <игра> translate russian --empty …), берёт язык и
    флаги. None — если делать нечего: генерация служебная (язык None, только
    строки движка, подсчёт) или учебная (rot13, piglatin)."""
    if "translate" not in argv:
        return None
    rest = argv[argv.index("translate") + 1:]
    words = [a for a in rest if not a.startswith("-")]
    flags = set(a for a in rest if a.startswith("-"))
    if not words or words[0] == "None":
        return None
    if flags & {"--count", "--common-only", "--rot13", "--piglatin", "--string"}:
        return None
    return words[0], "--empty" in flags


def install_into_renpy():
    """Ren'Py загрузил файл как расширение (*.rpe.py): команда translate —
    её выполняет кнопка лаунчера «Generate Translations» — после своей
    работы зовёт эту. Больше ничего в работе SDK и игр не меняется."""
    import renpy

    commands = renpy.arguments.commands
    original = commands.get("translate")
    if original is None or getattr(original, "missing_strings", False):
        return

    def translate():
        result = original()
        try:
            found = renpy_translate_args(sys.argv)
            if found is not None:
                lang, empty = found
                say("\n=== Пропущенные строки (%s) ===" % os.path.basename(__file__))
                run(renpy.config.gamedir, lang, empty_new=empty)
        except Exception:
            # перевод SDK уже сделан; ошибка этого шага не должна его портить
            import traceback
            say("[ОШИБКА] Пропущенные строки не дописаны:")
            say(traceback.format_exc())
        return result

    translate.missing_strings = True
    renpy.arguments.register_command("translate", translate, renpy.arguments.display.get("translate", False))


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("\n[ОШИБКА]: %s" % e)
    # окно, открытое двойным щелчком, не должно закрыться сразу
    if len(sys.argv) == 1 and sys.stdin and sys.stdin.isatty():
        try:
            input("\nНажмите Enter, чтобы закрыть окно…")
        except EOFError:
            pass
    sys.exit(code)
elif "renpy.arguments" in sys.modules:
    install_into_renpy()
