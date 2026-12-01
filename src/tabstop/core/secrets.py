"""The one source of secret patterns in Tabstop.

Every filter reads `SECRET` here, so screens, the reader program, test commands, problem lines
and text sent to the model agree on what is a secret. The known token shapes (`SHAPE`) are
patterns that
need nothing around them. Everything else is a key and a value, and one small scanner reads
those, whatever they are written in. It finds a word such as password, token or api key in a key
name, reads the separator and the value after it with their quotes, and hides the value. It reads
JSON (compact, pretty, nested, in arrays, or escaped inside a string), YAML (also a block under
a key), .env and shell assignments, CLI flags, HTTP headers (Authorization with its schemes,
Cookie, Set-Cookie), URLs with a password in them, query strings and connection strings.

The key and the structure stay and only the value goes, so `password=x` reads `password=[redacted]`.
Code that only looks similar stays, such as a call, a variable reference, a placeholder, a type
name, or a setting such as `token_count` or `auth_enabled`. Deciding by key name and value shape
is a heuristic, and docs/privacy.md says so. No pattern finds every secret.

- `hide_secret` hides a whole line that holds a secret, for refused lines and problem details.
- `mask` hides each secret value and keeps the words around it, for notes and messages.
"""

import re
from bisect import bisect_right
from collections import namedtuple

REDACTED = "[redacted]"
KEY_WORDS = (
    r"api[_ -]?key|access[_ -]?key|private[_ -]?key|secret|passw(?:or)?d|pwd|token(?!s\b)"
    r"|auth(?!or)\w*"
)
# Token shapes that are secrets whatever comes before them.
SHAPES = (
    r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}",
    r"(?<![A-Za-z0-9])gh[pousr]_\w{8,}",
    r"(?<![A-Za-z0-9])github_pat_\w+",
    r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}",
    r"(?<![A-Za-z0-9])xox[a-z]-[\w-]+",
    r"(?<![A-Za-z0-9])(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}",
    r"(?<![A-Za-z0-9])AIza[\w-]{35}",
    r"(?<![A-Za-z0-9])glpat-[\w-]{20,}",
    r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}",
    r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}",
    r"(?<![A-Za-z0-9])eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{6,}",
    r"https://hooks\.slack\.com/services/T\w+/B\w+/\w+",
    r"https://discord(?:app)?\.com/api/webhooks/\d+/[\w-]+",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)",
)
SHAPE = re.compile("|".join(f"(?:{shape})" for shape in SHAPES), re.S)

COLON, SEMI = chr(58), chr(59)


class _lazy:
    """A pattern compiled the first time it is used, so a hook that meets text with no key in it
    pays for none of them."""

    def __init__(self, pattern: str, flags: int = 0):
        self._args = (pattern, flags)
        self._compiled: re.Pattern[str] | None = None

    def __getattr__(self, name: str):
        if self._compiled is None:
            self._compiled = re.compile(*self._args)
            for method in ("match", "search", "finditer", "fullmatch", "sub", "split", "pattern"):
                setattr(self, method, getattr(self._compiled, method))  # later calls skip this hop
        return getattr(self._compiled, name)


def _words(text: str) -> frozenset:
    return frozenset(text.split())


# Key words the scanner reads beyond KEY_WORDS.
PASS_WORDS = r"(?<![A-Za-z])(?:pass|pw|passwd|pgpass)(?![A-Za-z])"
EXTRA_WORDS = (
    r"passphrase|passcode|account[_-]?key|x-amz-signature|x-amz-credential|x-goog-signature"
    r"|(?:encryption|signing|master|jwt|hmac|session|service[_-]?role|anon|supabase|stripe|sendgrid"
    r"|firebase|license|ssh|subscription|functions)[_-]?key"
)
KEY_RE = _lazy(rf"(?i)(?:{KEY_WORDS}|{EXTRA_WORDS}|{PASS_WORDS})")
STRONG_RE = _lazy(
    rf"(?i)api[_ -]?key|access[_ -]?key|private[_ -]?key|secret|passw(?:or)?d|pwd|token"
    rf"|{EXTRA_WORDS}"
    r"|(?<=[_.-])(?:pass|pw|passwd|pgpass)(?![A-Za-z])"
)
# A candidate key is a word that holds a key word, the Authorization header, or a cookie.
CANDIDATE = _lazy(
    # the flag may follow an opening quote
    rf"(?:(?<![\w.-])(?!(?<=\\)[nrt](?=[\w.-]*(?:{KEY_WORDS}|{EXTRA_WORDS}|{PASS_WORDS}"
    r"|authorization|cookie2?)))|(?<=\\[nrt]))"
    r"(?P<flag>--?)?(?P<q>(?:\\*[\"'`])?)(?P<inner>--?)?"
    rf"(?P<key>[\w.-]*(?:{KEY_WORDS}|{EXTRA_WORDS}|{PASS_WORDS}|authorization|cookie2?)[\w.-]*)",
    re.I,
)
WORD = _lazy(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# A key whose last or first word says its value is a setting about a credential, not one.
NEUTRAL_LAST = _words(
    "count counts length len size limit max min enabled enable disabled disable required optional "
    "hint hints type kind name names url uri path file dir directory field header param ref prefix "
    "suffix expiry expires expiration expire ttl timeout lifetime age status error version format "
    "algorithm alg endpoint style mode strategy provider scheme policy rotation interval stdin "
    "location label description help text prompt flag flags regex pattern source id ids "
    "minutes seconds days hours duration method env store cmd command class domain host exp "
    "iat sock model backends "
    "validators"
)
NEUTRAL_FIRST = _words("no ask prompt skip disable enable with without")
NOT_CREDENTIAL = _words(
    "tokenizer tokenizers tokenize tokenized tokenization secretary secretariat"
)
FILE_EXTENSIONS = _words(
    "py go js ts tsx jsx mjs rs rb java kt c cc cpp h hpp cs php yaml yml json toml ini cfg conf "
    "txt md sh env lock xml html css sql swift lua pl"
)
HEADERS = _words("authorization proxy-authorization")
COOKIES = _words("cookie set-cookie cookie2")
# An Authorization scheme, and the ones whose payload is a parameter list with spaces in it.
SCHEMES = _words(
    "basic digest negotiate ntlm bearer token apikey api-key hawk oauth dpop mac signature "
    "aws aws4-hmac-sha256 aws4-hmac-sha512 gnap hoba scram-sha-256 vapid"
)
SIMPLE_SCHEMES = _words("aws basic bearer token apikey api-key negotiate ntlm dpop")
ATTRIBUTES = _words("path domain expires max-age secure httponly samesite priority partitioned")
LITERALS = _words("true false null none nil undefined yes no on off read write inherit")
CODE_WORDS = _words("await new typeof void yield async function lambda not")
AFTER_BEARER = _words(
    "token tokens auth authentication authorization scheme header headers credentials credential "
    "realm only string value type flow access the a an for with and or as in on of to from by is"
)
TYPES_SRC = (
    r"&?(?:'\w+ )?(?:str|string|int|integer|bool|boolean|float|number|bytes|bytearray|any|object|"
    r"unknown|secretstr|secretbytes|secret|char|varchar|text|"
    r"optional\[[\w., |\[\]]*\]|final\[[\w.,\[\]]*\]"
    r"|union\[[\w., |\[\]]*\])(?:\[\])?"
)
TYPES = _lazy(TYPES_SRC, re.I)
TYPED_GAP = _lazy(r"[ \t]+" + TYPES_SRC + r"[ \t]*=(?!=)[ \t]*", re.I)
YAML_PROP = _lazy(r"[&!]\S*[ \t]+(?=\S)")
TUPLE = _lazy(r"\([ \t]*([\"'])[^\"'\n]*\1[ \t]*,[ \t]*([\"'])([^\"'\n]*)\2[ \t]*\)")
WRAPPED = _lazy(
    r"(?i)(?:[\w.]*\.)?(?:secretstr|secretbytes|secret|jsonencode|sensitive|str|bytes)"
    r"\([ \t]*([\"'])(.*)\1[ \t]*\)\Z"
)
PLAIN_REFERENCE = _lazy(r"\$(?:\w+|\{[^{}]*\}|\([^()]*\))\Z|`[^`]*`\Z")
PROSE_SCHEMES = _words(
    "required needed missing invalid denied failed error errors header headers unauthorized "
    "forbidden expired optional ignored disabled enabled unset empty present absent allowed"
)
SHELL_FALLBACK = _lazy(r"\$\{[A-Za-z_]\w*:?[-=]([^{}]+)\}\Z")
SSHPASS = _lazy(r"(?<![\w-])sshpass(?![\w-])")
DOCKER_LOGIN = _lazy(r"(?i)\b(?:docker|podman|skopeo|oras|helm|crane|nerdctl)\b.*\blogin\b")
GLUED_USER = _lazy(r"(?<![\w-])-u(?=[^\s=:-]+:)")
CURL_COOKIE = _lazy(r"(?<![\w-])-b[ \t]+(?=[^\s-])")
QUERY_KEY = _lazy(r"(?i)(?<=[?&])(?:key|sig|signature|code|session|appid)=")
HERE_STRING = _lazy(r"(?<![\w-])--with-(?:token|password)\b[^\n]*?<<<[ \t]*")
AFTER_TYPE = _lazy(r"[ \t]*(?:\|[ \t]*\w+[ \t]*)?=(?!=)[ \t]*")

TUPLE_SEP = _lazy(r"[ \t]*(?P<sep>,)[ \t]*(?=[\"'])")
SEP = _lazy(r"(?:\*\*|__)?[ \t]*\??[ \t]*(?P<sep>=>|:=|=(?![=~])|:(?!:))(?:\*\*|__)?[ \t]*")
SCHEME_ONLY = _lazy(r"[A-Za-z][\w.~+/-]*[ \t]*")
FALLBACK = _lazy(
    r"""(?:\bor\b|\|\||\?\?)[ \t]*(["'])([^"'\n]+)\1|"""
    r"""(?:getenv|environ\.get|\.get)\([^()\n]*?,[ \t]*(["'])([^"'\n]+)\3"""
)
# Text with none of these has no key, header, URL or flag for the scanner to read, so it is skipped.
# Plain substring tests on the lower-cased text cost far less than a pattern with every key word.
TRIGGERS = [
    *"key secret pass pw token auth cookie bearer -u -p -a -b --with- account".split(),
    *"signature credential x-goog sig code= session= appid=".split(),
    COLON + "//",
    "@tcp(",
    "@unix(",
]
KEYISH = (*"key secret pass pw token auth cookie account signature credential x-goog".split(),)
CODE_LINE = _lazy(
    r"[ \t]*(?:async[ \t]+)?"
    r"(?:class|def|for|except|case|match|with|elif|if|while|try|else|finally)\b"
)
CONTROL = _lazy(r"(?i)\b(?:if|elif|while|assert|not|and|or)\b[ \t(]*\Z")
SPACE = _lazy(r"[ \t]+")
LEADING = _lazy(r"[ \t>*_#-]*")
CLOSE_QUOTE = _lazy(r"\\*[\"'`]")
OPEN_QUOTE = _lazy(r"\\*[\"'`]")
SCHEME_AT = _lazy(r"([A-Za-z][\w.~+/-]*)(?:[ \t]+|\\ )(?=\S)")
PARTIAL = _lazy(r"\[(?:r(?:e(?:d(?:a(?:c(?:t(?:ed?)?)?)?)?)?)?)?-?")
REFERENCE = _lazy(
    r"(?-i:\$(?:[A-Z_][A-Z0-9_]*|\{[^{}]*\}|\([^()]*\)|[@*#?!-])\Z)|%\w+%\Z|%s\Z|%\(\w+\)s\Z|\?\Z|:\w+\Z|\$\d+\Z|\$\{\{.*\}\}\Z|\{\{.*\}\}\Z|<[^<>\s]{1,40}>\Z|\.\.\.\Z|[*x#\u2022]{3,}\Z|\{[^{}\s]*\}\Z",
    re.I,
)
CALL = _lazy(r"[A-Za-z_][\w.:]*\(|[A-Za-z_][\w.]*\[[^\]]*\]\Z|(?:\[\]|\{\}|\(\))\Z")
OBJECT_PATH = _lazy(
    r"(?i)(?:self|this|os|process|env|environ|settings|config|cfg|conf|args|opts|options|params|"
    r"request|req|ctx|context|secrets|vault|creds|flags|cli|input|sys)(?:\.|\[)"
)
USER_FLAG = _lazy(r"(?<![\w-])(?P<flag>--user|--proxy-user|-u)(?:[ \t]+|=)(?=[^\s-])")
BEARER_WORD = _lazy(r"(?i)(?<![\w-])bearer[ \t]+(?=\S)")
URL_PASSWORD = _lazy(
    r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s/:@\"'<>]*:)(?!\[redacted\]@)([^\s/\"'<>]+)(?=@)"
    r"|(?<![\w:/@.-])([\w.-]+:)(?!\[redacted\]@)([^\s@\"'<>]+)(?=@(?:tcp|unix)\()"
    r"|(\b[a-z][a-z0-9+.-]*://)([A-Za-z0-9_.~-]{16,})(?=@)"
)
NAME_BEFORE = _lazy(r"(?i)\b(?:name|key|variable|env)[\"']?[ \t]*[:=][ \t]*[\"']?\Z")
VALUE_NEXT = _lazy(
    r"(?is)[\"']?[ \t]*[,\n]?[\s,{-]*(?:#[^\n]*\n[\s,{-]*)*[\"']?value[\"']?[ \t]*[:=][ \t]*"
)
BLOCK_HEAD = _lazy(r"[|>][+-]?\d?[ \t]*(?:#.*)?$", re.M)
SET_WORD = _lazy(r"(?i)(?<![\w-])(?:env|arg|set|setenv)[ \t]+\Z")
MYSQL_FLAG = _lazy(r"(?<![\w-])-p(?=[^\s-])")
YAML_KEY = _lazy(r"(?:-[ \t]+)*(?P<k>\"[^\"\n]*\"|'[^'\n]*'|[^\s:#][^:#\n]*?)[ \t]*:(?:[ \t]+|\Z)")
LIST_ITEM = _lazy(r"(?:-[ \t]+)+")
LITERAL = _lazy(r"[^\s,:\"'\[\]{}]+")
NUMBER = _lazy(r"-?\d[\d.eE+-]*\Z")
PAIR_AHEAD = _lazy(r"[ \t]*[\w. -]{1,40}=")
KEY_AHEAD = _lazy(r"[ \t]*[\w.-]{1,40}[=:]")
TAB_AHEAD = _lazy(
    r"[ \t]*[\w.-]{1,40}[ \t]*[=:]"
)  # a one-word key, so a spaced key never empties a value after a leading tab
# after an escaped line break, a space may precede the separator, and a key may be `API Key`
BREAK_AHEAD = _lazy(
    r"[ \t]*(?:(?:[\w.-]{1,40}[ \t]+){1,2}(?:key|secret|token|password|passphrase|id|name)"
    r"|[\w.-]{1,40})[ \t]*[=:]",
    re.I,
)
QUERY_AHEAD = _lazy(r"[\w.%-]+=")
COOKIE_SPLIT = _lazy(rf"[{SEMI}]|,(?=[ \t]*[^\s{SEMI},=]+=)")
COOKIE_NAME = _lazy(rf"[ \t]*([^\s{SEMI}=]+)=")
BRACE_NAME = _lazy(r"[A-Za-z_][A-Za-z_.]*\d{0,2}(?:\[[^\]]*\])?(?:![rsa])?(?::[^{}]*)?\Z")
BRACE_PLAIN = _lazy(r"[A-Za-z_][\w.]*\Z")
BRACE_TEMPLATE_END = _lazy(r"\}\}[ \t]*" + SEMI + r"[ \t]*[A-Za-z][\w ]*=")
RUST_FORMAT = _lazy(  # the Rust macros that fill braces from arguments, not concat! or include_str!
    r"(?<![\w])(?:format|format_args|print|println|eprint|eprintln|write|writeln|panic|assert|assert_eq|assert_ne|debug_assert|unreachable|todo|unimplemented|trace|debug|info|warn|error)!\(\Z"
)
QUOTED_REFERENCES = _lazy(
    r"(\")(?:\$(?:\w+|\{[^{}]*\}))+\1\Z"
)  # variables in double quotes only, single quotes keep a literal and a command may print one
PLAIN_END = ".,!?\u2026" + SEMI + COLON
MARKS = "\ufdd0\ufdd1"  # the marks lint mode puts around cleaned text, never part of a value


# Plain namedtuples, because a typing.NamedTuple class loads ast on Python 3.14, which a hook
# must not import.
_Edit = namedtuple("_Edit", ["start", "first", "last", "real"], defaults=[True])
_Edit.__doc__ = """One value to hide. `start` is where its key begins, for `sub`, and `real` is
false for the marker given to a key with nothing after it, which is not a secret."""

# first and last are the text inside the quotes, or the whole value when it has none. pure is a
# quoted string that is the whole value, with nothing run on after its quote.
_Value = namedtuple("_Value", ["outer_first", "outer_last", "first", "last", "quoted", "pure"])


def key_kind(key: str) -> str:
    """What a name such as a flag or a variable names, read as whole words, so `--no-auth` and
    `--token-count` are settings and `--auth-token` is a credential."""
    return _kind(key)


def _kind(key: str) -> str:  # noqa: PLR0911 - each early return names one verdict
    """What the key names. A header (authz or cookie), a credential (cred), an authentication
    setting that holds a credential only when its value looks like one (authkey), or nothing."""
    low = key.lower().strip(".-_").rsplit(".", 1)[-1]
    if "." in key.strip(".") and low in FILE_EXTENSIONS:
        return ""  # a file name such as token_test.go, before its line number
    if low in HEADERS:
        return "authz"
    if low in COOKIES:
        return "cookie"
    if low in ("www-authenticate", "proxy-authenticate") or not KEY_RE.search(key):
        return ""
    words = [word.lower() for word in WORD.findall(key)]
    if not words or words[-1] in NEUTRAL_LAST or words[0] in NEUTRAL_FIRST:
        return ""
    if NOT_CREDENTIAL & set(words):
        return ""
    return "cred" if STRONG_RE.search(key) else "authkey"


_LINES: tuple = ("", [0])  # the text last indexed and the offset each of its lines starts at
_OPEN: tuple = (
    "",
    -1,
    0,
    "",
)  # the text, the line start, how far it was read, the quote open there


def _starts(text: str) -> list[int]:
    """Where each line of the text starts. Kept for the text last asked about, so a long line
    with many keys is not searched from its start for every one."""
    global _LINES  # noqa: PLW0603 - a one-entry cache for the text last asked about
    cached = _LINES
    if cached[0] is not text:
        cached = (text, [0] + [at + 1 for at, char in enumerate(text) if char == "\n"])
        _LINES = cached
    return cached[1]


def _eol(text: str, at: int) -> int:
    starts = _starts(text)
    after = bisect_right(starts, at)
    return starts[after] - 1 if after < len(starts) else len(text)


def _line_start(text: str, upto: int) -> int:
    starts = _starts(text)
    return starts[bisect_right(starts, upto) - 1]


def _enclosing(text: str, upto: int) -> str:
    """The quote still open at `upto` on its line, so a value in `"user=x&password=y"` ends at
    the quote that closes that string."""
    global _OPEN  # noqa: PLW0603 - a one-entry cache for the text last asked about
    first = _line_start(text, upto)
    cached = _OPEN
    quote, at = "", first
    if cached[0] is text and cached[1] == first and cached[2] <= upto:
        at, quote = cached[2], cached[3]
    while at < upto:
        char = text[at]
        if char == "\\":
            at += 2
            continue
        if quote and char == quote:
            quote = ""
        elif not quote and char in "\"'":
            quote = char
        at += 1
    _OPEN = (text, first, at, quote)
    return quote


def _command_line(text: str, at: int) -> str:
    """The shell command that holds `at`, with lines that end in a backslash joined to the next."""
    first = max(_line_start(text, at), at - 400)
    while first > 1 and text[first - 2 : first - 1] == "\\":
        first = max(_line_start(text, first - 2), at - 400)
    last = min(_eol(text, at), at + 400)
    while last < len(text) and text[last - 1 : last] == "\\" and last < at + 400:
        last = _eol(text, last + 1)
    return text[first:last].replace("\n", " ")


def _starts_line(text: str, line: int, at: int) -> bool:
    """Whether only indentation and list dashes lie between the start of the line and `at`."""
    return LEADING.match(text, line).end() >= at


def _quote_end(text: str, at: int, eol: int, opener: str) -> int | None:
    """The index after the quote that closes the string opened at `at` (the opener is the quote
    with any backslashes before it), or None when the line ends first."""
    start = at + len(opener)
    if len(opener) > 1:
        close = text.find(opener, start, eol)
        return None if close < 0 else close + len(opener)
    while start < eol:
        if text[start] == "\\":
            start += 2
        elif text[start] == opener:
            return start + 1
        else:
            start += 1
    return None


def _ends_here(text: str, at: int, eol: int) -> bool:
    """Whether a semicolon, comma or ampersand inside an unquoted value ends it because another
    pair follows, as in `Password=x;User Id=sa` or `a=1&token=x&b=2`."""
    char, after = text[at], at + 1
    if after >= eol or text[after].isspace():
        return char in "," + SEMI
    if char == SEMI:
        return PAIR_AHEAD.match(text, after, eol) is not None
    if char == "&":
        return QUERY_AHEAD.match(text, after, eol) is not None
    return KEY_AHEAD.match(text, after, eol) is not None


def _trim(text: str, first: int, last: int) -> int:
    """Where an unquoted value ends once the sentence punctuation, an unmatched quote and the
    closers of an enclosing bracket are taken off its end."""
    for _ in range(64):
        if last <= first:
            break
        char = text[last - 1]
        if (
            char in PLAIN_END
            or (char in "\"'`" and text.count(char, first, last) % 2)
            or (
                char in ")]}>"
                and text.count(char, first, last)
                > text.count("([{<"[")]}>".index(char)], first, last)
            )
        ):
            last -= 1
        else:
            break
    return last


def _break_len(text: str, at: int, eol: int, enclosing: str) -> int:
    """The length of a line break written as an escape that starts at `at`, or 0. One rule for
    every value scan, in a JSON string, in nested JSON and in plain pasted text: a run of
    backslashes then n, or r and n. A single escape inside a JSON string always ends the value.
    Anywhere else it ends it only when a header or key follows, so a backslash inside a value
    (a path, a password) stays part of it."""
    if text[at] != "\\" or (at and text[at - 1] == "\\"):
        return 0
    end = at
    while end < eol and text[end] == "\\":
        end += 1
    run = end - at
    if text[end : end + 1] not in ("n", "r", "t") or run > 2:
        return 0
    end += 1
    if text[end - 1] == "r":  # the carriage return of a pair, then its line feed
        again = end
        while again < eol and text[again] == "\\":
            again += 1
        if again - end == run and text[again : again + 1] == "n":
            end = again + 1
    if run == 1 and enclosing == '"':
        return end - at
    return end - at if BREAK_AHEAD.match(text, end, eol) else 0


def _past_tabs(text: str, at: int, eol: int, enclosing: str) -> int:
    """Where a value starts after the escaped tabs written before it. A tab that ends the value
    (a key follows it) or is followed by a space is spacing, and so is the space after it, unless
    a key follows that space. So `password=\\t secret` holds `secret`, and `password=\\t user=x`
    holds nothing."""
    first = at
    while text.startswith(("\\t", "\\\\t"), at):
        after = at + 2 + (text[at + 1] == "\\")
        if not _break_len(text, at, eol, enclosing) and text[after : after + 1] not in (" ", "\t"):
            break
        at = after
    if at > first:
        gap = SPACE.match(text, at, eol)
        if gap and not TAB_AHEAD.match(text, at, eol):
            at = gap.end()
    return at


def _read_bare(text: str, at: int, eol: int, enclosing: str) -> int:
    last = at
    if text.startswith("{{", at):
        close = text.find("}}", at, eol)
        return eol if close < 0 else close + 2
    if text.startswith(("$(", "${"), at):  # a command or variable reference, spaces and all
        depth, last = 0, at + 1
        opener = text[last]
        closer = ")" if opener == "(" else "}"
        while last < eol:
            depth += text[last] == opener
            depth -= text[last] == closer
            last += 1
            if depth == 0:
                break
        at = last
    last = at = _past_tabs(
        text, last, eol, enclosing
    )  # an escaped tab after the separator is space
    while last < eol:
        char = text[last]
        if char.isspace() or char in MARKS or (enclosing and char == enclosing):
            break
        if char == "\\" and text[last + 1 : last + 2] == " ":
            last += 2
            continue
        if char == "\\" and text[last + 1 : last + 2] in ('"', "'"):
            break
        if char == "\\" and _break_len(text, last, eol, enclosing):
            break  # an escaped line break ends the value, wherever the value is read
        if char in ",&" + SEMI and _ends_here(text, last, eol):
            break
        if char in "\"'":
            close = text.find(char, last + 1, eol)
            if close > 0 and text[last + 1 : close].strip():
                last = close + 1
                continue
        last += 1
    return _trim(text, at, last)


def _read(text: str, at: int, eol: int, enclosing: str, line: bool = False) -> _Value:
    """The value that starts at `at`. A quoted string is whole, spaces and all. An unquoted value
    is the next run of non-space characters, or the rest of the line when `line` is set, as a
    header's is, up to the quote that closes the string around it."""
    prefix = int(text[at : at + 1] in tuple("fFrRbBuU") and text[at + 1 : at + 2] in ('"', "'"))
    opened = OPEN_QUOTE.match(text, at + prefix)
    if opened:
        opener = opened.group(0)
        end = _quote_end(text, at + prefix, eol, opener)
        inner = at + prefix + len(opener)
        if end is None:
            return _Value(at, eol, inner, eol, True, False)
        close = end - len(opener)
        if (
            end >= eol
            or text[end].isspace()
            or text[end] in ",}])&" + SEMI + COLON + MARKS + enclosing
        ):
            return _Value(at, end, inner, close, True, True)
        run = _read_bare(text, end, eol, enclosing)
        return _Value(at, run, at, run, False, False)
    if line:
        at = _past_tabs(text, at, eol, enclosing)
        last = at
        while last < eol and text[last] not in MARKS:
            if enclosing and text[last] == enclosing and text[last - 1] != "\\":
                break
            if text[last] == "\\" and _break_len(text, last, eol, enclosing):
                break
            last += 1
        while last > at and text[last - 1] in " \t\r":
            last -= 1
        return _Value(at, last, at, last, False, False)
    last = _read_bare(text, at, eol, enclosing)
    return _Value(at, last, at, last, False, False)


def _blob(value: str, size: int = 16) -> bool:
    """Whether a word has the look of a credential, not of a plain word."""
    return len(value) >= size or any(char.isdigit() or char in "+/=.~" for char in value)


def _not_secret(value: str, quoted: bool, sep: str, kind: str) -> bool:
    """Whether a value after a credential key is nothing to hide, such as an empty string, the
    marker, a reference to a variable, a call, a placeholder or a type name."""
    if not value.strip() or value == REDACTED or PARTIAL.fullmatch(value):
        return True
    if value.lower() in LITERALS or REFERENCE.match(value):
        return True
    if not quoted and value.lower() in CODE_WORDS:
        return True
    if not quoted and (CALL.match(value) or OBJECT_PATH.match(value)):
        return True
    if not quoted and sep == COLON and TYPES.fullmatch(value):
        return True
    return kind == "authkey" and (not _blob(value) or (value.isdigit() and len(value) < 8))


def _word(text: str, got: _Value) -> str:
    return text[got.first : got.last]


class _Scan:
    def __init__(self, text: str):
        self.text = text
        self.edits: list[_Edit] = []

    def add(self, start: int, first: int, last: int, real: bool = True) -> None:
        if (first < last or not real) and self.text[first:last] != REDACTED:
            self.edits.append(_Edit(start, first, last, real))

    def value(self, start: int, got: _Value, key_quoted: bool) -> None:
        """The whole value, keeping its quotes when the key was quoted, as JSON does."""
        if got.quoted and got.pure and key_quoted:
            self.add(start, got.first, got.last)
        else:
            self.add(start, got.outer_first, got.outer_last)

    def payload(self, start: int, first: int, last: int, kind: str, enclosing: str) -> int | None:  # noqa: PLR0911 - each early return names one verdict
        """A scheme then its payload, as in `Bearer x`. Returns where the payload ends, which is
        where scanning goes on so a later credential on the line is still read, or None when the
        value was not one."""
        found = SCHEME_AT.match(self.text, first, last)
        if not found:
            return None
        scheme, at = found.group(1).lower(), found.end()
        first = _read_bare(self.text, at, last, enclosing)
        word = self.text[at:first]
        known = scheme in SCHEMES or scheme.startswith(("aws4-", "scram-"))
        if word == REDACTED:
            return first
        if not known and not (kind == "authz" and self.unknown_payload(at, last, word, scheme)):
            return None
        if not known and _blob(scheme, 20):
            # `Authorization: <token> more`, the first word is the credential, not a scheme
            return None
        end = first
        if scheme not in SIMPLE_SCHEMES:  # a parameter list, with spaces in it, to the end
            end = last
            while end > first and self.text[end - 1] in " \t.,":
                end -= 1
        if kind != "authz" and not _blob(word, 8):
            return None
        if word and not _not_secret(word, False, " ", "cred"):
            self.add(start, at, end)
            if end == first and self.text.startswith(COLON, first) and KEY_RE.search(word):
                # `Bearer X-Api-Key: v`, the word names a key, so the value after it is read too
                return at
            return end
        return first  # the word is proven safe, and what follows it is not

    def unknown_payload(self, at: int, last: int, word: str, scheme: str) -> bool:
        """Whether what follows a scheme this code does not know, in an Authorization header, is a
        credential. A lone token or a list of name=value parameters is. A run of plain words
        after a lower case word, as in `Authorization: required for this endpoint`, is prose."""
        if (
            not word
            or word[:1] == "["
            or scheme in PROSE_SCHEMES
            or scheme in LITERALS
            or scheme in NEUTRAL_FIRST
            or scheme in CODE_WORDS
            or scheme in AFTER_BEARER
        ):
            return False
        rest = self.text[at:last].strip(" \t.,")
        return len(rest.split()) == 1 or "=" in rest or _blob(word, 12)

    def flag_value(self, start: int, got: _Value) -> None:
        """The value of a password flag. A shell expansion with a literal fallback hides only the
        literal, as for a key, and anything else goes through the usual test."""
        word = _word(self.text, got)
        fallback = SHELL_FALLBACK.match(word)
        if fallback:
            if not PLAIN_REFERENCE.match(fallback.group(1)):
                self.add(start, got.first + fallback.start(1), got.first + fallback.end(1))
        elif not _not_secret(word, got.quoted, " ", "cred"):
            self.value(start, got, False)

    def cookie(self, start: int, first: int, last: int, enclosing: str) -> None:
        """Hides each cookie value. A part that is no name and value, such as a header run on
        after the cookie, is not read here, and the caller scans it as text."""
        at = first
        for part in COOKIE_SPLIT.split(self.text[first:last]):
            named = COOKIE_NAME.match(part)
            if named and named.group(1).lower() not in ATTRIBUTES:
                got = _read(self.text, at + named.end(), at + len(part), enclosing)
                self.add(start, got.outer_first, got.outer_last)
            at += len(part) + 1

    def json_scope(self, start: int, at: int) -> int | None:  # noqa: C901,PLR0912 - one scanner state machine
        """Every scalar in the JSON or YAML flow object or array that opens at `at`, with its keys
        kept. Returns where it ends, or None when it is not a collection of values and reads as
        an ordinary value."""
        stack: list[str] = []
        text, found, k = self.text, [], at
        plain = True  # nothing yet that says this is a collection and not a pattern like [a-z]
        while k < len(text):
            char = text[k]
            quote = OPEN_QUOTE.match(text, k)
            if text.startswith(REDACTED, k):
                k += len(REDACTED)
                continue
            if quote:
                opener = quote.group(0)
                end = _quote_end(text, k, len(text), opener)
                if end is None:
                    return None
                after = end
                while after < len(text) and text[after] in " \t":
                    after += 1
                if not (stack[-1:] == ["{"] and text[after : after + 1] == COLON):
                    found.append((k + len(opener), end - len(opener)))
                plain = False
                k = end
                continue
            if char in "{[":
                stack.append(char)
            elif char in "}]":
                if not stack:
                    return None
                stack.pop()
                if not stack:
                    k += 1
                    break
            elif char in ", \t\r\n" + COLON:
                plain = plain and char not in "," + COLON
            else:
                lit = LITERAL.match(text, k)
                if not lit:
                    return None
                word, after = lit.group(0), lit.end()
                if text[after : after + 1] in ("[", "("):
                    return None  # an index or a call, so code and not a collection of values
                while after < len(text) and text[after] in " \t":
                    after += 1
                is_key = stack[-1:] == ["{"] and text[after : after + 1] == COLON
                if not is_key and word.lower() not in LITERALS:
                    found.append((k, lit.end()))
                k = lit.end()
                continue
            k += 1
        found = [(a, b) for a, b in found if text[a:b] != REDACTED]
        if plain and not any(text[a:b].lstrip("-").isdigit() for a, b in found):
            return None
        for first, last in found:
            self.add(start, first, last)
        return k

    def block(self, start: int, key_at: int, eol: int, literal: bool = False) -> int | None:
        """The lines indented under a YAML key that has nothing after it, with every value in them
        hidden. Returns where the block ends, or None when the key has none."""
        text = self.text
        line = _line_start(text, key_at)
        if not _starts_line(text, line, key_at):
            return None
        indent = key_at - line
        at, end = eol + 1, None
        while at <= len(text):
            stop = _eol(text, at)
            body = text[at:stop]
            if body.strip():
                width = len(body) - len(body.lstrip(" \t"))
                if width <= indent:
                    break
                if not self.block_line(start, at + width, stop, literal):
                    break
                end = stop
            at = stop + 1
        return end

    def block_line(self, start: int, at: int, eol: int, literal: bool = False) -> bool:
        """One line of a block. Returns false when it is prose, a line with spaces that is neither
        a key nor a list item, which ends the block."""
        text = self.text
        if text[at] == "#":
            return True
        item = LIST_ITEM.match(text, at, eol)
        begin = item.end() if item else at
        keyed = YAML_KEY.match(text, begin, eol)
        if keyed:
            begin = keyed.end()
            if begin >= eol:
                return True
            words = [word.lower() for word in WORD.findall(keyed.group("k"))]
            if words and words[-1] in NEUTRAL_LAST | _words("issuer"):
                return True  # a setting inside the block, such as type or file
        got = _read(text, begin, eol, "", line=True)
        word = _word(text, got)
        if not (keyed or item or got.quoted or literal) and " " in word.strip():
            return False
        if not _not_secret(word, got.quoted, "", "cred"):
            self.add(start, got.outer_first, got.outer_last)
        return True

    def doubled(self, start: int, vs: int) -> int | None:
        """An ODBC value that opens with a literal brace, `{{alpha`, a semicolon, `beta}}}`,
        where `}}` is one
        closing brace in the value and a single `}` ends it. Returns where it ends, or None when
        it is a template, which is a pair of braces around a name and then another setting."""
        text, at = self.text, vs + 1
        limit = min(len(text), vs + 600)
        while at < limit and (text[at] != "}" or text.startswith("}}", at)):
            at += 2 if text.startswith("}}", at) else 1
        body = text[vs + 1 : at]
        if at >= limit or "}}" not in body or BRACE_TEMPLATE_END.search(body):
            return None
        after = SPACE.match(text, at + 1)
        after = after.end() if after else at + 1
        if not (
            SEMI in body
            or text[after : after + 1] == SEMI
            or text[_line_start(text, start) : start].rstrip().endswith(SEMI)
        ):
            return None
        self.add(start, vs, at + 1)
        return at + 1

    def formats(self, vs: int, close: int) -> bool:
        """Whether the braces at `vs` sit in a string that code fills in, which is an f-string, a
        string that `.format` is called on, or a Rust format macro."""
        text = self.text
        quote = _enclosing(text, vs)
        if not quote:
            return False
        at, opened, shut = _line_start(text, vs), -1, ""
        while at < vs:
            if text[at] == "\\":
                at += 2
                continue
            if shut and text[at] == shut:
                shut = ""
            elif not shut and text[at] in "\"'":
                shut, opened = text[at], at
            at += 1
        if opened < 0:
            return False
        run = opened
        while run > 0 and text[run - 1] == quote:
            run -= 1
        begin = run
        while begin > 0 and text[begin - 1].isalpha():
            begin -= 1
        if "f" in text[begin:run].lower() or RUST_FORMAT.search(text[:begin].rstrip()):
            return True
        end = text.find(quote, close, _eol(text, close))
        return end >= 0 and text.startswith((".format(", ".format_map("), end + 1)

    def braced(self, start: int, vs: int, eol: int) -> int | None:
        """A brace-delimited value in a connection string, as ODBC and ADO.NET write it, is a
        literal whole, with semicolons, a doubled closing brace and a line break inside it. It
        counts as one when a semicolon sits next to it, so a lone `password={x}` stays a reference.
        A body that is a plain variable name, with at most two digits at its end, is an
        f-string or format placeholder and
        stays visible, and so is any plain name inside an f-string, a `.format` string or a Rust
        macro, where code replaces it. A one-word value such as `{abcSecret}` elsewhere is not
        hidden unless it has more digits or a semicolon in it. That digit limit is a guess,
        said plainly.
        """
        text, at = self.text, vs + 1
        if text.startswith(
            "{", at
        ):  # a template, `{{ name }}`, is a reference to the end of its braces
            literal = self.doubled(start, vs)
            if literal is not None:
                return literal
            close = text.find("}}", at, eol)
            return None if close < 0 else close + 2
        limit = min(len(text), vs + 600)
        while at < limit and (text[at] != "}" or text.startswith("}}", at)):
            at += 2 if text.startswith("}}", at) else 1
        body = text[vs + 1 : at]
        if at >= limit or not body.strip() or ("{" in body):
            return None
        after = SPACE.match(text, at + 1)
        after = after.end() if after else at + 1
        near = (
            SEMI in body
            or text[after : after + 1] == SEMI
            or text[_line_start(text, start) : start].rstrip().endswith(SEMI)
        )
        if not near or BRACE_NAME.match(body) or (BRACE_PLAIN.match(body) and self.formats(vs, at)):
            return None
        self.add(start, vs, at + 1)
        return at + 1

    def pair(self, found: re.Match) -> int:  # noqa: C901,PLR0911,PLR0912,PLR0915 - one scanner state machine
        """One candidate key and what follows it. Returns where scanning goes on."""
        text, key = self.text, found.group("key")
        kind, at, start = _kind(key), found.end(), found.start()
        quoted_key = spaced = False
        if found.group("q"):
            closing = CLOSE_QUOTE.match(text, at)
            quoted_key = closing is not None
            at = closing.end() if closing else at
        if (
            not quoted_key
            and text[at : at + 1] in ('"', "'")
            and _enclosing(text, found.start("key")) == text[at]
        ):
            quoted_key, at, spaced = (
                True,
                at + 1,
                True,
            )  # the key is a quoted name that holds spaces
        if text.startswith("]", at):
            at += 1
        if not kind:
            return found.end()
        if (
            text[at : at + 1] == ">"
            and text[max(0, start - 1) : start] == "<"
            and kind in ("cred", "authkey")
        ):
            return self.element(start, at + 1)
        eol = _eol(text, at)
        sep, gap = SEP.match(text, at), SPACE.match(text, at)
        if (
            not sep
            and quoted_key
            and (kind in ("authz", "cookie") or text[:start].rstrip().endswith("("))
        ):
            sep = TUPLE_SEP.match(text, at)  # a header or setting written as a pair of strings
        if sep:
            mark, vs, joiner = sep.end("sep"), sep.end(), sep.group("sep")
        elif (found.group("flag") or found.group("inner")) and kind != "authz" and gap:
            if gap.end() >= eol or text.startswith("--", gap.end()):
                return found.end()
            mark, vs, joiner = at, gap.end(), " "
        elif (kind == "authz" and gap and SCHEME_AT.match(text, gap.end(), eol)) or (
            kind == "cred" and gap and gap.end() < eol and self.set_word(start, key)
        ):
            mark, vs, joiner = at, gap.end(), " "
        elif kind == "cred" and gap and (typed := TYPED_GAP.match(text, at, eol)):
            mark, vs, joiner = at, typed.end(), "="
        elif kind == "cred":
            return self.name_value(start, found, at)
        else:
            return found.end()
        if vs < eol and text[vs:eol].rstrip() == "\\":
            vs, eol = self.next_value(eol, False) or (vs, eol)
        elif vs >= eol and kind in ("authz", "cred", "authkey"):
            vs, eol = self.next_value(eol, not (kind == "authz" and joiner == COLON)) or (vs, eol)
        if (
            joiner == COLON
            and kind != "authz"
            and (prop := YAML_PROP.match(text, vs, eol))
            and not TYPES.fullmatch(prop.group(0).strip())
        ):
            vs = prop.end()
        if vs >= eol:
            return self.empty(start, found, kind, mark, joiner, eol)
        enclosing = "" if spaced else _enclosing(text, start if quoted_key else found.start("key"))
        if kind != "authz" and BLOCK_HEAD.match(text, vs, eol):
            end = self.block(start, start, eol, literal=True)
            return found.end() if end is None else end
        if enclosing and text[vs] == enclosing:
            return found.end()
        if text[vs] == "{" and joiner == "=" and (end := self.braced(start, vs, eol)) is not None:
            return end
        if text[vs] in "{[" and not text.startswith(("{{", "[r"), vs):
            end = self.json_scope(start, vs)
            if end is not None:
                return end
        if kind in ("authz", "cookie"):
            return self.header(start, found, kind, vs, eol, enclosing, joiner)
        if text[vs] == "(" and kind != "authz" and (pair := TUPLE.match(text, vs, eol)):
            self.add(start, pair.start(3), pair.end(3))
            return pair.end()
        got = _read(text, vs, eol, enclosing)
        got = self.list_value(got, start, joiner, eol) or (
            self.whole_line(got, start, found, joiner, eol, enclosing) if kind == "cred" else got
        )
        scheme = SCHEME_AT.match(text, got.first, eol)
        if scheme and scheme.group(1).lower() in SCHEMES:
            last = got.last if got.quoted else _read(text, vs, eol, enclosing, line=True).outer_last
            ended = self.payload(start, got.first, last, kind, enclosing)
            if ended is not None:
                return max(ended, found.end())
        word = _word(text, got)
        if word.lower().lstrip("$").replace("-", "_") in (
            low_key := key.lower().rsplit(".", 1)[-1].replace("-", "_"),
            "_".join(low_key.split("_")[-1:]),
        ):
            return max(got.outer_last, found.end())  # `password=password`, the name for its value
        wrapped = None if got.quoted else WRAPPED.match(word)
        fallback_of = SHELL_FALLBACK.match(word)
        if fallback_of and not (
            PLAIN_REFERENCE.match(fallback_of.group(1))
            or QUOTED_REFERENCES.match(fallback_of.group(1))
        ):
            # `${PASSWORD:-hunter2}` names a variable and also holds a literal, which is the secret
            self.add(start, got.first + fallback_of.start(1), got.first + fallback_of.end(1))
        elif wrapped:
            self.add(start, got.first + wrapped.start(2), got.first + wrapped.end(2))
        elif not _not_secret(word, got.quoted, joiner, kind):
            self.value(start, got, quoted_key)
        elif joiner == COLON and not got.quoted and TYPES.fullmatch(word):
            return self.after_type(start, got, eol, enclosing, quoted_key, kind)
        elif not got.quoted and (CALL.match(word) or OBJECT_PATH.match(word)):
            fallback = FALLBACK.search(
                text, vs, min(eol, vs + 300)
            )  # `getenv("X", "literal")` and `x || "literal"`
            if fallback:
                group = 2 if fallback.group(2) else 4
                self.add(start, fallback.start(group), fallback.end(group))
        if not got.quoted and text.startswith(("\\t", "\\\\t"), vs):
            word_at = _past_tabs(
                text, vs, eol, enclosing
            )  # after a leading tab, a spaced key such as `API Key=` may start at the value
            if vs < word_at < got.outer_last:
                return max(word_at, found.end())
        return max(got.outer_last, found.end())

    def element(self, start: int, at: int) -> int:
        """`<password>x</password>`, the text of an element named like a credential."""
        text = self.text
        close = text.find("<", at, _eol(text, at))
        last = _eol(text, at) if close < 0 else close
        word = text[at:last].strip()
        if word and not _not_secret(word, False, "=", "cred"):
            self.add(
                start, at + text[at:last].index(word[0]), at + text[at:last].rindex(word[-1]) + 1
            )
        return last

    def next_value(self, eol: int, need_quote: bool) -> tuple[int, int] | None:
        """Where the value starts on the line after a key that ended its own line, when that line
        is indented under it, or begins with a quote when the key was a quoted one."""
        text = self.text
        at = eol + 1
        stop = _eol(text, at) if at <= len(text) else at
        body = text[at:stop]
        width = len(body) - len(body.lstrip(" \t"))
        if not body.strip() or not (OPEN_QUOTE.match(body, width) if need_quote else width):
            return None
        return at + width, stop

    def list_value(self, got: _Value, start: int, joiner: str, eol: int) -> _Value | None:
        """`Password=correct horse;User Id=sa`, a value in a semicolon list that ends at the next
        semicolon, or at the closing brace when it starts with one."""
        text = self.text
        before = text[max(0, start - 3) : start].rstrip()
        if joiner != "=" or got.quoted or not before.endswith(SEMI):
            return None
        if text[got.first : got.first + 1] == "{":
            close = text.find("}", got.first, eol)
            end = got.last if close < 0 else close + 1
            return _Value(got.first, end, got.first, end, False, False)
        end = text.find(SEMI, got.first, eol)
        end = eol if end < 0 else end
        while end > got.first and text[end - 1] in " \t":
            end -= 1
        return _Value(got.first, end, got.first, end, False, False)

    def whole_line(
        self, got: _Value, start: int, found: re.Match, joiner: str, eol: int, enclosing: str
    ) -> _Value:
        """A YAML value that starts its line holds the rest of it, spaces and all, up to a comment,
        as a passphrase does. A type, or a line that goes on to an equals sign, does not."""
        text = self.text
        line = _line_start(text, start)
        if (
            got.quoted
            or joiner != COLON
            or found.group("flag")
            or found.group("inner")
            or not _starts_line(text, line, start)
        ):
            return got
        if text.startswith(REDACTED, got.first):
            return got
        rest = _read(text, got.first, eol, enclosing, line=True)
        end = rest.last
        comment = text.find(" #", got.first, end)
        if comment >= 0:
            end = comment
        while end > got.first and text[end - 1] in " \t":
            end -= 1
        word = text[got.first : end]
        if TYPES.match(word.split()[0] if word.split() else "") or re.search(r"[ \t]=(?!=)", word):
            return got
        return _Value(got.first, end, got.first, end, False, False)

    def set_word(self, start: int, key: str) -> bool:
        """`ENV PASSWORD x` or `aws configure set aws_secret_access_key x`, a key then its value
        after a space, when the key is spelled like a variable name."""
        line = _line_start(self.text, start)
        return ("_" in key or key.isupper()) and SET_WORD.search(
            self.text, max(line, start - 12), start
        ) is not None

    def after_type(self, start, got, eol, enclosing, quoted_key, kind) -> int:
        """`password: str = "x"`. The type is nothing, and the value after the equals is."""
        typed = AFTER_TYPE.match(self.text, got.outer_last, eol)
        if not typed or typed.end() >= eol:
            return got.outer_last
        after = _read(self.text, typed.end(), eol, enclosing)
        if not _not_secret(_word(self.text, after), after.quoted, "=", kind):
            self.value(start, after, quoted_key)
        return after.outer_last

    def header(self, start, found, kind, vs, eol, enclosing, joiner) -> int:
        """Authorization and Cookie, whose value is a whole line and may be a quoted string."""
        text = self.text
        got = _read(text, vs, eol, enclosing, line=True)
        first, last = got.first, got.last
        lone_scheme = (
            SCHEME_ONLY.fullmatch(text[first:last]) and text[first:last].strip().lower() in SCHEMES
        )
        folded = lone_scheme and self.next_value(eol, False)
        if kind == "authz" and folded:  # the payload on the next line, as a header folds it
            first, last = folded[0], _read(text, folded[0], folded[1], enclosing, line=True).last
            self.add(start, first, last)
            return last
        if kind == "cookie":
            self.cookie(start, first, last, enclosing)
            return found.end()  # the line is read again, for a header or key run on after a cookie
        ended = self.payload(start, first, last, kind, enclosing)
        if ended is not None:
            return max(ended, found.end())
        lone = _read(text, first, last, enclosing)
        word = _word(text, lone)
        if _blob(word, 12) and not _not_secret(word, lone.quoted, joiner, kind):
            self.add(start, lone.outer_first, lone.outer_last)
            return max(lone.outer_last, found.end())  # past the one word, not the line
        return max(
            lone.outer_first, found.end()
        )  # a word left visible may start a key, as in `access key=`

    def empty(
        self, start: int, found: re.Match, kind: str, mark: int, joiner: str, eol: int
    ) -> int:
        """A key with nothing after it. Under it may sit a YAML block of values. Otherwise it
        gets the marker, so folding the next line onto it never makes that line's first word
        look like its value."""
        if CODE_LINE.match(self.text, _line_start(self.text, start)) or CONTROL.search(
            self.text, max(0, found.start() - 24), found.start()
        ):
            return eol  # `if password:` asks about a name, it gives no value
        folded = self.next_value(eol, False)
        if folded and self.text.startswith(REDACTED, folded[0]):
            return eol  # its value is on the next line, already hidden
        if joiner == COLON and kind in ("cred", "authkey"):
            end = self.block(start, found.start(), eol)
            if end is not None:
                return end
        if kind in ("cred", "authkey"):
            self.add(start, mark, eol, real=False)
        return eol

    def name_value(self, start: int, found: re.Match, at: int) -> int:
        """`name: DB_PASSWORD` then `value: x`, the shape of a container's environment list."""
        text = self.text
        line = _line_start(text, start)
        if not NAME_BEFORE.search(text, max(line, start - 40), start):
            return found.end()
        after = VALUE_NEXT.match(text, at, min(len(text), at + 200))
        if not after:
            return found.end()
        got = _read(text, after.end(), _eol(text, after.end()), _enclosing(text, start))
        if not _not_secret(_word(text, got), got.quoted, "=", "cred"):
            self.value(start, got, True)
        return got.outer_last


def _urls(scan: _Scan) -> None:
    for found in URL_PASSWORD.finditer(scan.text):
        group = 2 if found.group(2) else 4 if found.group(4) else 6
        if group == 6 and not any(char.isdigit() for char in found.group(6)):
            continue  # a long user name, not a token
        scan.add(found.start(), found.start(group), found.end(group))


def _bearers(scan: _Scan) -> None:
    text = scan.text
    for found in BEARER_WORD.finditer(text):
        enclosing = _enclosing(text, found.start())
        if enclosing and text[found.end() : found.end() + 1] == enclosing:
            continue  # `'Bearer '`, the scheme word in a string
        got = _read(text, found.end(), _eol(text, found.end()), enclosing)
        word = _word(text, got)
        if not any(char.isalnum() for char in word):
            continue
        if got.quoted and not got.pure:  # a quote that never closes is code, not a credential
            continue
        if _not_secret(word, got.quoted, " ", "cred") or word.lower() in AFTER_BEARER:
            continue
        if word.lower().startswith(("realm=", "error=", "scope=", "charset=")):
            continue  # a challenge from a server, not a credential
        if got.quoted or _blob(word):
            scan.value(found.start(), got, False)


def _user_flags(scan: _Scan) -> None:
    text = scan.text
    for found in USER_FLAG.finditer(text):
        eol = _eol(text, found.end())
        line = _command_line(text, found.start())
        if found.group("flag") == "-u" and not re.search(r"curl|https?://", line):
            continue
        got = _read(text, found.end(), eol, _enclosing(text, found.start()))
        user, colon, password = _word(text, got).partition(COLON)
        if (
            colon
            and not (user.isdigit() and password.isdigit())
            and not _not_secret(password, got.quoted, " ", "cred")
        ):
            scan.add(found.start(), got.first + len(user) + 1, got.last)


def _query_keys(scan: _Scan) -> None:
    """`?key=x`, `&sig=x` and `&code=x`, names that mean a secret only inside a query string."""
    text = scan.text
    for found in QUERY_KEY.finditer(text):
        got = _read(text, found.end(), _eol(text, found.end()), _enclosing(text, found.start()))
        if not _not_secret(_word(text, got), got.quoted, "=", "cred"):
            scan.value(found.start(), got, False)


def _command_flags(scan: _Scan) -> None:
    """Flags that carry a password in one command and mean something else in another, and the
    here-string of `gh auth login --with-token`."""
    text = scan.text
    for flag, command in (("-p", DOCKER_LOGIN), ("-a", re.compile(r"redis-cli")), ("--pass", None)):
        for found in re.finditer(rf"(?<![\w-]){flag}(?:[ \t]+|=)(?=[^\s-])", text):
            eol = _eol(text, found.end())
            line = _command_line(text, found.start())
            if command is None or command.search(line):
                got = _read(text, found.end(), eol, _enclosing(text, found.start()))
                scan.flag_value(found.start(), got)
    for found in GLUED_USER.finditer(text):
        eol = _eol(text, found.end())
        if re.search(r"curl", _command_line(text, found.start())):
            got = _read(text, found.end(), eol, _enclosing(text, found.start()))
            user, colon, password = _word(text, got).partition(COLON)
            if colon and not _not_secret(password, got.quoted, " ", "cred"):
                scan.add(found.start(), got.first + len(user) + 1, got.last)
    for found in CURL_COOKIE.finditer(text):
        if re.search(r"curl", _command_line(text, found.start())):
            got = _read(text, found.end(), _eol(text, found.end()), _enclosing(text, found.start()))
            scan.cookie(found.start(), got.first, got.last, _enclosing(text, found.start()))
    for found in HERE_STRING.finditer(text):
        got = _read(text, found.end(), _eol(text, found.end()), "")
        if not _not_secret(_word(text, got), got.quoted, " ", "cred"):
            scan.value(found.start(), got, False)


def _sshpass(scan: _Scan) -> None:
    """`sshpass -p SECRET ssh host`. Only the options of sshpass itself are read, up to the
    command it runs, so the `-p 22` of the ssh after it is a port and stays."""
    text = scan.text
    for found in SSHPASS.finditer(text):
        eol, at = _eol(text, found.end()), found.end()
        enclosing = _enclosing(text, found.start())
        while True:
            gap = SPACE.match(text, at)
            at = gap.end() if gap else at
            if text.startswith("\\\n", at):  # a command continued on the next line
                at = SPACE.match(text, at + 2).end() if SPACE.match(text, at + 2) else at + 2
                eol = _eol(text, at)
            if at + 1 >= eol or text[at] != "-" or text[at + 1] not in "pfdPevVh":
                break
            at += 1
            while at < eol and text[at] in "pfdPevVh":  # grouped, as in `-vp SECRET`
                flag, at = text[at], at + 1
                if flag in "pfdP":
                    break
            else:
                continue
            if flag not in "pfdP":
                continue
            gap = SPACE.match(text, at)
            at = gap.end() if gap else at
            while text.startswith("\\\n", at):  # the value on the next line
                gap = SPACE.match(text, at + 2)
                at = gap.end() if gap else at + 2
                eol = _eol(text, at)
            if at >= eol:
                break
            got = _read(text, at, eol, enclosing)
            if flag == "p":
                scan.flag_value(found.start(), got)
            at = max(got.outer_last, at + 1)


def _mysql_flags(scan: _Scan) -> None:
    """`mysql -pSECRET`, the password glued to the flag."""
    text = scan.text
    for found in MYSQL_FLAG.finditer(text):
        eol = _eol(text, found.end())
        line = _command_line(text, found.start())
        if re.search(r"(?i)\b(?:mysql|mysqldump|mysqladmin|mariadb)\b", line):
            got = _read(text, found.end(), eol, _enclosing(text, found.start()))
            if not _not_secret(_word(text, got), got.quoted, " ", "cred"):
                scan.add(found.start(), got.outer_first, got.outer_last)


def _quick(text: str) -> bool:
    low = text.lower()
    return any(word in low for word in TRIGGERS)


def _scan(text: str) -> list[_Edit]:
    """Every value to hide in the text, as spans that do not overlap. A password in a URL is
    taken first, so a key that names the URL never hides its host with it."""
    scan, low = _Scan(text), text.lower()
    has = lambda *words: any(word in low for word in words)  # noqa: E731
    if has(COLON + "//", "@tcp(", "@unix("):
        _urls(scan)
    urls, scan.edits, at = scan.edits, [], 0
    keyish = has(*KEYISH)
    while keyish:
        found = CANDIDATE.search(text, at)
        if not found:
            break
        at = max(scan.pair(found), found.end())
    if "bearer" in low:
        _bearers(scan)
    if has("-u", "--user", "--proxy-user"):
        _user_flags(scan)
    if "-p" in low:
        _mysql_flags(scan)
    if "sshpass" in low:
        _sshpass(scan)
    if has("-p", "-a", "-u", "--pass", "-b", "--with-"):
        _command_flags(scan)
    if has("?", "&"):
        _query_keys(scan)
    taken, last = [], -1
    for edit in sorted(urls + scan.edits, key=lambda one: (one.first, -one.last)):
        if edit.first >= last:
            taken.append(edit)
            last = edit.last
    return taken


class _Hit:
    """What `SECRET.search` returns, enough of a match for the callers that test it."""

    def __init__(self, first: int, last: int, text: str):
        self._span, self._text = (first, last), text

    def span(self) -> tuple[int, int]:
        return self._span

    def start(self) -> int:
        return self._span[0]

    def end(self) -> int:
        return self._span[1]

    def group(self, _: int = 0) -> str:
        return self._text[self._span[0] : self._span[1]]

    def __bool__(self) -> bool:
        return True


class _Detector:
    """`SECRET` and `CREDENTIAL`, with the `search` and `sub` the one big pattern gave them."""

    def search(self, text: str):
        shape = SHAPE.search(text)
        real = [one for one in _spans(text) if one.real]
        if shape and (not real or shape.start() <= real[0].start):
            return shape
        return _Hit(real[0].start, real[0].last, text) if real else None

    def sub(self, replacement: str, text: str) -> str:
        text = SHAPE.sub(replacement, text)
        spans: list[list[int]] = []
        for edit in (one for one in _spans(text) if one.real):
            if spans and edit.start <= spans[-1][1]:  # keys that share a start go in one piece
                spans[-1][1] = max(spans[-1][1], edit.last)
            else:
                spans.append([edit.start, edit.last])
        return _apply(text, spans, replacement)


SECRET = _Detector()
CREDENTIAL = SECRET  # the name callers imported before the filters were one


def _spans(text: str) -> list[_Edit]:
    return _scan(text) if _quick(text) else []


def _apply(text: str, spans, replacement: str) -> str:
    """The text with each span, in order and apart, replaced, built in one pass."""
    pieces, at = [], 0
    for first, last in spans:
        pieces += [text[at:first], replacement]
        at = last
    pieces.append(text[at:])
    return "".join(pieces)


def has_secret(text: str) -> bool:
    return SHAPE.search(text) is not None or any(one.real for one in _spans(text))


def hide_secret(text: str) -> str:
    """The text, or the marker in its place when it holds a secret."""
    return REDACTED if has_secret(text) else text


def mask_shapes(text: str) -> str:
    """Only the token shapes masked, which need nothing around them, for the last pass over a
    whole screen whose lines were already folded and wrapped."""
    return SHAPE.sub(REDACTED, text) if SHAPE.search(text) else text


def mask(text: str) -> str:
    """Each secret value replaced by the marker with its key word kept, so `password=x` reads
    `password=[redacted]`. Masking twice changes nothing."""
    text = SHAPE.sub(REDACTED, text) if SHAPE.search(text) else text
    edits = _spans(text)
    return _apply(text, [(edit.first, edit.last) for edit in edits], REDACTED) if edits else text
