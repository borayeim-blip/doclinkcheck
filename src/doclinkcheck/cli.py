"""Bounded, offline Markdown relative-link validation."""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import string
import sys
import unicodedata
from urllib.parse import unquote

from . import __version__

EXCLUDED = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".pytest_cache", "build", "dist"}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_FILES = 5000
MAX_ENTRIES = 100_000
MAX_LINKS = 100_000
MAX_LINE_CHARS = 8192
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
DEFINITION = re.compile(r"^ {0,3}\[(?:\\.|[^\]\\])+\]:[ \t]*")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
BAD_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
PUNCT = frozenset(string.punctuation)


class CheckError(Exception):
    """Bounded operational failure with a safe generic diagnostic."""


@dataclass(frozen=True)
class Link:
    line: int
    target: str


def escaped_at(text: str, index: int) -> bool:
    count = 0
    while index > 0 and text[index - 1] == "\\":
        count += 1
        index -= 1
    return count % 2 == 1


def unescape(text: str) -> str:
    return re.sub(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])", r"\1", text)


def mask_spans(text: str) -> str:
    # Mask matched single-line inline code spans. Unmatched runs are literal.
    runs = list(re.finditer(r"`+", text))
    next_same: dict[int, int] = {}
    pairs: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        length = len(runs[i].group())
        if length in next_same:
            pairs[i] = next_same[length]
        next_same[length] = i
    result = list(text)
    i = 0
    while i < len(runs):
        run = runs[i]
        peer = pairs.get(i)
        if peer is not None and not escaped_at(text, run.start()):
            start, end = run.start(), runs[peer].end()
            result[start:end] = " " * (end - start)
            i = peer + 1
        else:
            i += 1
    return "".join(result)


def destination(text: str, start: int, *, inline: bool) -> tuple[str, int] | None:
    """Parse a single-line CommonMark-like destination and optional title."""
    i = start
    length = len(text)
    while i < length and text[i] in " \t":
        i += 1
    if i >= length:
        return None
    if text[i] == "<":
        i += 1
        begin = i
        while i < length and (text[i] != ">" or escaped_at(text, i)):
            if text[i] == "<" and not escaped_at(text, i):
                return None
            i += 1
        if i >= length:
            return None
        raw = text[begin:i]
        i += 1
    else:
        begin = i
        balance = 0
        while i < length:
            ch = text[i]
            if ch == "\\" and i + 1 < length and text[i + 1] in PUNCT:
                i += 2
                continue
            if ch in " \t":
                break
            if ch == "(":
                balance += 1
                if balance > 32:
                    return None
            elif ch == ")":
                if not balance:
                    break
                balance -= 1
            i += 1
        if balance:
            return None
        raw = text[begin:i]
    had_space = i < length and text[i] in " \t"
    while i < length and text[i] in " \t":
        i += 1
    if had_space and i < length and text[i] in "\"'(":
        # optional title, separated from the destination by whitespace
        end_char = ")" if text[i] == "(" else text[i]
        i += 1
        while i < length and (text[i] != end_char or escaped_at(text, i)):
            i += 1
        if i >= length:
            return None
        i += 1
        while i < length and text[i] in " \t":
            i += 1
    if inline:
        if i >= length or text[i] != ")":
            return None
        i += 1
    elif i != length:
        return None
    return unescape(raw), i


def extract_links(markdown: str):
    fence_char = ""
    fence_length = 0
    in_comment = False
    for number, original in enumerate(markdown.splitlines(), 1):
        if len(original) > MAX_LINE_CHARS:
            raise CheckError("Markdown line length limit exceeded")
        marker = FENCE.match(original)
        if fence_char:
            if marker and marker[1][0] == fence_char and len(marker[1]) >= fence_length and not marker[2].strip():
                fence_char = ""
            continue
        if not in_comment and marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence_char, fence_length = marker[1][0], len(marker[1])
            continue
        # Standalone indented code blocks are not scanned.
        if not in_comment and (original.startswith("    ") or original.startswith("\t")):
            continue
        # Mask inline code and HTML comments while preserving character offsets.
        text = mask_spans(original) if not in_comment else original
        visible = list(text)
        cursor = 0
        while cursor < len(text):
            if in_comment:
                end = text.find("-->", cursor)
                if end < 0:
                    visible[cursor:] = " " * (len(text) - cursor)
                    break
                visible[cursor:end + 3] = " " * (end + 3 - cursor)
                cursor = end + 3
                in_comment = False
            else:
                start = text.find("<!--", cursor)
                if start < 0:
                    break
                cursor = start
                in_comment = True
        text = "".join(visible)
        definition = DEFINITION.match(text)
        if definition:
            parsed = destination(original, definition.end(), inline=False)
            if parsed:
                yield Link(number, parsed[0])
            continue
        brackets = 0
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "\\" and i + 1 < len(text) and text[i + 1] in PUNCT:
                i += 2
                continue
            if ch == "[":
                brackets += 1
            elif ch == "]" and brackets:
                brackets -= 1
                if i + 1 < len(text) and text[i + 1] == "(":
                    parsed = destination(original, i + 2, inline=True)
                    if parsed:
                        yield Link(number, parsed[0])
                        i = parsed[1]
                        continue
            i += 1


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def root_path(raw: str) -> Path:
    if raw.startswith(("//", "\\\\")):
        raise CheckError("Network-style root paths are not supported")
    path = Path(raw).absolute()
    try:
        info = path.lstat()
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise CheckError("Root must be a regular directory, not a link")
        return path.resolve(strict=True)
    except OSError:
        raise CheckError("Root directory is unreadable or does not exist") from None


def path_parts(relative: PurePosixPath, target: str) -> tuple[list[str] | None, str | None]:
    if not target or target.startswith("#") or target.startswith("?"):
        return None, None
    if WINDOWS_DRIVE.match(target) or target.startswith("\\") or target.lower().startswith("file:"):
        return None, "unsafe_path"
    if target.startswith("//") or SCHEME.match(target):
        return None, None  # remote URLs and URI schemes never contacted
    raw = re.split(r"[?#]", target, maxsplit=1)[0]
    if BAD_PERCENT.search(raw):
        return None, "invalid_encoding"
    try:
        decoded = unquote(raw, encoding="utf-8", errors="strict")
    except UnicodeError:
        return None, "invalid_encoding"
    if not decoded:
        return None, None
    if decoded.startswith(("/", "\\")) or "\\" in decoded or WINDOWS_DRIVE.match(decoded) or ":" in decoded or any(unicodedata.category(ch).startswith("C") for ch in decoded):
        return None, "unsafe_path"
    parts = list(relative.parent.parts)
    for part in decoded.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None, "outside_root"
            parts.pop()
        else:
            # Windows strips certain trailing dots/spaces and recognizes device
            # aliases, even with extensions; reject ambiguous names everywhere.
            if part.endswith((" ", ".")) or part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
                return None, "unsafe_path"
            parts.append(part)
    return parts, None


def check_path(root: Path, parts: list[str]) -> str | None:
    candidate = root
    try:
        for index, part in enumerate(parts):
            candidate = candidate / part
            info = candidate.lstat()
            if is_link(info):
                return "link_not_followed"
            if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                return "missing"
            if index == len(parts) - 1 and not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                return "unsupported_target"
        return None
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    except OSError:
        return "unreadable_target"


def discover(root: Path):
    stack = [root]
    entries = 0
    while stack:
        directory = stack.pop()
        try:
            if is_link(directory.lstat()):
                raise CheckError("Directory link encountered during scan")
            with os.scandir(directory) as scan:
                items = []
                for item in scan:
                    entries += 1
                    if entries > MAX_ENTRIES:
                        raise CheckError("Directory entry limit exceeded")
                    if item.name.startswith(".") or item.name.casefold() in EXCLUDED:
                        continue
                    info = item.stat(follow_symlinks=False)
                    if is_link(info):
                        continue
                    if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and Path(item.name).suffix.casefold() in (".md", ".markdown")):
                        items.append((item.name, stat.S_ISDIR(info.st_mode)))
            for name, is_dir in sorted(items, key=lambda item: (item[0].casefold(), item[0]), reverse=True):
                path = directory / name
                if is_dir:
                    stack.append(path)
                else:
                    yield path
        except OSError:
            raise CheckError("Could not enumerate a directory") from None


def read_doc(root: Path, relative: PurePosixPath) -> bytes:
    if check_path(root, list(relative.parts)) is not None:
        raise CheckError("Markdown file changed or cannot be read safely")
    path = root.joinpath(*relative.parts)
    try:
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in relative.parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                ffd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
                try:
                    if not stat.S_ISREG(os.fstat(ffd).st_mode):
                        raise CheckError("Markdown source is no longer a regular file")
                    with os.fdopen(ffd, "rb", closefd=False) as stream:
                        return stream.read(MAX_FILE_BYTES + 1)
                finally:
                    os.close(ffd)
            finally:
                os.close(fd)
        if not stat.S_ISREG(path.lstat().st_mode) or is_link(path.lstat()):
            raise CheckError("Markdown source is no longer a regular file")
        with open(path, "rb") as stream:
            return stream.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise CheckError("Could not read Markdown file") from None


def check(root: Path) -> dict:
    documents = sorted(discover(root), key=lambda p: (p.relative_to(root).as_posix().casefold(), p.relative_to(root).as_posix()))
    if len(documents) > MAX_FILES:
        raise CheckError("Markdown document limit exceeded")
    failures = []
    links = checked = skipped = total = 0
    for path in documents:
        relative = PurePosixPath(path.relative_to(root).as_posix())
        data = read_doc(root, relative)
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise CheckError("Markdown input size limit exceeded")
        try:
            markdown = data.decode("utf-8-sig")
        except UnicodeError:
            raise CheckError("Markdown source is not UTF-8") from None
        for link in extract_links(markdown):
            links += 1
            if links > MAX_LINKS:
                raise CheckError("Markdown link limit exceeded")
            parts, reason = path_parts(relative, link.target)
            if parts is None and reason is None:
                skipped += 1
                continue
            checked += 1
            if reason is None:
                reason = check_path(root, parts or [])
            if reason:
                item = {"document": relative.as_posix(), "line": link.line, "reason": reason}
                # For unsafe or outside-root destinations don't echo arbitrary
                # path strings, which may contain sensitive absolute locations.
                if parts is not None:
                    item["target"] = "/".join(parts) or "."
                failures.append(item)
    return {"format": "doclinkcheck/v1", "documents": len(documents), "links": links, "checked": checked, "skipped": skipped, "broken": len(failures), "failures": failures}


def text_report(report: dict) -> str:
    lines = []
    for item in report["failures"]:
        doc = json.dumps(item["document"], ensure_ascii=True)
        target = f" -> {json.dumps(item['target'], ensure_ascii=True)}" if "target" in item else ""
        lines.append(f"{doc}:{item['line']}: {item['reason']}{target}")
    lines.append(f"Documents: {report['documents']} | Checked: {report['checked']} | Skipped: {report['skipped']} | Broken: {report['broken']}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check local Markdown relative links without networking.")
    parser.add_argument("root", nargs="?", default=".", help="Documentation or repository directory")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("-o", "--output", default="-", help="Create an output file without overwriting (default stdout)")
    args = parser.parse_args(argv)
    try:
        result = check(root_path(args.root))
        content = json.dumps(result, ensure_ascii=True, indent=2) + "\n" if args.format == "json" else text_report(result)
        if args.output == "-":
            sys.stdout.write(content)
        else:
            with open(args.output, "x", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
        return 1 if result["broken"] else 0
    except CheckError as exc:
        print(f"doclinkcheck: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print("doclinkcheck: filesystem or output error", file=sys.stderr)
        return 2
