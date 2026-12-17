import os
import json
import shlex
import sys
import shutil
import subprocess

from dotenv import load_dotenv

load_dotenv()

# Commands may only touch files inside this folder (the repo the agent investigates)
WORKSPACE_ROOT = os.path.realpath(os.environ.get("WORKSPACE_ROOT", "."))

# Output caps so one command can never flood the context window
MAX_CHARS = 8000

# Test suites on big repos are slow, so the model may ask for more time, up to this
MAX_TIMEOUT = 300

# Commands that only read. They run without asking.
# Limitation: a test runner executes the repo's own code, so "read-only" is a
# teaching-grade label here, not a real guarantee.
READ_ONLY_COMMANDS = ["grep", "rg", "ls", "cat", "head", "tail", "wc", "pwd", "tree",
                      "pytest", "flake8", "pylint"]

# git is read-only only for these subcommands ("git push" must still ask)
READ_ONLY_GIT = ["log", "diff", "status", "blame", "show"]

# grep -r would search inside .env, so a recursive grep asks first.
# The grep tool skips .env files, and the prompt tells the model to use it.
RECURSIVE_GREP_FLAGS = ["--recursive", "--dereference-recursive", "--directories=recurse"]

# These rg flags make it search hidden files such as .env
RG_HIDDEN_FLAGS = ["--hidden", "--no-ignore", "-uu", "-uuu"]

# find is read-only unless it is told to run or delete something
DANGEROUS_FIND_FLAGS = ["-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprintf", "-fls"]

# Shell symbols that can write files, chain commands or hide a command inside another
SHELL_SYMBOLS = [">", "<", "|", ";", "&", "`", "$"]


def error(message):
    return json.dumps({"error": message})


def truncate(text):
    # Returns the (possibly shortened) text and whether it was cut
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS] + "\n[...truncated]", True
    return text, False


# ---------------------------------------------------------------------------
# Check 1: paths must stay inside the workspace
# ---------------------------------------------------------------------------

def path_is_allowed(path):
    # Same idea as Week 3's resolve_path: realpath follows ".." and symlinks
    full = os.path.realpath(os.path.join(WORKSPACE_ROOT, os.path.expanduser(path)))
    if full != WORKSPACE_ROOT and not full.startswith(WORKSPACE_ROOT + os.sep):
        return False
    # .env holds the API keys, so the agent must never read it
    # lower(): macOS ignores case, so ".ENV" is the same file as ".env"
    if os.path.basename(full).lower().startswith(".env"):
        return False
    return True


def find_bad_path(tokens):
    # Returns the first word that points outside the workspace, or None.
    # Limitation: this is a heuristic. Pipes, $(...) and environment variables can
    # hide a path from a word-by-word check, so it is a first defence, not the only one.
    for token in tokens:
        text = token
        if token.startswith("-"):
            # Flags like --file=/etc/passwd carry a path after the "="
            if "=" not in token:
                continue
            text = token.split("=", 1)[1]

        looks_like_path = "/" in text or text.startswith("~") or text.lower().startswith(".env")
        if ".." in text.split("/"):
            looks_like_path = True
        # A plain word like "link" can be a symlink pointing outside, so any word
        # that names something on disk is checked too
        if text != "" and os.path.lexists(os.path.join(WORKSPACE_ROOT, text)):
            looks_like_path = True
        if looks_like_path and not path_is_allowed(text):
            return token
    return None


# ---------------------------------------------------------------------------
# Check 2: read-only commands run, everything else asks
# ---------------------------------------------------------------------------

def is_read_only(command, tokens):
    # Anything with shell symbols could write or chain, so it is not read-only
    for symbol in SHELL_SYMBOLS:
        if symbol in command:
            return False

    first = tokens[0]

    if first == "git":
        # "git -C folder log" means "run log inside that folder". The folder was
        # already path-checked, so skip over it to find the real subcommand.
        rest = tokens[1:]
        if len(rest) >= 2 and rest[0] == "-C":
            rest = rest[2:]
        if len(rest) == 0 or rest[0] not in READ_ONLY_GIT:
            return False
        # --output=file makes git write its result to a file
        for token in rest:
            if token.startswith("--output"):
                return False
        return True

    if first == "grep":
        for token in tokens[1:]:
            if token in RECURSIVE_GREP_FLAGS:
                return False
            # Short flags can be combined, like -rn
            if token.startswith("-") and not token.startswith("--") and ("r" in token or "R" in token):
                return False

    if first == "rg":
        for token in tokens[1:]:
            if token in RG_HIDDEN_FLAGS:
                return False

    if first == "find":
        for token in tokens:
            if token in DANGEROUS_FIND_FLAGS:
                return False
        return True

    if first in ("python", "python3"):
        # "python -m pytest" runs tests. "python -c ..." can run anything, so it asks.
        return tokens[1:3] == ["-m", "pytest"] or tokens[1:3] == ["-m", "unittest"]

    return first in READ_ONLY_COMMANDS


def drop_stderr_merge(command):
    # "2>&1" only merges stderr into stdout, and both streams are returned
    # separately anyway. Dropping it stops a harmless habit from asking for approval.
    return command.replace(" 2>&1", "")


def strip_cd_prefix(command):
    # Models begin almost every command with "cd <repo> &&", even though each call
    # already starts in the repo root. Dropping the prefix keeps a plain test run
    # from needing a shell and an approval.
    # Limitation: only a cd to the repo root itself is understood.
    head, separator, tail = command.partition("&&")
    if separator == "":
        return command
    try:
        words = shlex.split(head)
    except ValueError:
        return command
    if len(words) == 2 and words[0] == "cd":
        folder = os.path.realpath(os.path.join(WORKSPACE_ROOT, os.path.expanduser(words[1])))
        if folder == WORKSPACE_ROOT:
            return tail.strip()
    return command


def clean_command(command):
    return drop_stderr_merge(strip_cd_prefix(command))


def command_is_read_only(command):
    # Lets the agent loop know whether a command needed approval
    command = clean_command(command)
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    return len(tokens) > 0 and is_read_only(command, tokens)


def ask_approval(title, preview):
    # The ONE human gate for the whole project. run_command, write_file and
    # edit_file all call this, so every risky action is approved the same way.
    # "preview" is the exact command or diff the person is saying yes to.
    print("\nWARNING: " + title)
    print(preview)
    try:
        answer = input("Allow this? [y/N]: ")
    except EOFError:
        # No keyboard attached (for example piped input): safest answer is no
        return False
    return answer.strip().lower() == "y"


# ---------------------------------------------------------------------------
# Running the command
# ---------------------------------------------------------------------------

def execute(command, tokens, use_shell, timeout):
    # Each call is a fresh process: cd, variables and background jobs do not carry over

    # On a Mac only "python3" may exist, so "python" gives "command not found".
    # In that case run the same Python that runs this agent (it has pytest etc.).
    # The recorded command text stays as the model wrote it.
    if shutil.which("python") is None:
        if tokens[0] == "python":
            tokens = [sys.executable] + tokens[1:]
        if command.startswith("python "):
            command = '"' + sys.executable + '" ' + command[len("python "):]

    try:
        if use_shell:
            # A human approved this exact string, and approved commands often need
            # shell features (">", "&&"), so only here the shell is used.
            result = subprocess.run(command, shell=True, capture_output=True, text=True,
                                    timeout=timeout, cwd=WORKSPACE_ROOT)
        else:
            result = subprocess.run(tokens, capture_output=True, text=True,
                                    timeout=timeout, cwd=WORKSPACE_ROOT)
    except subprocess.TimeoutExpired:
        return error("command timed out after " + str(timeout) + " seconds and was killed. "
                     "Try a narrower command, or pass a larger timeout.")
    except FileNotFoundError:
        return error("command not found: " + tokens[0])
    except Exception as e:
        return error("could not run the command: " + str(e))

    stdout, cut_out = truncate(result.stdout)
    stderr, cut_err = truncate(result.stderr)

    # exit_code is how the model knows it worked: 0 means success, anything else failure
    return json.dumps({
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": result.returncode,
        "truncated": cut_out or cut_err,
    })


def run_command(command, timeout=10):
    try:
        timeout = int(timeout)
    except Exception:
        return error("timeout must be a whole number of seconds")
    timeout = max(1, min(timeout, MAX_TIMEOUT))

    if not isinstance(command, str) or command.strip() == "":
        return error("command must be a non-empty string")
    command = clean_command(command)

    try:
        tokens = shlex.split(command)
    except ValueError as e:
        return error("could not read the command (" + str(e) + "). Check the quotes.")
    if len(tokens) == 0:
        return error("command must be a non-empty string")

    bad = find_bad_path(tokens)
    if bad is not None:
        return error("blocked: '" + bad + "' points outside the workspace or at a .env file. "
                     "Use paths inside the project folder.")

    if is_read_only(command, tokens):
        return execute(command, tokens, False, timeout)

    if not ask_approval("the agent wants to run a command that may write, delete, or install:", "    " + command):
        return error("blocked: the user declined this exact command. Do not retry it. "
                     "Try a read-only alternative, or explain why it is needed.")

    return execute(command, tokens, True, timeout)


RUN_COMMAND_SCHEMA = {
    "type": "function",
    "function": {
        "name": "run_command",
        "description": (
            "Run a shell command in the workspace and return stdout, stderr and exit_code. "
            "To search file contents prefer the grep tool: recursive grep -r asks for approval. "
            "Use it to find files, inspect history (git log/diff), run tests and "
            "linters, or make a change. Read-only commands run immediately. Commands that "
            "write, delete or install pause for human approval: expect that pause, it is "
            "not a failure. exit_code 0 means success. Each call starts fresh in the repo root, "
            "so never use cd. Pipes, &&, ; and redirects such as 2>&1 also pause for "
            "approval, so use plain commands. Raise timeout for slow test suites."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run"},
                "timeout": {"type": "integer", "description": "Seconds before it is killed. Default 10"},
            },
            "required": ["command"],
        },
    },
}
