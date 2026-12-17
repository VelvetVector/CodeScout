# Code Scout Rules

## Tools
- Prefer grep and list_definitions over reading whole files
- Read only the lines you need with read_file (start_line, read_lines)
- If grep returns only docs or changelogs, narrow the path to the source folder (e.g. src/)

## Planning
- Plan with add_todos before editing any code
- Every code-change todo needs a verify_command (the exact test command)
- Make the smallest fix that solves the problem. Do not refactor unrelated code.

## Reporting
- Cite code as file:line (e.g. src/flask/app.py:1145)
- Say which command verified the fix and its exit code
- If you could not verify, say so plainly
