"""
Build 3: Todo Tools

A todo list the model keeps for itself. Every todo has a title, a description
and a verification: a concrete way to check the item is really done.

Design choices:
  - status is pending, in_progress, completed or blocked ("blocked" lets the
    model say honestly that it is stuck instead of faking "completed")
  - "completed" is refused without evidence
  - if a todo names a verify_command, "completed" is refused unless that exact
    command was really run and exited 0. The agent loop records every command it
    runs (record_command_result), so the model cannot just claim it passed.
  - the list is plain data: get_state() / set_state() let the session file save
    it and restore it, so a resumed session resumes the plan too
"""

import json

from tools.exec import run_command

STATUSES = ["pending", "in_progress", "completed", "blocked"]

# Seconds the agent gives a verify_command when it runs it (test suites can be slow)
VERIFY_TIMEOUT = 120

# A plan bigger than this is probably the model rambling
MAX_TODOS = 30

# The list itself. Limitation: it lives in memory, and only survives a restart if
# the agent saves get_state() into the session file and calls set_state() on resume.
TODOS = []

# command text -> the exit code of its latest run. Filled in by the agent loop.
# Limitation: not saved, so after a restart verification commands must be re-run,
# and editing a file after a passing run does not cancel the pass.
COMMAND_RESULTS = {}

# NOTE: nothing in this file prints (except the demo at the bottom). Problems
# come back as {"error": ...}, and the error text says what to do next.


def error(message):
    return {"error": message}


def copy_todos(todos):
    # A copy, so callers cannot change the real list by accident
    return json.loads(json.dumps(todos))


def summary_text():
    counts = {}
    for status in STATUSES:
        counts[status] = 0
    for todo in TODOS:
        counts[todo["status"]] = counts[todo["status"]] + 1

    parts = []
    for status in STATUSES:
        parts.append(str(counts[status]) + " " + status)
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Hooks for the agent loop and the session file
# ---------------------------------------------------------------------------

def normalize_command(command):
    # "2>&1" only merges stderr into stdout, it never changes whether a command
    # passes, and models add it out of habit. Ignoring it keeps matching honest.
    return " ".join(command.replace("2>&1", " ").split())


def record_command_result(command, exit_code):
    # Called by the agent loop after every run_command, not by the model.
    # With a pipe, the exit code belongs to the LAST command (like head), not to
    # the test run, so it would be false evidence. It is not recorded.
    if "|" in command:
        return
    COMMAND_RESULTS[normalize_command(command)] = exit_code


def get_state():
    return copy_todos(TODOS)


def set_state(items):
    # Used when a saved session is resumed
    TODOS.clear()
    for item in items:
        TODOS.append(item)
    COMMAND_RESULTS.clear()


def todo_reminder():
    # For the loop's stop condition. Returns a message to send back to the model
    # while work is unfinished, or None when it is fine to stop.
    # "blocked" counts as finished: an honestly stuck list is a valid place to stop.
    unfinished = []
    for todo in TODOS:
        if todo["status"] == "pending" or todo["status"] == "in_progress":
            unfinished.append(todo)
    if len(unfinished) == 0:
        return None

    text = "Your todo list still has unfinished items:\n"
    for todo in unfinished:
        text = text + "- [" + todo["status"] + "] #" + str(todo["id"]) + " " + todo["title"]
        text = text + " (verify: " + todo["verification"] + ")\n"
    text = text + "Continue working through them, or mark an item blocked with a reason if you cannot proceed."
    return text


# ---------------------------------------------------------------------------
# The three tools
# ---------------------------------------------------------------------------

def add_todos(items):
    # Some models send the list as a JSON string instead of a list
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except Exception:
            pass
    if not isinstance(items, list) or len(items) == 0:
        return error("items must be a non-empty list of todos")
    if len(TODOS) + len(items) > MAX_TODOS:
        return error("a plan can have at most " + str(MAX_TODOS) + " todos. Merge small steps.")

    # Check every item first, so a bad one means nothing is added
    next_id = 1
    for todo in TODOS:
        if todo["id"] >= next_id:
            next_id = todo["id"] + 1

    new_todos = []
    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return error("item " + str(number) + " must be an object with title, description and verification")

        for field in ["title", "description", "verification"]:
            value = item.get(field)
            if not isinstance(value, str) or value.strip() == "":
                return error("item " + str(number) + " needs a non-empty '" + field + "'")

        verify_command = item.get("verify_command")
        if verify_command is not None:
            if not isinstance(verify_command, str):
                return error("item " + str(number) + ": verify_command must be a string")
            verify_command = normalize_command(verify_command)
            if verify_command == "":
                verify_command = None
            else:
                # One plain command, so its exit code can be trusted
                for symbol in ["|", ";", "&", ">", "<", "`", "$"]:
                    if symbol in verify_command:
                        return error("item " + str(number) + ": verify_command must be one plain command "
                                     "with no pipes, && or redirects, for example "
                                     "'python -m pytest tests/test_x.py'")

        # The model tends to re-add the same todo instead of updating it
        title = item["title"].strip()
        for other in TODOS + new_todos:
            if other["title"].lower() == title.lower():
                return error("a todo titled '" + title + "' already exists (id " + str(other["id"])
                             + "). Update it with mark_todo instead of adding it again.")

        new_todos.append({
            "id": next_id,
            "title": item["title"].strip(),
            "description": item["description"].strip(),
            "verification": item["verification"].strip(),
            "verify_command": verify_command,
            "status": "pending",
            "evidence": "",
        })
        next_id = next_id + 1

    for todo in new_todos:
        TODOS.append(todo)

    # Always send back the full list, so the model sees the whole plan
    return {"content": "Added " + str(len(new_todos)) + " todos", "summary": summary_text(),
            "todos": copy_todos(TODOS)}


def get_todos(status=None):
    if status is not None and status not in STATUSES:
        return error("status must be one of: " + ", ".join(STATUSES))

    chosen = []
    for todo in TODOS:
        if status is None or todo["status"] == status:
            chosen.append(todo)
    return {"summary": summary_text(), "todos": copy_todos(chosen)}


def find_todo(todo_id):
    try:
        todo_id = int(todo_id)
    except Exception:
        return None
    for todo in TODOS:
        if todo["id"] == todo_id:
            return todo
    return None


def mark_todo(todo_id, status, evidence=None):
    if status not in STATUSES:
        return error("status must be one of: " + ", ".join(STATUSES))

    todo = find_todo(todo_id)
    if todo is None:
        return error("no todo with id " + str(todo_id) + ". Call get_todos to see the ids.")

    if isinstance(evidence, str):
        evidence = evidence.strip()
    else:
        evidence = ""

    verified_note = ""
    if status == "completed":
        if evidence == "":
            return error("cannot mark completed without evidence. Do the check first, then call "
                         "mark_todo again with what you ran or saw (for example 'pytest exited 0').")

        command = todo["verify_command"]
        if command is not None:
            # The agent runs the check itself, right now. Trusting the model to have
            # run "the same" command fails in practice (cd prefixes, pipes, 2>&1),
            # and a fresh run always reflects the latest edit. It goes through
            # run_command, so the same sandbox and approval rules apply.
            outcome = json.loads(run_command(normalize_command(command), VERIFY_TIMEOUT))
            if "error" in outcome:
                return error("cannot mark completed: the verification command could not run ("
                             + outcome["error"] + "): " + command)
            record_command_result(command, outcome["exit_code"])
            if outcome["exit_code"] != 0:
                tail = (outcome["stdout"] + outcome["stderr"])[-800:]
                return error("cannot mark completed: the verification command exited "
                             + str(outcome["exit_code"]) + ". End of its output:\n" + tail
                             + "\nFix the problem first, then mark the todo again: " + command)
            verified_note = " (verified: " + command + " exited 0)"

    if status == "blocked" and evidence == "":
        return error("blocked needs a reason in 'evidence', so the user can see why you are stuck")

    todo["status"] = status
    if status == "completed" or status == "blocked":
        todo["evidence"] = evidence
    else:
        todo["evidence"] = ""

    return {"content": "Todo " + str(todo["id"]) + " is now " + status + verified_note, "summary": summary_text(),
            "todos": copy_todos(TODOS)}


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "add_todos",
            "description": (
                "Write your plan as todos. Call this first for any task with more than one "
                "step, before doing other work. One todo per sub-question or change. "
                "'verification' must be concrete and checkable, for example 'pytest "
                "tests/test_auth.py exits 0'. If a todo changes code, also set "
                "'verify_command' to the exact command that proves it works."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "description": "The todos to add",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "Short name, a few words"},
                                "description": {"type": "string", "description": "What needs to be done"},
                                "verification": {"type": "string", "description": "How anyone can check it is really done"},
                                "verify_command": {"type": "string", "description": "One plain command (no pipes, && or redirects) whose exit code 0 proves it (code changes)"},
                            },
                            "required": ["title", "description", "verification"],
                        },
                    },
                },
                "required": ["items"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mark_todo",
            "description": (
                "Update one todo's status as you go, not all at the end: in_progress when "
                "you start it, completed when it is verified. 'completed' needs evidence "
                "(what you ran or saw). If the todo has a verify_command, the agent runs it for "
                "you when you mark the todo completed, and the update is refused unless it "
                "exits 0, so fix the problem and mark it again. Use blocked, with the reason "
                "as evidence, if you cannot continue."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "todo_id": {"type": "integer", "description": "The id from the todo list"},
                    "status": {"type": "string", "enum": STATUSES},
                    "evidence": {"type": "string", "description": "Required for completed and blocked"},
                },
                "required": ["todo_id", "status"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_todos",
            "description": (
                "Show the current todo list with a status summary. Use it to re-check the "
                "plan after a long stretch of work or in a resumed session."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": STATUSES, "description": "Only show todos with this status"},
                },
                "required": [],
            },
        },
    },
]