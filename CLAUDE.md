# CLAUDE.md

## Waiting and writing files

- Never `sleep N` in the foreground to poll a log, a process, a CI run or a subagent. Start a job longer than about a minute (a test suite, a benchmark) with the Bash tool's `run_in_background` and keep working; the harness wakes you when it exits. For a pull request or CI run, use `gh pr checks --watch` or `gh event listen` in the background instead of a sleep loop. To wait for a condition, use one Monitor until-loop.
- Create and append files with the Write and Edit tools, not `cat > file <<'EOF'`, `cat >>` or `python3 - <<'EOF'` patch scripts.
