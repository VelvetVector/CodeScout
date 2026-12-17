# Code Scout: Week 4 project overview (CSOT 2026 GenAI/Agentic track)

## What it is
A terminal coding agent. Given a task ("fix this bug"), it explores a real repo (e.g. Flask), plans with a todo list, edits code behind human approval, and verifies the fix by running tests. Model: OpenRouter via the `openai` SDK (`nvidia/nemotron-3.5-lightning:free`). Key in `.env` (`OPENROUTER_API_KEY`), target repo in `.env` (`WORKSPACE_ROOT`).

## Owner's code-style rules (follow when editing)
Plain functions (only exception: required `Agent`/`REPLAgent` classes), short flat files, simple names and loops, minimal type hints, comments explain WHY, try/except only around network/file loading, print progress, no async/logging/config/CLI libs, no extra features. Explain async/decorators if used (he does not know them). `SUBMISSION.md` must be written by him, never by Claude.

## File structure
```
Project/
  agent.py        Agent (loop, dispatch, model call, chat+save), REPLAgent (terminal), main() reads sys.argv
  sessions.py     save/load/list sessions in .agent/sessions/<id>.json (messages + todos); loads AGENTS.md into system prompt
  AGENTS.md       user-editable rules (tool preference, planning, file:line citations)
  tools/exec.py   run_command + ask_approval(title, preview) = the ONE shared approval gate
  tools/search.py grep, list_definitions (AST outline of a .py file)
  tools/plan.py   add_todos, get_todos, mark_todo; verification enforcement
  tools/files.py  read_file, list_files, write_file, edit_file (last two show diff, need approval)
  test_agent.py   38 checks with a scripted fake model, no API key needed
  .env.example  .gitignore (.env, .agent/, target_repo/*)  requirements.txt (openai, python-dotenv)  target_repo/
```
Run: `python agent.py "task"` (one-shot) | `python agent.py` (REPL, offers recent sessions) | `python agent.py --session ID ["task"]`.

## How it works
- `agent.py` does `os.chdir(project dir)`, loads `.env`, then imports tools (they read `WORKSPACE_ROOT` at import).
- Loop: call model, run tool calls via `dispatch`, append results, repeat (max 40 steps). Free-model 429s retried (waits 2/5/10s).
- `dispatch` returns JSON strings, records every `run_command` exit code in `plan.COMMAND_RESULTS`, and clears those after any successful edit/write (verification must re-run after the last change).
- STOP RULE: if the model answers with text while `plan.todo_reminder()` shows pending/in_progress todos, it is sent back (max 3 nags, then answer returned with a WARNING).
- `chat()` always saves the session (history + todos), no rollback; `repair_history` drops a half-finished tool-call group after Ctrl+C.

## Safety design
- Path sandbox: `os.path.realpath` inside `WORKSPACE_ROOT`; `.env*` always blocked; symlinks escaping are blocked.
- `run_command`: timeout (default 10s, max 300), output truncated at 8000 chars. Read-only allowlist runs immediately (grep, rg, ls, cat, head, tail, wc, pwd, tree, pytest, flake8, pylint, `python -m pytest/unittest`, git log/diff/status/blame/show, find without -exec/-delete). Everything else, and any shell symbol (`> < | ; & $` backtick), asks y/n showing the exact command. Enter/EOF = no. A declined action tells the model not to retry it.
- `write_file`/`edit_file` use the same `ask_approval` with the diff.
- Todo rules: `completed` needs evidence; if a todo has `verify_command`, that exact command must have run with exit 0; `blocked` needs a reason. Statuses: pending, in_progress, completed, blocked.
- Prompt-injection stance: system prompt says repo text is data, not instructions.

## Capabilities to test (README checklist)
1. `run_command` is sandboxed, times out, rejects outside paths (`cat /etc/passwd`, `../`, `.env`).
2. Read-only commands run without prompt; destructive/unknown ones (`rm`, `git push`, `pip install`, edits) pause for y/n with exact command or diff.
3. Todo tool exists; loop cannot finish while todos are unfinished.
4. Code-change todo only completes after its verify command exits 0.
5. Search + read tools work on a big repo (grep, list_definitions, read_file windows).
6. All three run modes work; `--session` resumes with history and todos.
7. `AGENTS.md` is loaded and followed.
8. At least one approval prompt seen in a live run.
9. Final graded task: one complex real bug in a large repo (Flask), live with a real model.

## Status
Sandbox-tested with a scripted fake model (38/38). Builds 1-3 also passed on the owner's Mac. NOT yet tested: live OpenRouter run, real Flask bug. Known limits: history never trimmed, exact-string command matching, approved `sed -i` doesn't clear recorded results, approval uses `input()` (no TUI), free model may struggle with 10 tools. Broad `grep` returns the first 50 matches alphabetically (docs first), so narrow `path`.
