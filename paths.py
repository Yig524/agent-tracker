"""Path normalization, non-project classification, and ancestor project grouping."""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
from urllib.parse import unquote, urlparse

_DRIVE_RE = re.compile(r"^[a-zA-Z]:")
_DRIVE_ROOT_RE = re.compile(r"^[a-zA-Z]:\\?$")


def _path_module(path: str):
    if os.name == "nt" or _DRIVE_RE.match(path) or path.startswith("\\\\"):
        return ntpath
    return posixpath


def normalize_path(raw: str | None) -> tuple[str, str]:
    """Normalize a raw path or file:// URI into (display_path, norm_key).

    Returns ("", "") for empty or invalid paths.
    """
    if not raw or not isinstance(raw, str):
        return "", ""

    s = raw.strip().strip('"').strip("'")
    if not s or "\0" in s:
        return "", ""

    # Handle file:// URIs (e.g. file:///c%3A/path/to/project)
    if s.lower().startswith("file://"):
        try:
            parsed = urlparse(s)
        except ValueError:
            return "", ""
        path = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            # UNC file URI: file://server/share/...
            path = f"\\\\{parsed.netloc}{path}"
        elif path.startswith("/") and _DRIVE_RE.match(path[1:]):
            # Windows drive path: /d:/foo -> d:/foo
            path = path[1:]
        s = path

    if not s or "\0" in s:
        return "", ""

    if _path_module(s) is posixpath:
        s = posixpath.normpath(s)
        return (s, s) if s != "." else ("", "")

    # Strip Windows extended-length prefixes (\\?\ or \\?\UNC\)
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\"):
        s = s[4:]

    # Convert slashes and normalize
    s = s.replace("/", "\\")
    s = ntpath.normpath(s)

    if s in (".", ""):
        return "", ""

    # Normalize drive letter to uppercase for consistent display
    if _DRIVE_RE.match(s):
        s = s[0].upper() + s[1:]

    # Strip trailing backslash unless it's a drive root like D:\
    if len(s) > 3 and s.endswith("\\"):
        s = s.rstrip("\\")
    elif len(s) == 2 and s[1] == ":":
        s = s + "\\"

    return s, s.lower()


_USER_HOME = os.path.expanduser("~")
_USER_HOME_KEY = normalize_path(_USER_HOME)[1]

_TEMP_DIRS = {
    normalize_path(p)[1]
    for p in (
        os.environ.get("TMPDIR"),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        *(
            (os.path.join(_USER_HOME, "AppData", "Local", "Temp"), r"C:\Windows\Temp")
            if os.name == "nt"
            else ("/tmp", "/var/tmp")
        ),
    )
    if p
}
_TEMP_DIRS.discard("")

_SYSTEM_ROOTS = {
    r"c:\windows",
    r"c:\users",
    r"c:\program files",
    r"c:\program files (x86)",
    r"c:\programdata",
}

_SCRATCH_SUBPATHS = tuple(
    normalize_path(os.path.join(_USER_HOME, *parts))[1]
    for parts in (
        (".zcode", "workspace"),
        ("Documents", "deepseek-harness", "default-workspace"),
        (".codex",),
        (".gemini",),
        (".workbuddy",),
        ("WorkBuddy",),
    )
)


def _is_under(path: str, parent: str) -> bool:
    sep = _path_module(parent).sep
    return path.startswith(parent.rstrip(sep) + sep)


def classify_misc_reason(norm_key: str, ignored_keys: set[str]) -> str | None:
    """Return a Chinese reason string if the path should go into Misc, else None."""
    if not norm_key:
        return "无工作区"

    if _DRIVE_ROOT_RE.match(norm_key):
        return "盘符根目录"

    if norm_key in ("/", "//", "\\"):
        return "文件系统根目录"

    if norm_key == _USER_HOME_KEY:
        return "用户主目录"

    if norm_key in _SYSTEM_ROOTS:
        return "系统目录"

    for tmp in _TEMP_DIRS:
        if norm_key == tmp or _is_under(norm_key, tmp):
            return "临时目录"

    for scratch in _SCRATCH_SUBPATHS:
        if norm_key == scratch or _is_under(norm_key, scratch):
            return "默认/草稿工作区"

    for ign in ignored_keys:
        if norm_key == ign or _is_under(norm_key, ign):
            return "已忽略"

    return None


def _path_depth(norm_key: str) -> int:
    return len([part for part in norm_key.split(_path_module(norm_key).sep) if part])


def compute_project_mapping(
    path_displays: dict[str, str],
    ignored_keys: set[str],
) -> tuple[dict[str, tuple[str, str, str]], dict[str, str]]:
    """Compute dynamic project grouping from all known session norm_keys.

    Args:
        path_displays: mapping of norm_key -> preferred display_path
        ignored_keys: set of normalized paths configured as ignored

    Returns:
        project_map: norm_key -> (root_key, root_display, subdir) for real projects
        misc_reasons: norm_key -> reason string for paths classified as Misc
    """
    misc_reasons: dict[str, str] = {}
    valid_keys: list[str] = []

    for key in path_displays:
        reason = classify_misc_reason(key, ignored_keys)
        if reason is not None:
            misc_reasons[key] = reason
        else:
            valid_keys.append(key)

    # Sort shortest depth first so parent folders are registered before subdirectories
    valid_keys.sort(key=lambda k: (_path_depth(k), len(k), k))

    roots: list[str] = []
    project_map: dict[str, tuple[str, str, str]] = {}

    for key in valid_keys:
        matched_root: str | None = None
        for root in roots:
            if _is_under(key, root):
                matched_root = root
                break

        if matched_root is not None:
            root_disp = path_displays[matched_root]
            disp = path_displays[key]
            # Extract relative subdir preserving original display casing
            subdir = disp[len(root_disp):].lstrip(_path_module(root_disp).sep)
            project_map[key] = (matched_root, root_disp, subdir)
        else:
            roots.append(key)
            project_map[key] = (key, path_displays[key], "")

    return project_map, misc_reasons


def project_display_name(project_path: str) -> str:
    """Return a concise display name for a project path."""
    if not project_path:
        return "无项目 / 杂项"
    path_module = _path_module(project_path)
    cleaned = project_path.rstrip(path_module.sep)
    base = path_module.basename(cleaned)
    return base if base else project_path
