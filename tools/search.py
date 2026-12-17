"""
Build 2: Finding Code (grep + AST outline)

Two tools for finding the right place in a codebase you have never seen:
  grep(pattern, path, case_sensitive, max_results)  search file contents
  list_definitions(path)                            outline of one Python file

Part of Code Scout: agent.py imports this file.
"""

import ast
import os
import re
import json

from dotenv import load_dotenv

load_dotenv()

# The one folder these tools may look at (the repo the agent investigates)
WORKSPACE_ROOT = os.path.realpath(os.environ.get("WORKSPACE_ROOT", "."))

MAX_GREP_RESULTS = 50
MAX_GREP_LIMIT = 200

# A minified file can have one line that is thousands of characters long
MAX_LINE_CHARS = 200

# Folders full of generated or third-party files. Searching them wastes context.
EXCLUDE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
                ".pytest_cache", ".mypy_cache"}

# NOTE: nothing in this file prints (except the demo at the bottom), so it is
# safe to use inside a TUI later. Problems come back as {"error": ...}.


def resolve_path(path):
    # Returns the full path, or None if it points outside the workspace.
    # realpath follows ".." and symlinks, so a link to /etc is caught as well.
    full = os.path.realpath(os.path.join(WORKSPACE_ROOT, path))
    if full != WORKSPACE_ROOT and not full.startswith(WORKSPACE_ROOT + os.sep):
        return None
    # .env holds the API keys, so it is never searched or read
    # lower(): macOS ignores case, so ".ENV" is the same file as ".env"
    if os.path.basename(full).lower().startswith(".env"):
        return None
    return full


def is_binary(full):
    # A null byte in the first 1024 bytes means it is not a text file.
    # Limitation: a quick guess, not a perfect test.
    try:
        with open(full, "rb") as f:
            return b"\0" in f.read(1024)
    except Exception:
        return True


def grep(pattern, path=".", case_sensitive=False, max_results=MAX_GREP_RESULTS):
    try:
        max_results = int(max_results)
    except Exception:
        return {"error": "max_results must be a whole number"}
    max_results = max(1, min(max_results, MAX_GREP_LIMIT))

    flags = 0
    if not case_sensitive:
        flags = re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as e:
        return {"error": "Invalid regex (" + str(e) + "). Put a backslash before special "
                         "characters such as ( ) [ ] . * + ?"}

    start = resolve_path(path)
    if start is None:
        return {"error": "blocked: " + path + " is outside the workspace"}
    if not os.path.exists(start):
        return {"error": path + " does not exist"}

    # Collect the files to search: one file, or everything under a folder
    files = []
    if os.path.isfile(start):
        files.append(start)
    else:
        for folder, dirs, names in os.walk(start):
            # Editing dirs in place stops os.walk from entering the skipped folders
            keep = []
            for d in dirs:
                if d not in EXCLUDE_DIRS:
                    keep.append(d)
            keep.sort()
            dirs[:] = keep
            for name in sorted(names):
                files.append(os.path.join(folder, name))

    matches = []
    total = 0
    for full in files:
        # A symlinked file could point outside, and .env files must stay hidden
        if resolve_path(os.path.relpath(full, WORKSPACE_ROOT)) is None:
            continue
        if is_binary(full):
            continue

        try:
            with open(full, "r", errors="replace") as f:
                lines = f.readlines()
        except Exception:
            # Unreadable file: skip it quietly rather than stop the whole search
            continue

        for number, line in enumerate(lines, start=1):
            if regex.search(line):
                total = total + 1
                # Keep counting after the cap so the real total can be reported.
                # Limitation: a huge repo is scanned fully even if the cap is hit.
                if len(matches) < max_results:
                    text = line.rstrip("\n")
                    if len(text) > MAX_LINE_CHARS:
                        text = text[:MAX_LINE_CHARS] + "..."
                    matches.append({
                        "file": os.path.relpath(full, WORKSPACE_ROOT),
                        "line": number,
                        "text": text,
                    })

    result = {"matches": matches, "truncated": total > len(matches), "total_matches": total}
    if total == 0:
        result["hint"] = ("No matches. Zero results often means the wrong keyword: "
                          "try a broader term, a synonym, or a shorter pattern.")
    return result


def list_definitions(path):
    full = resolve_path(path)
    if full is None:
        return {"error": "blocked: " + path + " is outside the workspace"}
    if not os.path.isfile(full):
        return {"error": path + " is not a file"}
    if not full.endswith(".py"):
        return {"error": "list_definitions only reads Python (.py) files. Use read_file for " + path}

    try:
        with open(full, "r") as f:
            source = f.read()
    except Exception as e:
        return {"error": "Could not read " + path + ": " + str(e)}

    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return {"error": "Could not parse " + path + ": SyntaxError on line " + str(e.lineno)
                         + " (" + str(e.msg) + "). Use read_file instead."}

    # Limitation: only top-level functions and classes, plus the methods directly
    # inside classes. Functions nested inside functions, inner classes, and
    # definitions inside "if" blocks are not listed.
    definitions = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            definitions.append(make_entry("function", node, None))
        elif isinstance(node, ast.AsyncFunctionDef):
            definitions.append(make_entry("async function", node, None))
        elif isinstance(node, ast.ClassDef):
            definitions.append(make_entry("class", node, None))
            for child in node.body:
                if isinstance(child, ast.FunctionDef) or isinstance(child, ast.AsyncFunctionDef):
                    definitions.append(make_entry("method", child, node.name))

    return {"definitions": definitions}


def make_entry(kind, node, class_name):
    entry = {
        "kind": kind,
        "name": node.name,
        "line": node.lineno,
        "end_line": node.end_lineno,
    }
    # Methods get their class name, since many classes have an __init__
    if class_name is not None:
        entry["class"] = class_name
    return entry


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": (
                "Search file contents for a regex pattern (plain words also work). Use "
                "this before read_file when you do not know which file you need. Returns "
                "file, line and text for each match, ready to pass to read_file's "
                "start_line. Results are capped: check truncated and total_matches. If "
                "there are zero matches, try a broader term or a synonym before "
                "concluding something does not exist."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Text or regex to search for. Escape special characters with a backslash."},
                    "path": {"type": "string", "description": "File or folder to search. Default: the whole workspace."},
                    "case_sensitive": {"type": "boolean", "description": "Default false."},
                    "max_results": {
                        "type": "integer",
                        "description": "Cap on matches returned. Default " + str(MAX_GREP_RESULTS) + ".",
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_definitions",
            "description": (
                "List the classes, functions and methods in one Python file, with line "
                "numbers, without reading the file. Use it right after grep to see which "
                "definition a matching line belongs to, and to decide what is worth "
                "reading with read_file. Python files only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to a Python file."},
                },
                "required": ["path"],
            },
        },
    },
]