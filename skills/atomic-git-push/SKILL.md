---
name: atomic-git-push
description: >-
  Split uncommitted work into logical, self-contained commits with concise
  lowercase human-written messages, then safely run a single git push. Use
  whenever committing changes, organizing a messy working tree, preparing a
  branch for push, or when asked to commit part-by-part and push.
---

# Atomic Git Push

Commit each logical unit of work separately with concise lowercase messages,
then push once at the end after confirmation.

## Workflow

1. **Inspect git state**
   - Run `git status --short`, `git diff --stat`, and `git diff --cached --stat`.
   - Check the current branch and upstream state:
     `git rev-list --left-right --count @{u}...HEAD` (or verify whether an
     upstream branch exists yet with `git rev-parse --abbrev-ref @{u}`).

2. **Guard against secrets, junk, and pre-staged edits**
   - Scan `git status --short` for secrets (`.env`, API keys, tokens,
     credentials) or junk/temp artifacts (logs, scratch outputs, build caches).
     Never stage sensitive or questionable files silently; flag them to the
     user.
   - Respect any files the user already intentionally pre-staged before
     adding more changes.

3. **Read diffs and cluster into logical commits**
   - Inspect `git diff` (and new untracked file contents) so grouping is based
     on actual changes, not just filenames.
   - Group tightly coupled files together into one self-contained commit (for
     example, a schema + service + endpoint + its unit test).
   - Separate unrelated fixes, refactors, config changes, dependency updates,
     and documentation into their own commits.
   - Order commits cleanly (e.g., schema/core -> implementation -> tests/docs,
     or feature by feature).

4. **Split mixed edits inside a single file (non-interactive)**
   - If one file contains genuinely unrelated changes, never run interactive
     `git add -p`.
   - Instead, stage cleanly using a targeted diff patch piped to
     `git apply --cached` (or stage full files when edits belong together).

5. **Write concise lowercase commit messages**
   - Rules: plain lowercase only, 3 to 10 words, `<= 72` chars, imperative
     mood, no trailing period, no conventional prefixes (`feat:`, `fix:`,
     `chore:`, `docs:`, etc.), no AI buzzwords, and no `Co-Authored-By`
     trailers.
   - Good:
     - `add retry logic to matcher`
     - `fix null check in upload router`
     - `extract csv parser helper`
     - `update docker healthcheck`
   - Bad:
     - `feat: Add retry logic to matcher.` (prefix, capital, period)
     - `Comprehensive enhancement to improve matcher robustness` (AI filler)
     - `update files` (too vague)

6. **Commit part-by-part, then push separately**
   - Stage explicit file paths per commit (`git add path/a path/b`), then
     commit (`git commit -m "your lowercase message"`).
   - Never use bulk `git add .` / `git add -A` or `git commit -a` across mixed
     unrelated areas.
   - Never chain `git commit` and `git push` in one command.
   - Keep read-only checks (`git status`, `git diff`, `git log`) inside the sandbox.
   - On Windows, if the sandbox blocks `.git/index.lock` writes, run `git add` / `git commit` with `BypassSandbox: true`.

7. **Verify and push once**
   - Check `git status --short` and `git log --oneline @{u}..HEAD` (or local
     unpushed commits).
   - Confirm push permission with the user, then run a single `git push` (or
     `git push -u origin <branch>` if setting upstream for the first time).
   - Never pass `--force`, `--force-with-lease`, or `--no-verify`. If push is
     rejected or fails, stop and report the exact output.
   - Always run `git push` directly with `BypassSandbox: true` as its own separate
     final command (do not waste an initial sandboxed attempt that is blocked
     from network and credential-helper access), while keeping read-only git
     inspection commands sandboxed.

8. **Summarize clearly**
   - List each commit created (`<short-sha> <message> (<N> files)`) and the
     push result.
