"""
File tools: read_file, list_files, write_file, edit_file.

read_file and list_files only read. write_file and edit_file change the repo,
so they show the exact diff and wait for a yes through the SAME ask_approval
that run_command uses. One safety mechanism, used everywhere.
"""

import os
import fnmatch
import difflib

from tools.exec import ask_approval
from tools.search import resolve_path, EXCLUDE_DIRS, WORKSPACE_ROOT

# Safety net so one read can never flood the context window
MAX_CHARS = 12000
MAX_LIST = 200
MAX_PREVIEW_CHARS = 3000

# NOTE: the only printing here happens inside ask_approval. Everything else
# returns a dict, and a problem comes back as {"error": ...}.


def error(message):
    return {"error": message}


def read_all_lines(full):
    with open(full, "r") as f:
        return f.read().splitlines()


def cut_preview(text):
    if len(text) > MAX_PREVIEW_CHARS:
        return text[:MAX_PREVIEW_CHARS] + "\n[...preview truncated]"
    return text


def split_content(content):
    # splitlines, not split("\n"): a trailing newline must not add a blank line
    lines = content.splitlines()
    if len(lines) == 0:
        lines = [""]
    return lines


def read_file(path, start_line=1, read_lines=200):
    try:
        start_line = int(start_line)
        read_lines = int(read_lines)
    except Exception:
        return error("start_line and read_lines must be whole numbers")
    if start_line < 1 or read_lines < 1:
        return error("start_line and read_lines must be at least 1")

    full = resolve_path(path)
    if full is None:
        return error(path + " is outside the workspace or is a .env file")
    try:
        lines = read_all_lines(full)
    except Exception as e:
        return error("Could not read " + path + ": " + str(e))

    total = len(lines)
    if total > 0 and start_line > total:
        return error(path + " has only " + str(total) + " lines")

    # Line numbers let the model pass the same numbers to edit_file.
    # Stop early when the text gets long; has_more tells the model to read on.
    numbered = ""
    last = start_line - 1
    number = start_line
    while number <= total and number < start_line + read_lines:
        line = str(number).rjust(4) + "| " + lines[number - 1] + "\n"
        if len(numbered) + len(line) > MAX_CHARS:
            break
        numbered = numbered + line
        last = number
        number = number + 1

    return {"content": numbered, "start_line": start_line, "end_line": last,
            "total_lines": total, "has_more": last < total}


def list_files(pattern="*"):
    # Walk the tree ourselves so .git, node_modules and friends are skipped.
    # Limitation: fnmatch's "*" also matches "/", so "*.py" finds .py files at any depth.

    found = []
    for folder, dirs, files in os.walk(WORKSPACE_ROOT):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        for name in sorted(files):
            relative = os.path.relpath(os.path.join(folder, name), WORKSPACE_ROOT)
            if name.lower().startswith(".env"):
                continue
            if fnmatch.fnmatch(relative, pattern):
                found.append(relative)
    if len(found) == 0:
        return error("No files match " + pattern)
    return {"files": found[:MAX_LIST], "truncated": len(found) > MAX_LIST,
            "total": len(found)}


def write_file(path, content):
    # Limitation: replaces the whole file. edit_file is better for small changes.
    full = resolve_path(path)
    if full is None:
        return error(path + " is outside the workspace or is a .env file")
    if not isinstance(content, str):
        return error("content must be a string")

    old_lines = []
    is_new = not os.path.exists(full)
    if not is_new:
        try:
            old_lines = read_all_lines(full)
        except Exception as e:
            return error("Could not read " + path + ": " + str(e))

    new_lines = content.splitlines()
    if not is_new and old_lines == new_lines:
        return {"content": "No change: " + path + " already has this content"}

    diff = "\n".join(difflib.unified_diff(old_lines, new_lines, "a/" + path, "b/" + path, lineterm=""))
    title = "the agent wants to " + ("CREATE " if is_new else "OVERWRITE ") + path + ":"
    if is_new:
        diff = "(new file, " + str(len(new_lines)) + " lines)\n" + diff

    if not ask_approval(title, cut_preview(diff)):
        return error("blocked: the user declined this write. Do not retry the same write. "
                     "Try a different approach, or explain why it is needed.")

    try:
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(content)
    except Exception as e:
        return error("Could not write " + path + ": " + str(e))
    return {"content": "Wrote " + str(len(new_lines)) + " lines to " + path}


def edit_file(path, operation, start_line, end_line=None, content=None):
    try:
        start_line = int(start_line)
        if end_line is not None:
            end_line = int(end_line)
    except Exception:
        return error("start_line and end_line must be whole numbers")

    full = resolve_path(path)
    if full is None:
        return error(path + " is outside the workspace or is a .env file")
    try:
        lines = read_all_lines(full)
    except Exception as e:
        return error("Could not read " + path + ": " + str(e))

    total = len(lines)
    removed = []
    added = []

    if operation == "append":
        if content is None:
            return error("append needs content")
        if start_line < 0 or start_line > total:
            return error("start_line must be between 0 and " + str(total) + " for append")
        added = split_content(content)
        lines[start_line:start_line] = added
        first_new = start_line + 1
    elif operation == "replace" or operation == "delete":
        if end_line is None:
            end_line = start_line
        if start_line < 1 or end_line < start_line or end_line > total:
            return error("Line range must be inside 1.." + str(total) + " and start <= end")
        if operation == "replace":
            if content is None:
                return error("replace needs content")
            added = split_content(content)
        removed = lines[start_line - 1:end_line]
        lines[start_line - 1:end_line] = added
        first_new = start_line
    else:
        return error("operation must be replace, delete or append")

    # Preview built from the file as it is right now, so the numbers are real
    diff = ""
    number = start_line
    for line in removed:
        diff = diff + "- " + str(number).rjust(4) + "| " + line + "\n"
        number = number + 1
    number = first_new
    for line in added:
        diff = diff + "+ " + str(number).rjust(4) + "| " + line + "\n"
        number = number + 1

    title = "the agent wants to edit " + path + " (" + operation + "):"
    if not ask_approval(title, cut_preview(diff)):
        return error("blocked: the user declined this edit. Do not retry the same edit. "
                     "Try a different approach, or explain why it is needed.")

    # Limitation: Windows line endings (CRLF) in the file become plain \n here
    try:
        with open(full, "rb") as f:
            newline = "\r\n" if b"\r\n" in f.read() else "\n"
        with open(full, "w", newline=newline) as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        return error("Could not write " + path + ": " + str(e))
    return {"content": "Edited " + path + " (" + operation + ")", "diff": cut_preview(diff)}


FILE_TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": (
            "Read a text file with line numbers, 200 lines at a time. If has_more is "
            "true, call again with a larger start_line. Use grep or list_definitions "
            "first to find the right lines, then read just that window."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path inside the repo"},
            "start_line": {"type": "integer", "description": "First line to read, from 1"},
            "read_lines": {"type": "integer", "description": "How many lines to read"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "list_files",
        "description": (
            "List files in the repo matching a pattern such as '*.py' or 'tests/*'. "
            "Skips .git, node_modules and caches."),
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Pattern, default '*'"}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": (
            "Create a new file or overwrite one completely. The user sees the diff and "
            "must approve it, so expect a pause. To change part of an existing file "
            "use edit_file."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path"},
            "content": {"type": "string", "description": "The full text of the file"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": (
            "Change lines of an existing file using the line numbers from read_file. "
            "replace: lines start_line..end_line become content. delete: those lines "
            "are removed. append: content goes after start_line (0 = top). The user "
            "sees the change and must approve it, so expect a pause. Read the file "
            "just before editing so the numbers are right."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path"},
            "operation": {"type": "string", "enum": ["replace", "delete", "append"]},
            "start_line": {"type": "integer", "description": "First line to change"},
            "end_line": {"type": "integer", "description": "Last line to change"},
            "content": {"type": "string", "description": "New text (replace and append)"}},
            "required": ["path", "operation", "start_line"]}}},
]