"""Literal command operands. This parser never evaluates shell syntax."""

import os
import re

# A token is wholly quoted or wholly unquoted. Mixed quoting and escapes are uncertain.
TOKEN = re.compile(r"""\s*(?:"([^"']*)"|'([^'"]*)'|([^\s'"&]+))""")
UNSAFE = re.compile(r"[#$`~*?\[\]{}<>;|()\\\n\r\x00]")
FLAGS = {
    "cat": {"-n", "-b", "-s", "-v", "-E", "-T", "-A"},
    "head": {"-q", "-v"},
    "tail": {"-q", "-v"},
    "ls": {"-a", "-l", "-h", "-d", "-R", "-la", "-al", "-lah"},
    "rg": {"--hidden", "-n", "-l", "-i", "-F", "-S", "-s", "--files"},
    "sed": {"-n"},
    "cp": {"-r", "-R", "-f", "-p", "-v", "-a"},
    "mv": {"-f", "-n", "-v"},
    "rm": {"-f", "-r", "-R", "-v", "-rf", "-fr"},
}


def absolute(path, cwd: str) -> str:
    """Resolve only a recorded literal path, never against the process directory."""
    if not isinstance(path, str) or not path or "\0" in path:
        return ""
    if os.path.isabs(path):
        return path
    return os.path.join(cwd, path) if cwd and os.path.isabs(cwd) else ""


def tokens(command: str) -> list[str] | None:
    result = []
    offset = 0
    while offset < len(command.rstrip()):
        match = TOKEN.match(command, offset)
        if not match:
            return None
        result.append(next(value for value in match.groups() if value is not None))
        offset = match.end()
        if offset < len(command) and not command[offset].isspace():
            return None
    return result


def operands(words: list[str]) -> list[tuple[str, str]] | None:
    """The deliberately small option grammar for each supported command."""
    command, *args = words
    if command in ("cd", "git", "codex"):
        return directory_operand(command, args)
    if command not in FLAGS:
        return None
    index = options_end(command, args)
    if index is None:
        return None
    paths = args[index:]
    if command == "sed" or (command == "rg" and "--files" not in args[:index]):
        if not paths:
            return None
        paths = paths[1:]  # a script or pattern is never a path
    if any(path.startswith("-") for path in paths) or (command in ("cp", "mv") and len(paths) < 2):
        return None
    return [("command_path", path) for path in paths]


def directory_operand(command: str, args: list[str]) -> list[tuple[str, str]] | None:
    if command == "cd":
        return [("command_cwd", args[0])] if len(args) == 1 else None
    prefix = 1 if command == "git" else 2
    expected = ["-C"] if command == "git" else ["exec", "-C"]
    if args[:prefix] != expected or len(args) <= prefix or "-C" in args[prefix + 1 :]:
        return None
    return [("command_cwd", args[prefix])]


def options_end(command: str, args: list[str]) -> int | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        option = args[index]
        index += 1
        if option == "--":
            break
        if command in ("head", "tail") and option in ("-n", "-c"):
            if index == len(args) or not args[index].isdigit():
                return None
            index += 1
        elif option not in FLAGS[command]:
            return None
    return index


def parse(command, cwd: str) -> tuple[list[tuple[str, str]], int]:
    """Return absolute operands and a transient uncertainty count, without keeping text."""
    if not isinstance(command, str) or not command or UNSAFE.search(command):
        return [], 1
    found = []
    for part in command.split("&&"):
        words = tokens(part)
        if not words:
            return [], 1
        parsed = operands(words)
        if parsed is None:
            return [], 1
        for kind, operand in parsed:
            path = absolute(operand, cwd)
            if not path:
                return [], 1
            found.append((kind, path))
        if words[0] == "cd":
            cwd = found[-1][1]
    return found, 0
