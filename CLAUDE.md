# CLAUDE.md

## Waiting and writing files

Counted from this repo's Claude Code session transcripts (one source, not repeated measurements). No sessions ran here in the week to 2026-12-25,
so the numbers below are all-time upper bounds: those sessions predate the per-call start marker, and
approval and idle time are mixed into them.

- Never `sleep N` in the foreground to poll a log, a process, a CI run or a subagent. Start a job longer than
  about a minute (a test suite, a benchmark) with the Bash tool's `run_in_background` and keep working; the
  harness wakes you when it exits. For a pull request or CI run, use `gh pr checks --watch` or
  `gh event listen` in the background instead of a sleep loop. To wait for a condition, use one Monitor
  until-loop. Foreground sleeps took 1.7 h across 129 calls.
- Create and append files with the Write and Edit tools, not `cat > file <<'EOF'`, `cat >>` or
  `python3 - <<'EOF'` patch scripts. 24 heredoc Bash calls that ran no build or test took over 120 s each,
  6.4 h in total.
