#!/usr/bin/env python3
"""Validate repository skill resources and optionally build a clean portable ZIP."""
import argparse
import ast
import hashlib
import json
import os
import posixpath
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
RESOURCE_DIRS = ("references", "scripts", "assets")
# Publish boundary: only known text/asset types are packaged. Anything else inside a
# resource directory is a hard error instead of a silent drop, so a stray log, cache,
# archive or editor backup cannot ride along and cannot be forgotten quietly either.
PUBLISH_SUFFIXES = {".md", ".py", ".mjs", ".js", ".json", ".yaml", ".yml", ".txt",
                    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico"}
BLOCKED_DIRS = {"__pycache__", "node_modules", "dist", "packages", ".git", ".venv",
                ".pytest_cache", ".ruff_cache"}
BLOCKED_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".temp", ".bak", ".swp", ".swo",
                    ".zip", ".tar", ".gz", ".map", ".cache", ".sqlite", ".db", ".env"}
TEXT_SUFFIXES = {".md", ".py", ".json", ".yaml", ".yml", ".txt", ".js", ".mjs", ".svg"}
# Contract anchors: the load-bearing rules a later edit must not silently drop.
# A missing anchor fails validation: a skill that silently lost a hard rule is not
# shippable, so this gates the exit code instead of only weakening a quality report.
CONTRACT_ANCHORS = {
    "SKILL.md": (r"^## 主对话边界", r"^## 交工标准", r"check-plan\.mjs", r"禁止调用\*\*任何团队",
                 r"^### 宿主每轮动作硬规则", r"^\*\*领导层执行白名单\*\*",
                 r"每任务修复预算通常取 3 次", r"^\*\*指令优先级\*\*",
                 r"^\*\*上下文隔离\*\*", r"执行期静默（P0）"),
    "references/workflow.md": (r"^## 子智能体任务下发契约", r"^## 子智能体任务交付契约",
                               r"下发块用下方 12 项", r"运行模式：按宿主能力选择",
                               r"review-material\.mjs", r"^- 执行期静默：随块告知子智能体",
                               r"执行期间保持静默"),
    "references/plan-contract.md": (r"^## 账本落盘硬门禁", r"从文件开头 40 行内开始",
                                    r"起始行起的 15 行内（含起始行）齐备", r"context_id",
                                    r"^## 写入权限（三类）", r"^## 评审材料与基线"),
    "references/continuation.md": (r"对账本身保持极简",),
}


_REPRO_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)

def _is_reparse_or_symlink(path):
    """True for a symbolic link or Windows junction/reparse point, EXISTING or
    dangling (lstat does not follow). stat.S_ISLNK covers POSIX symlinks and
    Windows symlinks; the 0x200 reparse attribute and os.readlink cover Windows
    junctions, which on some hosts report neither S_ISLNK nor the reparse attribute
    but do return their reparse target via readlink. An ordinary dir or file passes
    every check and returns False."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_file_attributes", 0) & 0x200:
        return True
    try:
        os.readlink(str(path))
    except OSError:
        return False
    return True


def _collect(directory, result, rejected, broken, dir_links):
    """Explicit layer-by-layer walk of one resource dir. A directory link (a symbolic
    link or Windows junction, existing or dangling) is refused BEFORE descending, so
    the walk never follows it; only a confirmed REAL directory is pruned and entered.
    An existing ordinary file link (to a real file) keeps the current file-link
    policy and is packaged like any other allowlisted file."""
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        rel = path.relative_to(ROOT).as_posix()
        link = _is_reparse_or_symlink(path)
        if link and (path.is_dir() or not path.exists()):
            # A directory link: an existing dir target is refused as a directory link;
            # a dangling link, whose target is gone and whose type is indeterminate,
            # is refused as broken either way so it is never silently dropped.
            if path.is_dir():
                dir_links.append(rel)
            else:
                broken.append(rel)
            continue
        if path.is_dir():
            # A confirmed REAL directory (a link was refused above). Prune an
            # explicitly-blocked cache dir only when it is real, then descend.
            parts = path.relative_to(ROOT).parts
            if any(part.lower() in BLOCKED_DIRS for part in parts):
                continue
            _collect(path, result, rejected, broken, dir_links)
            continue
        if not path.is_file():
            # A dangling file link or an entry that cannot be stat-ed: refused, never
            # silently dropped (it contradicts the hidden-file rule just like a link).
            broken.append(rel)
            continue
        # An ordinary file, or an existing file symlink (the allowed file-link
        # policy): apply the same name/suffix boundary. Directory names compare
        # case-insensitively; the filename itself is never a blocked directory.
        parts = path.relative_to(ROOT).parts
        if any(part.lower() in BLOCKED_DIRS for part in parts[:-1]):
            continue
        if any(part.startswith(".") for part in parts):
            rejected.append(rel)
            continue
        suffix = path.suffix.lower()
        if suffix in BLOCKED_SUFFIXES or suffix not in PUBLISH_SUFFIXES:
            rejected.append(rel)
            continue
        result.append(path)


def resources():
    """Publishable resources: SKILL.md plus allowlisted files under the resource dirs.

    The boundary is name/suffix based. It keeps logs, caches, temp files and archives
    out, but it cannot recognise every credential or diagnostic blob; the manual diff
    review in README/AGENTS still applies.
    """
    result = [ROOT / "SKILL.md"]
    rejected = []
    broken = []
    dir_links = []
    for name in RESOURCE_DIRS:
        directory = ROOT / name
        # A top-level resource dir that is a link/junction (an existing junction, or a
        # DANGLING one whose is_dir() is False) is refused outright: never followed,
        # never silently dropped. Only a confirmed REAL directory is walked; a
        # genuinely absent resource dir keeps the original silent skip.
        if _is_reparse_or_symlink(directory):
            (dir_links if directory.is_dir() else broken).append(name)
            continue
        if not directory.is_dir():
            continue
        _collect(directory, result, rejected, broken, dir_links)
    if dir_links:
        raise ValueError(
            "Refusing to package directory links (a symbolic link or junction is never "
            "followed): " + ", ".join(sorted(dir_links)))
    if broken:
        raise ValueError(
            "Refusing to package dangling or unreadable resource links (never silently "
            "skipped): " + ", ".join(sorted(broken)))
    if rejected:
        raise ValueError(
            "Refusing to package non-publishable files (logs, caches, temp files, archives "
            "and unknown types are never resources): " + ", ".join(sorted(rejected)))
    return sorted(result, key=lambda p: p.relative_to(ROOT).as_posix())


def contract_gaps():
    """Anchors (multiline regex, heading-anchored where it matters) gone from source.

    Substring presence was too weak: moving a rule elsewhere kept the gate green.
    Any gap (missing anchor, missing file, or an invalid anchor regex) now blocks the
    gate: main() exits 1, so a silently dropped hard rule cannot leave the check green."""
    gaps = []
    for name, anchors in CONTRACT_ANCHORS.items():
        path = ROOT / name
        source = path.read_text(encoding="utf-8") if path.is_file() else ""
        for anchor in anchors:
            try:
                present = re.search(anchor, source, re.M)
            except re.error as error:
                gaps.append(f"{name} 锚点正则无效「{anchor}」: {error}")
                continue
            if not present:
                gaps.append(name + ' 缺少锚点「' + anchor + '」')
    return gaps


def version_drift():
    """SKILL.md / CHANGELOG.md / README.md must advertise the same version.

    Drift is reported as WEAK, never as a non-zero exit: the gate exists to flag
    the mismatch, and a missing changelog line should not break local checks."""
    issues = []
    manifest = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    front = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", manifest, re.S)
    try:
        data = parse_frontmatter(front[1]) if front else {}
    except ValueError as error:
        return ["SKILL.md frontmatter invalid: " + str(error)]
    metadata = data.get("metadata")
    version = metadata.get("version") if isinstance(metadata, dict) else None
    if not isinstance(version, str):
        return ["SKILL.md version missing"]
    changelog = ROOT / "CHANGELOG.md"
    if changelog.is_file():
        heading = re.search(r"^## (\d+\.\d+\.\d+)", changelog.read_text(encoding="utf-8"), re.M)
        if not heading:
            issues.append("CHANGELOG.md 缺少 `## x.y.z` 版本标题")
        elif heading[1] != version:
            issues.append(f"CHANGELOG.md 顶部为 {heading[1]}，SKILL.md 为 {version}")
    else:
        issues.append("CHANGELOG.md 缺失")
    readme = ROOT / "README.md"
    if readme.is_file():
        # Every "current version" line is checked, not just the first one: a second
        # stale mention (install table, release note) is drift the gate must see.
        advertised = []
        for line in readme.read_text(encoding="utf-8").splitlines():
            # "当前…" and "最新…" both advertise the shipped version; a bare 最新 mention
            # used to slip past the gate because only 当前 was recognised.
            if not re.search(r"(?:当前|最新)(?:正式版|版本|发布版|发布版本)", line):
                continue
            # Only the first version on an advertised line is the claim. Later versions on
            # the same line are release history and must not read as drift.
            found = re.search(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])", line)
            if found:
                advertised.append(found[1])
        if not advertised:
            issues.append("README.md 未写出当前版本号")
        for found in sorted(set(advertised)):
            if found != version:
                issues.append(f"README.md 写作 {found}，SKILL.md 为 {version}")
    else:
        issues.append("README.md 缺失")
    return issues


def skill_quality(manifest):
    """Lightweight, non-blocking quality read (completeness/examples/conciseness/
    crossPlatform/license/contracts/versions). Mirrors a _scores.json style report
    without the A/B impact harness: it only reports, never gates the exit code."""
    # splitlines counts real lines: a trailing newline is not a phantom extra line.
    lines = len(manifest.splitlines())
    examples = len(re.findall(r"(?m)^[~`]{3,}", manifest)) // 2
    desc = re.search(r"^description:\s*(.+)$", manifest, re.M)
    desc_chars = len(desc[1]) if desc else 0
    dims, issues = {}, []
    dims["completeness"] = "PASS" if lines >= 40 else "WEAK"
    if dims["completeness"] == "WEAK":
        issues.append({"severity": "MEDIUM", "category": "completeness",
                       "detail": f"SKILL.md only {lines} lines; expected a full flow"})
    dims["examples"] = "PASS" if examples >= 1 else "WEAK"
    if dims["examples"] == "WEAK":
        issues.append({"severity": "MEDIUM", "category": "examples",
                       "detail": "no fenced example block found in SKILL.md"})
    if desc_chars == 0:
        dims["conciseness"] = "WEAK"
        issues.append({"severity": "HIGH", "category": "conciseness",
                      "detail": "frontmatter description missing"})
    elif desc_chars > 200:
        dims["conciseness"] = "WEAK"
        issues.append({"severity": "LOW", "category": "conciseness",
                       "detail": f"description is {desc_chars} chars; keep it scannable (<200)"})
    else:
        dims["conciseness"] = "PASS"
    dims["crossPlatform"] = "PASS" if re.search(r"(?m)^compatibility:", manifest) else "WEAK"
    dims["license"] = "PASS" if re.search(r"(?m)^license:", manifest) else "WEAK"
    gaps = contract_gaps()
    dims["contracts"] = "PASS" if not gaps else "WEAK"
    if gaps:
        issues.append({"severity": "HIGH", "category": "contracts",
                       "detail": "; ".join(gaps)})
    drift = version_drift()
    dims["versions"] = "PASS" if not drift else "WEAK"
    if drift:
        issues.append({"severity": "MEDIUM", "category": "versions",
                       "detail": "; ".join(drift)})
    weak = [k for k, v in dims.items() if v == "WEAK"]
    verdict = "PASS" if not weak else f"{len(weak)} WEAK dimension(s)"
    return {"lines": lines, "example_blocks": examples, "description_chars": desc_chars,
            "dimensions": dims, "contract_gaps": gaps, "version_drift": drift,
            "verdict": verdict, "issues": issues}


def js_syntax(path):
    """Syntax-check a JS/ESM resource with `node --check`.

    Returns True when checked, False when Node is unavailable (check skipped
    and reported, so --check stays usable without Node); a real syntax error
    raises and blocks the exit code, like the ast.parse check for .py.
    """
    node = shutil.which("node")
    if node is None:
        return False
    try:
        proc = subprocess.run([node, "--check", str(path)],
                              capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise ValueError("JS syntax check timed out in " + str(path))
    if proc.returncode != 0:
        lines = [l for l in (proc.stderr or proc.stdout).splitlines() if l.strip()]
        summary = next((l for l in lines if "Error" in l), lines[0] if lines else "")
        raise ValueError("JS syntax error in " + str(path) + " (node --check): " + summary)
    return True


class Scalar(str):
    """A frontmatter scalar that remembers whether the source value was quoted."""

    def __new__(cls, value, quoted):
        scalar = str.__new__(cls, value)
        scalar.quoted = quoted
        return scalar


# Plain values YAML would type as null/bool/number. String fields must be quoted so the
# validator and the host agree on the type instead of silently disagreeing.
TYPED_PLAIN = re.compile(
    r"^(?:~|null|Null|NULL|true|True|TRUE|false|False|FALSE|yes|Yes|YES|no|No|NO"
    r"|on|On|ON|off|Off|OFF|[-+]?(?:0|[1-9][0-9_]*)(?:\.[0-9_]*)?(?:[eE][-+]?[0-9]+)?"
    r"|0x[0-9a-fA-F_]+|0o[0-7_]+|[-+]?\.(?:inf|Inf|INF|nan|NaN|NAN))$")

DOUBLE_QUOTE_ESCAPES = {
    "\\": "\\",
    '"': '"',
    "/": "/",
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
}


def _double_quoted(body, number):
    out = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == '"':
            raise ValueError(f"frontmatter line {number}: unescaped double quote inside a quoted value")
        if char == "\\":
            if index + 1 >= len(body):
                raise ValueError(f"frontmatter line {number}: value ends with a dangling escape")
            nxt = body[index + 1]
            if nxt not in DOUBLE_QUOTE_ESCAPES:
                raise ValueError(f"frontmatter line {number}: unsupported escape \\{nxt}")
            out.append(DOUBLE_QUOTE_ESCAPES[nxt])
            index += 2
            continue
        out.append(char)
        index += 1
    return Scalar("".join(out), True)


def _single_quoted(body, number):
    out = []
    index = 0
    while index < len(body):
        if body[index] == "'":
            if index + 1 < len(body) and body[index + 1] == "'":
                out.append("'")
                index += 2
                continue
            raise ValueError(f"frontmatter line {number}: unescaped single quote inside a quoted value")
        out.append(body[index])
        index += 1
    return Scalar("".join(out), True)


def _frontmatter_scalar(value, number):
    if value.startswith('"'):
        if len(value) < 2 or not value.endswith('"'):
            raise ValueError(f"frontmatter line {number}: unterminated double-quoted value")
        return _double_quoted(value[1:-1], number)
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise ValueError(f"frontmatter line {number}: unterminated single-quoted value")
        return _single_quoted(value[1:-1], number)
    first = value[0]
    if first in "[{|>&*!@%`":
        raise ValueError(
            f"frontmatter line {number}: unsupported YAML syntax {first!r}; "
            "only plain or quoted single-line scalars are supported")
    if first in "-?:" or first == "#":
        raise ValueError(
            f"frontmatter line {number}: a plain scalar cannot start with {first!r}; quote the value")
    if ": " in value or value.endswith(":"):
        raise ValueError(
            f"frontmatter line {number}: an unquoted ': ' is ambiguous in YAML; quote the value")
    if " #" in value:
        raise ValueError(f"frontmatter line {number}: inline comments are not supported")
    if TYPED_PLAIN.match(value):
        raise ValueError(
            f"frontmatter line {number}: {value!r} would be read as a non-string YAML type; quote it")
    return Scalar(value, False)


def parse_frontmatter(body):
    """Parse the minimal YAML subset this repository's SKILL.md uses.

    Supported: top-level `key: value`, one nested block under a top-level key indented by
    two spaces, blank lines and full-line `#` comments, plain or quoted single-line
    scalars. Rejected on purpose (no third-party dependency, and accepting input this
    parser cannot verify would be worse than refusing it): tabs, deeper nesting,
    sequences, flow collections, anchors/aliases, block scalars, unclosed quoting,
    inline comments and duplicate keys.
    """
    data = {}
    parent_key = None
    for number, raw in enumerate(body.split("\n"), 1):
        if "\t" in raw:
            raise ValueError(f"frontmatter line {number}: tabs are not supported")
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent not in (0, 2):
            raise ValueError("frontmatter line "
                             f"{number}: only a top level and one 2-space nested block are supported")
        key, separator, value = line.strip().partition(":")
        key = key.strip()
        value = value.strip()
        if not separator or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError(f"frontmatter line {number}: expected `key: value`")
        if indent == 0:
            if key in data:
                raise ValueError(f"frontmatter line {number}: duplicate key {key!r}")
            if value:
                data[key] = _frontmatter_scalar(value, number)
                parent_key = None
            else:
                data[key] = {}
                parent_key = key
            continue
        if parent_key is None:
            raise ValueError(f"frontmatter line {number}: nested key {key!r} has no parent mapping")
        if not value:
            raise ValueError(f"frontmatter line {number}: nesting deeper than one level is not supported")
        block = data[parent_key]
        if key in block:
            raise ValueError(f"frontmatter line {number}: duplicate key {parent_key}.{key}")
        block[key] = _frontmatter_scalar(value, number)
    return data


_FENCE_MARKER = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(\s|$)")
_QUOTE_MARKER = re.compile(r" {0,3}> ?")
_THEMATIC_BREAK = re.compile(
    r"^ {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})$")
_SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+) *$")
_EMPTY_LIST_MARKER = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)]) *$")
_LIST_MARKER = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?=[ ]|$)")


def _expand_tabs(line):
    """Tab to 4-space steps, matching scripts/check-plan.mjs expandLedgerTabs."""
    out = []
    width = 0
    for char in line:
        if char == "\t":
            pad = 4 - width % 4
            out.append(" " * pad)
            width += pad
        else:
            out.append(char)
            width += 1
    return "".join(out)


def _expand_tabs_offsets(line):
    """Expand tabs and return the expanded offset of every raw boundary."""
    chars = []
    offsets = [0]
    width = 0
    length = 0
    for char in line:
        if char == "\t":
            pad = 4 - width % 4
            chars.append(" " * pad)
            width += pad
            length += pad
        else:
            chars.append(char)
            width += 1
            length += 1
        offsets.append(length)
    return "".join(chars), offsets


def _detect_containers(value):
    """The quote/list container chain a line carries, its remainder, and empty item."""
    stack = []
    rest = value
    empty = False
    while True:
        # A thematic break takes precedence over a list marker (`- - -`, `* * *`).
        if _THEMATIC_BREAK.match(rest):
            break
        quote = _QUOTE_MARKER.match(rest)
        if quote:
            stack.append("quote")
            rest = rest[quote.end():]
            empty = False
            continue
        marker = _LIST_MARKER.match(rest)
        if marker is None:
            break
        after = rest[marker.end():]
        if re.fullmatch(r" *", after):
            # CommonMark 5.2 rule 3: a marker followed only by spaces (or the end)
            # is an empty item whose content column is marker end plus one.
            stack.append(len(marker.group(0)) + 1)
            rest = ""
            empty = True
            break
        spaces = len(re.match(r"^ *", after).group(0))
        if spaces >= 5:
            # Five or more spaces claim only one content column; the rest is item code.
            stack.append(len(marker.group(0)) + 1)
            rest = after[1:]
        else:
            stack.append(len(marker.group(0)) + spaces)
            rest = after[spaces:]
        empty = False
    return stack, rest, empty


def _peel_containers(value, stack):
    """Strip a recorded container chain, or None when the line no longer carries it."""
    rest = value
    for level in stack:
        if level == "quote":
            match = _QUOTE_MARKER.match(rest)
            if match is None:
                return None
            rest = rest[match.end():]
        elif not rest.startswith(" " * level):
            return None
        else:
            rest = rest[level:]
    return rest


def _peel_context(value, containers):
    """Peel the surviving containers, leaving any deeper markers in the remainder."""
    stack = list(containers)
    rest = None
    while True:
        rest = _peel_containers(value, stack)
        if rest is not None or not stack:
            break
        stack.pop()
    if rest is None:
        rest = value
    return stack, rest


def _same_stack(left, right):
    return left is not None and right is not None and left == right


def _stack_prefix(inner, outer):
    return (inner is not None and outer is not None
            and len(inner) < len(outer) and outer[:len(inner)] == inner)


def _peel_fence_containers(value, containers):
    """Container levels a fenced line still belongs to, as (matched, remainder).

    Blank lines need no indentation to stay in a list item (CommonMark 5.2), but
    they do not continue a block quote. Losing any container ends the fence.
    """
    blank = re.fullmatch(r" *", value) is not None
    rest = value
    matched = 0
    for level in containers:
        if level == "quote":
            quote = _QUOTE_MARKER.match(rest)
            if quote is None:
                break
            rest = rest[quote.end():]
        else:
            if blank:
                matched += 1
                continue
            if not rest.startswith(" " * level):
                break
            rest = rest[level:]
        matched += 1
    return matched, rest


def _line_context(value, containers):
    """Peel the surviving containers, detect deeper ones, and report content indent."""
    stack, old_rest = _peel_context(value, containers)
    deeper, rest, empty = _detect_containers(old_rest)
    return rest, stack + deeper, len(rest) - len(rest.lstrip(" ")), empty


def _next_unescaped_backtick(text, start):
    """Index of the next Markdown backtick not escaped by a backslash."""
    pos = start
    while pos < len(text):
        escaped = _markdown_escape(text, pos)
        if escaped:
            pos = escaped[1]
            continue
        if text[pos] == "`":
            return pos
        pos += 1
    return None


_PARAGRAPH_LIST = re.compile(r"^ {0,3}(?:[-+*]|1[.)])[ \t]")


def _interrupts_paragraph(text):
    """Whether a content remainder starts a CommonMark block that ends a paragraph."""
    marker = _FENCE_MARKER.match(text)
    if marker is not None and (marker.group(1)[0] != "`"
                               or "`" not in marker.group(2)):
        return True
    if _THEMATIC_BREAK.match(text) or _SETEXT_UNDERLINE.match(text):
        return True
    if _ATX_HEADING.match(text) or _QUOTE_MARKER.match(text):
        return True
    if _EMPTY_LIST_MARKER.match(text):
        # An empty list item cannot interrupt a paragraph.
        return False
    return _PARAGRAPH_LIST.match(text) is not None


def _future_code_close(lines, line_index, run, containers):
    """Find the exact closing backtick run of an inline span on a later paragraph line."""
    pattern = re.compile(r"(?<!`)" + re.escape(run) + r"(?!`)")
    for index in range(line_index + 1, len(lines)):
        text = lines[index]
        if not text.strip():
            return None
        expanded = _expand_tabs(text)
        if containers:
            rest = _peel_containers(expanded, containers)
            if rest is None:
                # Lazy paragraph continuation may omit the container marker; a block
                # marker at the line start still ends the paragraph, as before.
                rest = expanded
        else:
            rest = expanded
        if not rest.strip():
            # A blank line inside the containers (for example a bare `>`) still
            # ends the paragraph and therefore the inline span.
            return None
        if _interrupts_paragraph(rest):
            return None
        end = pattern.search(text)
        if end:
            return index, end.end()
    return None


def _apply_code_masks(lines, masks):
    """Blank the recorded inline-code ranges without changing line lengths."""
    out = []
    for line, ranges in zip(lines, masks):
        if not ranges:
            out.append(line)
            continue
        chars = list(line)
        for start, end in ranges:
            for pos in range(max(0, start), min(len(chars), end)):
                chars[pos] = " "
        out.append("".join(chars))
    return "\n".join(out)


def masked_markdown(source):
    """Blank comments, fenced/indented blocks and inline code before checking links.

    Examples inside a fence and references inside an invisible comment are not links the
    package must contain; requiring them made a documented sample fail the gate. The
    container model mirrors scripts/check-plan.mjs so both engines mask the same lines.
    Every masked line stays the same length as its input line, so offsets used by the
    link scanner still point at the same source characters."""
    lines = source.split("\n")
    code_masks = [[] for _ in lines]
    fence = None
    in_code = False
    containers = []
    paragraph = None
    comment_open = False
    code_state = None
    empty_item = False
    for index, line in enumerate(lines):
        if fence is not None:
            marker_text, _, fence_containers = fence
            value = _expand_tabs(line)
            matched, rest = _peel_fence_containers(value, fence_containers)
            if matched < len(fence_containers):
                # Leaving any enclosing container closes an unclosed fence; the
                # line itself belongs to the outer document and must be rescanned.
                containers = fence_containers[:matched]
                fence = None
                paragraph = None
            else:
                lines[index] = " " * len(line)
                marker = _FENCE_MARKER.match(rest)
                if (marker is not None and marker.group(1)[0] == marker_text[0]
                        and len(marker.group(1)) >= len(marker_text)
                        and not marker.group(2).strip()):
                    fence = None
                    paragraph = None
                continue
        if in_code:
            # An indented-code region swallows everything on its indented lines.
            if not line.strip() or _line_context(_expand_tabs(line), containers)[2] >= 4:
                lines[index] = " " * len(line)
                continue
            in_code = False
        skip_block = False
        out_prefix = ""
        cursor = 0
        if code_state is not None:
            code_run, close_index, close_col, code_containers = code_state
            if index < close_index:
                # The whole line is inside a confirmed inline code span.
                lines[index] = line
                code_masks[index].append((0, len(line)))
                containers = code_containers
                paragraph = code_containers
                empty_item = False
                continue
            code_state = None
            start = close_col
            out_prefix = line[:start]
            cursor = start
            skip_block = True
            containers = list(code_containers)
            if close_col:
                code_masks[index].append((0, close_col))
        if code_state is None and not skip_block and not comment_open and not line.strip():
            # CommonMark 5.2: an item that begins with a blank line can contain at
            # most one blank line; the next blank line ends it.
            if empty_item and containers:
                containers = containers[:-1]
            empty_item = False
            paragraph = None
            continue
        if line.strip():
            empty_item = False
        # Block structure comes from the line's raw prefix, before inline comments or
        # code spans: a line inside a comment is not a fence, and indented code wins
        # over a comment marker inside it.
        raw_value = _expand_tabs(line)
        raw_rest, raw_stack, raw_rel, _ = _line_context(raw_value, containers)
        if not skip_block and not comment_open:
            marker = _FENCE_MARKER.match(raw_rest)
            if marker is not None and (marker.group(1)[0] != "`"
                                       or "`" not in marker.group(2)):
                fence = (marker.group(1), marker.group(2), raw_stack)
                containers = list(raw_stack)
                lines[index] = " " * len(line)
                comment_open = False
                paragraph = None
                continue
            if raw_rel >= 4 and paragraph is None:
                in_code = True
                containers = list(raw_stack)
                lines[index] = " " * len(line)
                continue
        allow_code_span = _ATX_HEADING.match(raw_rest) is None
        started_in_comment = comment_open
        expanded_line, expanded_offsets = _expand_tabs_offsets(line)
        peeled_stack, original_rest = _peel_context(expanded_line, containers)
        prefix_expanded = len(expanded_line) - len(original_rest)
        # Blank the comment runs in place so link offsets in the source stay valid.
        # Backticks are parsed in the same left-to-right pass as HTML comments, so a
        # comment marker inside a closed code span is literal code, not a comment.
        out = [out_prefix] if out_prefix else []
        visible_parts = []

        def keep_visible(start, end):
            begin = max(expanded_offsets[start], prefix_expanded)
            stop = expanded_offsets[end]
            if stop > begin:
                visible_parts.append(expanded_line[begin:stop])

        if out_prefix:
            keep_visible(0, len(out_prefix))
        had_open = False
        future_code = None
        while cursor < len(line):
            if comment_open:
                close = line.find("-->", cursor)
                if close < 0:
                    out.append(" " * (len(line) - cursor))
                    cursor = len(line)
                    break
                out.append(" " * (close + 3 - cursor))
                cursor = close + 3
                comment_open = False
                continue
            comment_at = line.find("<!--", cursor)
            tick_at = _next_unescaped_backtick(line, cursor)
            if tick_at is not None and (comment_at < 0 or tick_at < comment_at):
                run = re.match(r"`+", line[tick_at:])[0]
                end = re.search(r"(?<!`)" + re.escape(run) + r"(?!`)",
                                line[tick_at + len(run):])
                if end:
                    stop = tick_at + len(run) + end.end()
                    out.append(line[cursor:stop])
                    keep_visible(cursor, stop)
                    code_masks[index].append((tick_at, stop))
                    cursor = stop
                    continue
                closure = (_future_code_close(lines, index, run, raw_stack)
                           if allow_code_span else None)
                if closure is not None:
                    out.append(line[cursor:])
                    keep_visible(cursor, len(line))
                    cursor = len(line)
                    future_code = (run, closure[0], closure[1])
                    code_masks[index].append((tick_at, len(line)))
                    break
                out.append(line[cursor:tick_at + len(run)])
                keep_visible(cursor, tick_at + len(run))
                cursor = tick_at + len(run)
                continue
            if comment_at < 0:
                out.append(line[cursor:])
                keep_visible(cursor, len(line))
                cursor = len(line)
                break
            out.append(line[cursor:comment_at])
            keep_visible(cursor, comment_at)
            out.append(" " * 4)
            had_open = True
            comment_open = True
            cursor = comment_at + 4
        value = "".join(out)
        # Container prefixes belong to the original line: comments may hide the
        # prefix but leave visible tail text after the closing marker. Peel the
        # original line for containers, then drop the same prefix in the masked
        # value so the visible remainder is kept.
        peeled_rest = "".join(visible_parts)
        if not peeled_rest.strip():
            if line.strip():
                containers = peeled_stack
            lines[index] = " " * len(line)
            if had_open or not started_in_comment:
                paragraph = None
            continue
        if paragraph is not None and _same_stack(peeled_stack, paragraph):
            if _SETEXT_UNDERLINE.match(peeled_rest):
                containers = list(peeled_stack)
                paragraph = None
                lines[index] = value
                continue
            if _EMPTY_LIST_MARKER.match(peeled_rest):
                containers = list(peeled_stack)
                lines[index] = value
                continue
        detected, rest, empty = _detect_containers(peeled_rest)
        stack = list(peeled_stack) + detected
        rel = len(rest) - len(rest.lstrip(" "))
        if _THEMATIC_BREAK.match(rest):
            containers = stack
            paragraph = None
            lines[index] = value
            continue
        marker = _FENCE_MARKER.match(rest)
        if marker is not None and (marker.group(1)[0] != "`"
                                   or "`" not in marker.group(2)):
            fence = (marker.group(1), marker.group(2), stack)
            containers = list(stack)
            comment_open = False
            paragraph = None
            lines[index] = " " * len(line)
            continue
        if rel >= 4 and paragraph is None:
            in_code = True
            containers = stack
            lines[index] = " " * len(line)
            continue
        containers = stack
        lines[index] = value
        if _ATX_HEADING.match(rest) or not rest.strip():
            paragraph = None
        elif paragraph is None or not (_same_stack(stack, paragraph)
                                       or _stack_prefix(stack, paragraph)):
            paragraph = list(stack)
        # Comment text is content for list-item emptiness even though it renders nowhere.
        empty_item = (empty and not had_open and not started_in_comment
                      and not comment_open)
        if future_code is not None:
            code_state = (future_code[0], future_code[1], future_code[2],
                          list(stack))
            paragraph = list(stack)
    return _apply_code_masks(lines, code_masks)


MARKDOWN_PUNCTUATION = r"!\"#$%&'()*+,-./:;<=>?@[\]^_`{|}~"


def _markdown_escape(source, index):
    """Return an escaped ASCII punctuation character and the next offset, if any."""
    if (source[index] == "\\" and index + 1 < len(source)
            and source[index + 1] in MARKDOWN_PUNCTUATION):
        return source[index + 1], index + 2
    return None


def _link_space(source, index):
    start = index
    while index < len(source) and source[index] in " \t\n":
        index += 1
    if source[start:index].count("\n") > 1:
        raise ValueError("blank lines in link targets are unsupported")
    return index


def _link_destination(source, index):
    """Scan an angle destination whole, or a bare destination with balanced parens."""
    angle = index < len(source) and source[index] == "<"
    if angle:
        index += 1
    out, depth = [], 0
    while index < len(source):
        escaped = _markdown_escape(source, index)
        if escaped:
            char, index = escaped
            out.append(char)
            continue
        char = source[index]
        if angle:
            if char == ">":
                return "".join(out), index + 1
            if char in "<\n\r":
                raise ValueError("unclosed or nested angle destination")
        else:
            if char in " \t\n" or (char == ")" and depth == 0):
                break
            if ord(char) < 32 or ord(char) == 127:
                raise ValueError("control character in link destination")
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
        out.append(char)
        index += 1
    if angle or depth:
        raise ValueError("unclosed angle destination or unbalanced parentheses")
    return "".join(out), index


def _inline_link(source, opening):
    """Parse destination plus an optional OUTSIDE title, returning the closing offset."""
    index = _link_space(source, opening + 1)
    target, index = _link_destination(source, index)
    destination_end = index
    index = _link_space(source, index)
    if index < len(source) and source[index] != ")":
        if index == destination_end or source[index] not in "\"'(":
            raise ValueError("expected whitespace-separated quoted or parenthesized title")
        opener = source[index]
        closer = ")" if opener == "(" else opener
        index += 1
        while index < len(source):
            escaped = _markdown_escape(source, index)
            if escaped:
                _, index = escaped
                continue
            if source[index] == closer:
                break
            if opener == "(" and source[index] == "(":
                raise ValueError("unescaped parenthesis in link title")
            if source[index] == "\n":
                # A title may wrap, but never cross a blank line.
                index = _link_space(source, index)
                continue
            index += 1
        else:
            raise ValueError("unclosed link title")
        index = _link_space(source, index + 1)
    if index >= len(source) or source[index] != ")":
        raise ValueError("unclosed inline link")
    return target, source[opening + 1:index].strip(), index + 1


def markdown_links(source):
    """Yield (destination, original target, example) for inline links/images.

    This is a deliberately small scanner, not a full Markdown renderer. Reference
    definitions and explicit full/collapsed uses are refused in prose; a standalone
    [label] without a definition remains ordinary text. Code/comments retain the
    historical count-only-if-packaged policy. Escaped openers are not links.
    """
    masked = masked_markdown(source)
    stack, index = [], 0
    while index < len(source):
        escaped = _markdown_escape(source, index)
        if escaped:
            _, index = escaped
            continue
        char = source[index]
        if char == "[":
            stack.append(index)
        elif char == "]" and stack:
            start = stack.pop()
            example = masked[start] == " "
            nxt = source[index + 1:index + 2]
            line_start = source.rfind("\n", 0, start) + 1
            definition = nxt == ":" and re.fullmatch(r" {0,3}", source[line_start:start])
            if nxt == "[" or definition:
                if not example:
                    raise ValueError("Unsupported reference-style link; use an inline destination")
            elif nxt == "(":
                try:
                    target, raw, end = _inline_link(source, index + 1)
                except ValueError as error:
                    if not example:
                        raise ValueError("Malformed Markdown link: " + str(error)) from error
                else:
                    yield target, raw, example
                    index = end
                    continue
        index += 1


def _local_absolute(target):
    """A drive letter (``C:/``, ``C:\\`` or drive-relative ``C:x``) or a root/UNC prefix.

    Classified structurally, never through ``Path.resolve``: a Windows absolute
    destination must be refused identically on every runner, where it would otherwise
    look like an ordinary in-tree relative name on a POSIX filesystem.
    """
    return re.match(r"[A-Za-z]:|[/\\]", target)


def validate(files):
    manifest = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    front = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", manifest, re.S)
    if not front:
        raise ValueError("SKILL.md must begin with closed YAML frontmatter")
    data = parse_frontmatter(front[1])
    name = data.get("name")
    if (not isinstance(name, str) or len(name) > 64
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)):
        raise ValueError("Invalid skill name")
    if "version" in data:
        raise ValueError("version must be nested under metadata, not a top-level key")
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a mapping containing version")
    version = metadata.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError('Expected metadata.version in x.y.z format, e.g. version: "1.0.0"')
    if not getattr(version, "quoted", False):
        raise ValueError('metadata.version must be quoted, e.g. version: "1.0.0"')
    description = data.get("description")
    if not isinstance(description, str) or not 1 <= len(description) <= 1024:
        raise ValueError("Invalid skill description")
    for key in ("license", "compatibility"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"{key} must be a top-level single-line value")
    member_names = {p.relative_to(ROOT).as_posix() for p in files}
    link_count = 0
    js_checked = js_skipped = 0
    for path in files:
        if not path.resolve().is_relative_to(ROOT.resolve()):
            raise ValueError("Resource leaves repository: " + str(path))
        suffix = path.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            source = path.read_bytes()
            if b"\r\n" in source:
                raise ValueError("CRLF line endings in " + str(path) + "; convert to LF")
            source = source.decode("utf-8")
            if "\ufffd" in source:
                raise ValueError("Unicode replacement character in " + str(path))
            if suffix == ".py":
                ast.parse(source, filename=str(path))
            if suffix in {".js", ".mjs"}:
                if js_syntax(path):
                    js_checked += 1
                else:
                    js_skipped += 1
            if suffix == ".md":
                # Comments and fenced blocks may hold examples with deliberately broken
                # links: there a reference is counted when it resolves to a packaged file
                # and never reported missing. Prose links are checked strictly.
                for target, raw_target, example in markdown_links(source):
                    # Classify URI syntax before decoding. An encoded # belongs to the
                    # filename; an encoded scheme must never bypass local containment.
                    # A drive letter (C:/, C:\\ or drive-relative C:x) and a UNC/leading-slash prefix
                    # only LOOK like schemes: they are local absolute paths and must hit
                    # the same containment check as their percent-encoded twin, never be
                    # silently skipped like http:/mailto: externals.
                    if target.startswith("#"):
                        continue
                    if _local_absolute(target):
                        if example:
                            continue
                        raise ValueError("Reference leaves skill: {} (original link target: {})".format(target, raw_target))
                    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
                        continue
                    target = target.split("#", 1)[0]
                    if not target:
                        continue
                    try:
                        target = unquote(target, encoding="utf-8", errors="strict")
                    except (ValueError, OSError) as error:
                        if example:
                            continue
                        raise ValueError("Invalid link destination: " + raw_target) from error
                    # The percent-encoded twin of a local absolute destination decodes to
                    # the same form, so classify it structurally too instead of asking the
                    # host filesystem whether the decoded name is absolute.
                    if _local_absolute(target):
                        if example:
                            continue
                        raise ValueError("Reference leaves skill: {} (original link target: {})".format(target, raw_target))
                    detail = "{} (original link target: {})".format(target, raw_target)
                    try:
                        resolved = (path.parent / target).resolve()
                    except (ValueError, OSError) as error:
                        if example:
                            continue
                        raise ValueError("Invalid link destination: " + raw_target) from error
                    if not resolved.is_relative_to(ROOT.resolve()):
                        if example:
                            continue
                        raise ValueError("Reference leaves skill: " + detail)
                    member = posixpath.normpath(posixpath.join(
                        path.parent.relative_to(ROOT).as_posix(), target))
                    if member not in member_names:
                        if example:
                            continue
                        raise ValueError("Missing packaged reference: " + detail)
                    link_count += 1
    return {"name": str(name), "version": str(version),
            "file_count": len(files), "internal_links_checked": link_count,
            "js_syntax_checked": js_checked, "js_syntax_skipped": js_skipped,
            "skill_quality": skill_quality(manifest)}


def _publish_targets(output):
    return [
        ("archive", output),
        ("manifest", output.with_name(output.stem + ".manifest.json")),
        ("checksum", output.with_name(output.name + ".sha256")),
    ]


def _refuse_publish_aliases(targets, files):
    """Refuse any release-triple target that aliases a source or another file.

    A hard link cannot be recognized by path spelling, so every existing target is
    checked by identity and link count. Symbolic links and junctions are refused
    outright rather than followed or replaced.
    """
    sources = list(files)
    resolved_sources = {path.resolve() for path in sources}
    seen = []
    for label, target in targets:
        if _is_reparse_or_symlink(target):
            raise ValueError(
                "Refusing to publish " + label + " over a symbolic link or junction: "
                + str(target))
        try:
            target_stat = os.lstat(target)
        except FileNotFoundError:
            target_stat = None
        except OSError as error:
            raise ValueError(
                "Cannot inspect " + label + " publish target " + str(target)
                + ": " + str(error)) from error
        if target_stat is not None:
            if stat.S_ISDIR(target_stat.st_mode):
                raise ValueError(
                    "Refusing to publish " + label + " over a directory: " + str(target))
            if target_stat.st_nlink > 1:
                raise ValueError(
                    "Refusing to publish " + label
                    + " over a hard-linked file or file alias: " + str(target))
        if target.resolve() in resolved_sources:
            raise ValueError(
                "Refusing to overwrite packaged resource through " + label + ": "
                + str(target))
        if target_stat is not None:
            for source in sources:
                if os.path.samefile(target, source):
                    raise ValueError(
                        "Refusing to overwrite packaged resource through " + label + ": "
                        + str(target))
        for other_label, other in seen:
            if target == other or (target_stat is not None
                                   and os.path.lexists(other)
                                   and os.path.samefile(target, other)):
                raise ValueError(
                    "Refusing to publish aliasing artifacts: " + label + " and "
                    + other_label + " name the same file: " + str(target))
        seen.append((label, target))


def _temp_sibling(destination):
    descriptor, name = tempfile.mkstemp(
        prefix="." + destination.name + ".", suffix=".tmp",
        dir=str(destination.parent))
    os.close(descriptor)
    return Path(name)


def _verify_publish_triple(archive_path, manifest_path, checksum_path,
                           name, version, archive_name, entries):
    """Read back the staged zip/manifest/.sha256 and cross-check all three."""
    archive_bytes = archive_path.read_bytes()
    digest = hashlib.sha256(archive_bytes).hexdigest()
    expected_files = [member for member, _ in entries]
    with zipfile.ZipFile(archive_path) as archive:
        if archive.testzip() is not None:
            raise ValueError("ZIP CRC verification failed")
        if archive.namelist() != expected_files:
            raise ValueError("ZIP member list differs from the packaged resources")
        for member, body in entries:
            if archive.read(member) != body:
                raise ValueError("ZIP member differs from source: " + member)
    manifest_bytes = manifest_path.read_bytes()
    if b"\r\n" in manifest_bytes:
        raise ValueError("Manifest self-check failed: CRLF line endings")
    try:
        actual_manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Manifest self-check failed: " + str(error)) from error
    expected_manifest = {
        "name": name,
        "version": version,
        "archive": archive_name,
        "bytes": len(archive_bytes),
        "sha256": digest,
        "files": expected_files,
    }
    if actual_manifest != expected_manifest:
        raise ValueError("Manifest self-check failed: content differs from the archive")
    expected_checksum = f"{digest}  {archive_name}\n".encode("utf-8")
    checksum_bytes = checksum_path.read_bytes()
    if checksum_bytes != expected_checksum:
        raise ValueError("Checksum self-check failed: .sha256 differs from the archive")
    return digest, len(archive_bytes)


def _publish_staged(staged):
    """Replace each target from its verified staged file, rolling back on failure.

    Existing regular artifacts are copied to sibling backups first. If one replace
    fails, already-replaced targets are restored and targets that did not exist are
    removed. Rollback/cleanup failures are reported together with the original error
    and every retained backup; a cleanup failure after a successful publication is
    reported as such instead of being mistaken for a failed publication.
    """
    backups = []
    replaced = []
    try:
        for target, _ in staged:
            backup = _temp_sibling(target) if target.exists() else None
            backups.append((target, backup))
            if backup is not None:
                shutil.copy2(target, backup)
        for target, staged_path in staged:
            os.replace(staged_path, target)
            replaced.append(target)
    except BaseException as publish_error:
        rollback_failures = []
        kept_backups = []
        for target, backup in reversed(backups):
            if target not in replaced:
                continue
            try:
                if backup is not None:
                    os.replace(backup, target)
                elif target.exists():
                    target.unlink()
            except OSError as error:
                rollback_failures.append(f"restore {target} failed: {error}")
                if backup is not None:
                    kept_backups.append(backup)
        cleanup_failures = []
        for _, backup in backups:
            if backup is None or backup in kept_backups:
                continue
            try:
                backup.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                cleanup_failures.append(f"cleanup backup {backup} failed: {error}")
                kept_backups.append(backup)
        if rollback_failures or cleanup_failures:
            message = (
                f"Publish failed: {publish_error}; rollback/cleanup failed: "
                + "; ".join(rollback_failures + cleanup_failures))
            if kept_backups:
                message += "; recovery backups kept: " + ", ".join(
                    str(path) for path in kept_backups)
            raise OSError(message) from publish_error
        raise
    else:
        cleanup_failures = []
        kept_backups = []
        for _, backup in backups:
            if backup is None:
                continue
            try:
                backup.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                cleanup_failures.append(f"{backup}: {error}")
                kept_backups.append(backup)
        if cleanup_failures:
            raise OSError(
                "Published release artifacts, but backup cleanup failed: "
                + "; ".join(cleanup_failures)
                + "; recovery backups kept: "
                + ", ".join(str(path) for path in kept_backups))


def package(files, metadata, output):
    requested = output.expanduser()
    if _is_reparse_or_symlink(requested):
        raise ValueError(
            "Output must be a .zip outside skill resources "
            "(a symbolic link or junction is not a publish path): " + str(requested))
    output = requested.resolve()
    if output in {p.resolve() for p in files} or output.suffix.lower() != ".zip":
        raise ValueError("Output must be a .zip outside skill resources")
    if any(output.is_relative_to((ROOT / d).resolve()) for d in RESOURCE_DIRS):
        raise ValueError("Do not write archives inside resource directories")
    archive = output
    manifest = output.with_name(output.stem + ".manifest.json")
    checksum = output.with_name(output.name + ".sha256")
    targets = _publish_targets(output)
    _refuse_publish_aliases(targets, files)
    output.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    for path in files:
        member = metadata["name"] + "/" + path.relative_to(ROOT).as_posix()
        entries.append((member, path.read_bytes()))
    temp_archive = temp_manifest = temp_checksum = None
    try:
        temp_archive = _temp_sibling(archive)
        temp_manifest = _temp_sibling(manifest)
        temp_checksum = _temp_sibling(checksum)
        with zipfile.ZipFile(temp_archive, "w", zipfile.ZIP_DEFLATED) as archive_file:
            for member, body in entries:
                # Normalized metadata: a fixed date, mode and OS byte so the same
                # names + content + compressor give one digest no matter what the
                # source mtimes are. Readback, manifest and .sha256 stay unchanged.
                info = zipfile.ZipInfo(member, date_time=_REPRO_ZIP_DATE_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive_file.writestr(info, body)
        archive_bytes = temp_archive.read_bytes()
        digest = hashlib.sha256(archive_bytes).hexdigest()
        archive_name = archive.name
        temp_manifest.write_text(json.dumps({
            "name": metadata["name"],
            "version": metadata["version"],
            "archive": archive_name,
            "bytes": len(archive_bytes),
            "sha256": digest,
            "files": [member for member, _ in entries],
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        temp_checksum.write_text(f"{digest}  {archive_name}\n",
                                 encoding="utf-8", newline="\n")
        digest, archive_size = _verify_publish_triple(
            temp_archive, temp_manifest, temp_checksum,
            metadata["name"], metadata["version"], archive_name, entries)
        for path, (_, body) in zip(files, entries):
            if path.read_bytes() != body:
                raise ValueError("Source changed during packaging: " + str(path))
        # Recheck right before publishing: the staged triple must not have turned
        # into a link or alias while it was being built.
        _refuse_publish_aliases(targets, files)
        _publish_staged([(manifest, temp_manifest), (checksum, temp_checksum),
                         (archive, temp_archive)])
        temp_manifest = temp_checksum = temp_archive = None
    finally:
        for temporary in (temp_archive, temp_manifest, temp_checksum):
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
    return {"archive": archive.name, "bytes": archive_size, "sha256": digest,
            "manifest": manifest.name, "checksum": checksum.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate without building")
    parser.add_argument("--output", type=Path, default=None,
                        help="ZIP path; defaults to packages/wish-dev-<version>.zip")
    args = parser.parse_args()
    try:
        files = resources()
        result = validate(files)
        # Contract anchors gate the exit code: a silently dropped hard rule must stop the
        # check and the package, not merely weaken a quality dimension.
        gaps = result["skill_quality"]["contract_gaps"]
        if gaps:
            raise ValueError("契约锚点缺失（契约硬规则被删改）：" + "; ".join(gaps))
        if not args.check:
            target = args.output or ROOT / "packages" / ("wish-dev-" + result["version"] + ".zip")
            result.update(package(files, result, target))
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (OSError, ValueError, SyntaxError, zipfile.BadZipFile, re.error) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
