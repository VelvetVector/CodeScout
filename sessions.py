import os
import json
import uuid
from datetime import datetime

# Sessions are saved next to this file's project, not inside the target repo
SESSIONS_DIR = ".agent/sessions"


def build_system_prompt(base_prompt):
    # Rules the user edits live in AGENTS.md, so they are added here instead of
    # being hard-coded. Limitation: read at startup and on resume, not mid-run.
    for path in ("AGENTS.md", ".agent/AGENTS.md"):
        if os.path.isfile(path):
            try:
                with open(path, "r") as f:
                    rules = f.read()
            except Exception as e:
                print("Could not read", path, ":", e)
                continue
            print("Loaded project rules from", path)
            return base_prompt + "\n\n## Project rules (AGENTS.md)\n" + rules
    print("No AGENTS.md found, using the base prompt only")
    return base_prompt


def now():
    return datetime.now().isoformat(timespec="seconds")


def new_session(base_prompt):
    session_id = uuid.uuid4().hex[:6]
    session = {
        "id": session_id,
        "title": "Untitled",
        "created_at": now(),
        "updated_at": now(),
        "todos": [],
        "messages": [{"role": "system", "content": build_system_prompt(base_prompt)}],
    }
    print("Started new session", session_id)
    return session


def session_path(session_id):
    return os.path.join(SESSIONS_DIR, session_id + ".json")


def save_session(session):
    # Whole file rewritten each time (simple, not fast)
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    session["updated_at"] = now()
    try:
        with open(session_path(session["id"]), "w") as f:
            json.dump(session, f, indent=2)
    except Exception as e:
        print("Could not save session:", e)
        return
    print("Saved session", session["id"], "-", len(session["messages"]), "messages,",
          len(session["todos"]), "todos")


def read_session(session_id):
    # Returns the session dict, or None if it is missing or broken
    try:
        with open(session_path(session_id), "r") as f:
            session = json.load(f)
    except Exception as e:
        print("Could not load session", session_id, ":", e)
        return None
    if "todos" not in session:
        session["todos"] = []
    return session


def load_session(session_id):
    session = read_session(session_id)
    if session is not None:
        print("Resumed session", session_id, "-", session["title"])
    return session


def list_sessions():
    # Newest first
    sessions = []
    if not os.path.isdir(SESSIONS_DIR):
        return sessions
    for name in os.listdir(SESSIONS_DIR):
        if name.endswith(".json"):
            session = read_session(name[:-5])
            if session is not None:
                sessions.append(session)
    sessions.sort(key=lambda s: s["updated_at"], reverse=True)
    return sessions
