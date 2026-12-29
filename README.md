# Atomic Git Push

A global Antigravity plugin that keeps your Git history clean, readable, and safe across every project and session.

## What It Does

- **Commits part-by-part:** Splits unrelated edits into separate, focused commits instead of dumping everything into one giant commit.
- **Human-written commit messages:** Uses short, plain lowercase messages (no `feat:` or `fix:` prefixes, no capital letters, no trailing periods, and no AI attribution tags).
- **Never pushes silently:** Shows the exact list of commits and waits for your confirmation before running `git push`.
- **Unpushed changes reminder:** After finishing a coding task, asks if you want to commit and push any leftover changes so work isn't accidentally left behind.

## How It Works

The plugin combines three simple layers:

1. **Always-on rule (`rules/AGENTS.md`):** Tells the assistant to group related changes per commit, write short lowercase messages, never push without asking, and ask before ending a task with unpushed changes.
2. **Step-by-step workflow (`skills/atomic-git-push/SKILL.md`):** Guides the assistant to check `git status` and diffs first, skip secrets or temporary files, stage related files (or split unrelated edits inside a single file), commit each group in order, and push once at the end.
3. **Automatic safety hooks (`hooks.json` + `scripts/git_push_hooks.py`):**
   - Blocks bulk `git add .` / `git add -A` or `git commit -a` when changes span multiple unrelated folders.
   - Rejects commit messages that start with `feat:`/`fix:` prefixes, use capital letters, end with a period, exceed 72 characters, or include `Co-Authored-By:` trailers.
   - Blocks chaining `git commit` and `git push` together, blocks pushing when tracked changes are still uncommitted, and prompts you with the commit list before every `git push`.
   - Checks at the end of a task whether files changed without being committed/pushed and triggers a single reminder if needed (never nags on read-only chats).

## Commit Message Style

Good examples:
- `add retry logic to matcher`
- `fix null check in upload router`
- `extract csv parser helper`
- `update docker healthcheck`

Rejected examples:
- `feat: Add retry logic.` *(prefix, capital letter, trailing period)*
- `Comprehensive enhancement to improve robustness` *(capital letter, AI filler)*

## Requirements

- Antigravity
- `git` on your `PATH`
- Python 3 (`python`, `py -3`, or `python3` on your `PATH`)

## How to Install

Clone this repo directly into your global Antigravity plugins folder:

**Windows (PowerShell):**
```powershell
git clone https://github.com/muaazl/atomic-git-push.git "$env:USERPROFILE\.gemini\config\plugins\atomic-git-push"
```

**Linux / macOS:**
```bash
git clone https://github.com/muaazl/atomic-git-push.git ~/.gemini/config/plugins/atomic-git-push
```

Restart Antigravity (or start a new chat). The plugin turns on automatically for every project.

## How to Update

**Windows (PowerShell):**
```powershell
git -C "$env:USERPROFILE\.gemini\config\plugins\atomic-git-push" pull
```

**Linux / macOS:**
```bash
git -C ~/.gemini/config/plugins/atomic-git-push pull
```

## Turn Off or Uninstall

- **Turn off:** Open Antigravity **Plugins / Customizations** and toggle off **Atomic Git Push**.
- **Uninstall:** Delete the `atomic-git-push` folder inside your `.gemini/config/plugins/` directory.
