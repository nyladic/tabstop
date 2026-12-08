"""One matcher for a folder written in text, used by every export rewrite and by home masking.

A folder is matched by the path it means, not by how it was spelled: any case of `%XX`, a
JSON-escaped slash (`\\/`) or `\\uXXXX`, a run of slashes, a path fastened to a one-letter flag
(`-I/x`, `-C/x`), a `file://` link with any host, a name written composed or decomposed (NFC or
NFD), and a link that leads into the folder. The text is read once into a decoded view that
remembers where each character began and ended in the raw text; the match is made on the view and
the swap is made on the raw text, so everything outside a match stays exactly as written."""

import os
import re
import unicodedata

HEX = frozenset("0123456789abcdefABCDEF")
START = r"(?:(?<![\w.~$/-])|(?<=(?<!\w)-[A-Za-z]))"  # a path starts here, a flag letter may precede
AFTER = r"(?![\w-]|\.\w)"  # a folder ends where no more of a name follows
_TOKEN = re.compile(r"/[^\s'\"<>()\[\]{}|^`\\,;]+")
LOOK_AT = (
    200  # absolute paths looked at for links, so one long note costs a bounded number of calls
)


def _hex2(text: str, at: int) -> bool:
    return (
        text[at : at + 1] == "%"
        and len(text[at + 1 : at + 3]) == 2
        and set(text[at + 1 : at + 3]) <= HEX
    )


def _hex4(text: str, at: int) -> bool:
    return len(text[at : at + 4]) == 4 and set(text[at : at + 4]) <= HEX


def view(text: str) -> tuple[str, list[int], list[int]]:
    """The decoded characters of `text` with the raw offset each begins at and ends at."""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if _hex2(text, i):
            j, raw = i, bytearray()
            while _hex2(text, j):
                raw.append(int(text[j + 1 : j + 3], 16))
                j += 3
            at = i
            for one in raw.decode("utf-8", "replace"):
                width = len(one.encode("utf-8")) if one != "�" else 1
                chars.append(one)
                starts.append(at)
                at += 3 * width
                ends.append(at)
            i = j
        elif char == "\\" and text[i + 1 : i + 2] == "/":
            chars.append("/")
            starts.append(i)
            ends.append(i + 2)
            i += 2
        elif char == "\\" and text[i + 1 : i + 2] == "u" and _hex4(text, i + 2):
            code, step = int(text[i + 2 : i + 6], 16), 6
            if 0xD800 <= code < 0xDC00 and text[i + 6 : i + 8] == "\\u" and _hex4(text, i + 8):
                low = int(text[i + 8 : i + 12], 16)
                if 0xDC00 <= low < 0xE000:
                    code, step = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00), 12
            if (
                0xD800 <= code < 0xE000
            ):  # a lone surrogate is no character, read the backslash alone
                code, step = ord(char), 1
            chars.append(chr(code))
            starts.append(i)
            ends.append(i + step)
            i += step
        else:
            chars.append(char)
            starts.append(i)
            ends.append(i + 1)
            i += 1
    return _composed(chars, starts, ends)


def _composed(chars, starts, ends) -> tuple[str, list[int], list[int]]:
    """The view with each base character and the marks after it written composed (NFC)."""
    out: list[str] = []
    out_starts: list[int] = []
    out_ends: list[int] = []
    i = 0
    while i < len(chars):
        j = i + 1
        while j < len(chars) and unicodedata.combining(chars[j]):
            j += 1
        piece = chars[i] if j == i + 1 else unicodedata.normalize("NFC", "".join(chars[i:j]))
        for one in piece:
            out.append(one)
            out_starts.append(starts[i])
            out_ends.append(ends[j - 1])
        i = j
    return "".join(out), out_starts, out_ends


def _names(folder: str) -> str:
    parts = unicodedata.normalize("NFC", folder).rstrip("/").split("/")
    return (
        "/+" + "/+".join(re.escape(part) for part in parts[1:])
        if not parts[0]
        else "/+".join(re.escape(part) for part in parts)
    )


def links_into(seen: str, folders: list[str]) -> set[str]:
    """Spellings in `seen` that are not a folder's own name but lead into one of the folders, as
    a link does. Only the first few absolute paths are asked of the filesystem."""
    real = {os.path.realpath(one) for one in folders}
    found: set[str] = set()
    for count, token in enumerate(_TOKEN.finditer(seen)):
        if count >= LOOK_AT:
            break
        parts = [part for part in token.group(0).split("/") if part]
        for size in range(1, min(len(parts), 12) + 1):
            prefix = "/" + "/".join(parts[:size])
            if prefix in folders or prefix in found:
                continue
            try:
                if os.path.realpath(prefix) in real:
                    found.add(prefix)
                    break
            except (OSError, ValueError):
                break
    return found


def swap(
    text: str,
    folders,
    replace: str,
    fold: bool = False,
    resolve: bool = False,
    quoted: bool = True,
    spaced: bool = True,
) -> str:
    """`text` with every spelling of each folder written as `replace`. A `file://` link keeps its
    scheme and loses its host. `fold` ignores case; `resolve` also takes links that lead in. With
    `quoted` false a path just after a single quote is left to the caller, who keeps the quote, and
    with `spaced` false a folder followed by a space and a capital word is left to the caller too,
    since it may be the start of an account name that holds spaces."""
    ordered = sorted(
        {one.rstrip("/") for one in folders if len(one.rstrip("/")) > 1}, key=len, reverse=True
    )
    if not ordered:
        return text
    seen, starts, ends = view(text)
    if resolve:
        ordered = sorted({*ordered, *links_into(seen, ordered)}, key=len, reverse=True)
    names = "|".join(_names(one) for one in ordered)
    after = AFTER if spaced else AFTER[:-1] + r"|[ ][A-Z\u00c0-\u00de])"
    pattern = re.compile(
        rf"(?P<url>(?i:file)://[^/\s]*)(?:{names}){after}|{START}(?:{names}){after}",
        re.IGNORECASE if fold else 0,
    )
    out, last = [], 0
    for found in pattern.finditer(seen):
        begin, end = starts[found.start()], ends[found.end() - 1]
        if begin < last or (not quoted and text[begin - 1 : begin] == "'" and begin):
            continue
        out.append(text[last:begin])
        out.append((text[begin : begin + 7] if found.group("url") is not None else "") + replace)
        last = end
    out.append(text[last:])
    return "".join(out)
