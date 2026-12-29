#!/usr/bin/env python3
"""Antigravity lifecycle hooks for the atomic-git-push plugin.

Handles PreInvocation, PreToolUse (run_command), and Stop events using stdlib
only. Always fails open (exit 0, prints {}) on non-git paths or errors.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(feat|fix|chore|docs|style|refactor|perf|test|build|ci|revert)(\([^)]*\))?!?:",
    re.IGNORECASE,
)
AI_TRAILER_RE = re.compile(r"(?im)(co-authored-by:|generated\s+(by|with)\b)")
ASKED_PUSH_RE_1 = re.compile(r"(?i)(\bpush\b|\bcommit\b).{0,80}\?")
ASKED_PUSH_RE_2 = re.compile(
    r"(?i)(want me to|should i|would you like me to|shall i).{0,60}\b(commit|push)\b"
)

GLOBAL_ARG_FLAGS = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
}
GLOBAL_NO_ARG_FLAGS = {
    "--no-pager",
    "-p",
    "--paginate",
    "-P",
    "--bare",
    "--no-replace-objects",
    "--literal-pathspecs",
    "--glob-pathspecs",
    "--noglob-pathspecs",
    "--icase-pathspecs",
    "--no-optional-locks",
    "--no-lazy-fetch",
    "--version",
    "-v",
    "--help",
    "-h",
    "--exec-path",
    "--html-path",
    "--man-path",
    "--info-path",
}

COMMIT_VALUE_FLAGS = {
    "-m",
    "--message",
    "-F",
    "--file",
    "-C",
    "--reuse-message",
    "-c",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--author",
    "--date",
    "--cleanup",
    "-u",
    "--untracked-files",
    "--pathspec-from-file",
    "-t",
    "--template",
}

BULK_PATHSPECS = {".", "*", ":/", ":."}


def run_git(args: List[str], cwd: str, timeout: float = 3.0) -> Tuple[int, str, str]:
    """Run git with --no-optional-locks and without spawning a console window."""
    kwargs: Dict[str, Any] = {
        "cwd": cwd,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(["git", "--no-optional-locks", *args], **kwargs)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except Exception:
        return -1, "", ""


def _resolve_initial_cwd(payload: Dict[str, Any]) -> Optional[str]:
    candidates: List[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(cwd.strip())
    ws = payload.get("workspacePaths")
    if isinstance(ws, list):
        for item in ws:
            if isinstance(item, str) and item.strip():
                candidates.append(item.strip())
    for cand in candidates:
        if os.path.isdir(cand):
            return cand
    return None


def _unquote_porcelain(token: str) -> str:
    token = token.strip()
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        inner = token[1:-1]
        inner = (
            inner.replace(r'\"', '"')
            .replace(r"\\", "\\")
            .replace(r"\t", "\t")
            .replace(r"\n", "\n")
        )
        return inner
    return token


def _parse_porcelain_path(raw_path: str) -> str:
    """Extract destination path from a porcelain v1 status entry."""
    if " -> " in raw_path:
        # Handle quoted or unquoted rename targets: `old -> new`
        in_quote = False
        escaped = False
        for idx in range(len(raw_path) - 3):
            ch = raw_path[idx]
            if escaped:
                escaped = False
                continue
            if ch == "\\" and in_quote:
                escaped = True
                continue
            if ch == '"':
                in_quote = not in_quote
                continue
            if not in_quote and raw_path.startswith(" -> ", idx):
                return _unquote_porcelain(raw_path[idx + 4 :])
    return _unquote_porcelain(raw_path)


def get_git_snapshot(cwd: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return normalized git state for cwd, or None if not inside a git repo."""
    if not cwd or not os.path.isdir(cwd):
        return None

    rc, out, _ = run_git(["rev-parse", "--show-toplevel"], cwd)
    if rc != 0 or not out.strip():
        return None

    repo_root = os.path.normpath(out.strip())
    repo_key = os.path.normcase(repo_root)

    rc_rem, out_rem, _ = run_git(["remote"], repo_root)
    has_remote = rc_rem == 0 and bool(out_rem.strip())

    rc_st, status_stdout, _ = run_git(
        ["status", "--porcelain=v1", "--untracked-files=normal"], repo_root
    )
    if rc_st != 0:
        return None

    staged_or_tracked: List[str] = []
    untracked: List[str] = []
    for line in status_stdout.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        path = _parse_porcelain_path(line[3:])
        if not path:
            continue
        if xy == "??":
            untracked.append(path)
        else:
            staged_or_tracked.append(path)

    all_paths = staged_or_tracked + untracked

    rc_head, out_head, _ = run_git(["rev-parse", "--verify", "HEAD"], repo_root)
    head_sha = out_head.strip() if rc_head == 0 else ""

    rc_br, out_br, _ = run_git(["symbolic-ref", "--short", "HEAD"], repo_root)
    branch = out_br.strip() if rc_br == 0 and out_br.strip() else "HEAD"

    unpushed_lines: List[str] = []
    rc_up, out_up, _ = run_git(
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo_root
    )
    if rc_up == 0 and out_up.strip():
        rc_log, out_log, _ = run_git(["log", "--oneline", "@{u}..HEAD"], repo_root)
        if rc_log == 0:
            unpushed_lines = [ln for ln in out_log.splitlines() if ln.strip()]
    elif has_remote and head_sha:
        rc_log, out_log, _ = run_git(
            ["log", "--oneline", "HEAD", "--not", "--remotes"], repo_root
        )
        if rc_log == 0:
            unpushed_lines = [ln for ln in out_log.splitlines() if ln.strip()]

    ahead = len(unpushed_lines)
    fp_raw = f"{head_sha}\n{ahead}\n{status_stdout}"
    fingerprint = hashlib.sha256(fp_raw.encode("utf-8", errors="replace")).hexdigest()

    return {
        "repo_root": repo_root,
        "repo_key": repo_key,
        "has_remote": has_remote,
        "staged_or_tracked": staged_or_tracked,
        "untracked": untracked,
        "all_paths": all_paths,
        "head_sha": head_sha,
        "branch": branch,
        "unpushed_lines": unpushed_lines,
        "ahead": ahead,
        "dirty_count": len(all_paths),
        "fingerprint": fingerprint,
    }


def _top_level_areas(paths: List[str]) -> List[str]:
    areas: List[str] = []
    seen = set()
    for raw in paths:
        norm = raw.replace("\\", "/")
        if norm.startswith("./"):
            norm = norm[2:]
        is_dir = norm.endswith("/")
        norm = norm.rstrip("/")
        area = norm.split("/", 1)[0] if ("/" in norm or is_dir) else "<root>"
        if area not in seen:
            seen.add(area)
            areas.append(area)
    return areas


def _state_file_path(payload: Dict[str, Any]) -> Path:
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return Path(art_dir.strip()) / "scratch" / ".atomic_git_push_state.json"
    return Path(tempfile.gettempdir()) / ".atomic_git_push_state.json"


def _load_state(path: Path) -> Dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(path: Path, state: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".atomic_git_push_", suffix=".tmp", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        pass


def _state_key(payload: Dict[str, Any], repo_key: str) -> str:
    conv_id = str(payload.get("conversationId") or "default")
    return f"{conv_id}::{repo_key}"


def _extract_response_text(value: Any, *, key_name: str = "") -> List[str]:
    """Collect text fields from transcript message structures, excluding thinking."""
    if key_name in {"thinking", "thought", "tool_calls"}:
        return []
    if isinstance(value, str):
        return [value]
    out: List[str] = []
    if isinstance(value, list):
        for item in value:
            out.extend(_extract_response_text(item))
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in {"thinking", "thought", "tool_calls"}:
                continue
            if k in {"response", "text", "content", "message", "parts"} or key_name in {
                "response",
                "text",
                "content",
                "message",
                "parts",
            }:
                out.extend(_extract_response_text(v, key_name=k))
    return out


def _already_asked_about_push(transcript_path: Any) -> bool:
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return False
    p = Path(transcript_path.strip())
    if not p.is_file():
        return False
    try:
        size = p.stat().st_size
        offset = max(0, size - 65536)
        with p.open("rb") as fh:
            if offset > 0:
                fh.seek(offset)
            raw = fh.read()
        if offset > 0 and b"\n" in raw:
            raw = raw.split(b"\n", 1)[1]
        lines = raw.decode("utf-8", errors="replace").splitlines()
    except Exception:
        return False

    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        if entry.get("tool_calls"):
            continue
        text = "\n".join(_extract_response_text(entry))
        if not text:
            continue
        return bool(ASKED_PUSH_RE_1.search(text) or ASKED_PUSH_RE_2.search(text))
    return False


def handle_pre_invocation(payload: Dict[str, Any]) -> Dict[str, Any]:
    if payload.get("invocationNum", 0) != 0:
        return {}
    cwd = _resolve_initial_cwd(payload)
    snap = get_git_snapshot(cwd)
    if not snap:
        return {}

    state_path = _state_file_path(payload)
    state = _load_state(state_path)
    key = _state_key(payload, snap["repo_key"])
    entry = state.get(key) if isinstance(state.get(key), dict) else {}
    entry["start_fingerprint"] = snap["fingerprint"]
    state[key] = entry
    _save_state(state_path, state)
    return {}


def handle_stop(payload: Dict[str, Any]) -> Dict[str, Any]:
    if payload.get("continuationActive"):
        return {}
    term = payload.get("terminationReason")
    if term not in ("", "NO_TOOL_CALL", None):
        return {}
    if payload.get("fullyIdle") is False:
        return {}

    cwd = _resolve_initial_cwd(payload)
    snap = get_git_snapshot(cwd)
    if not snap or not snap["has_remote"]:
        return {}
    if snap["dirty_count"] == 0 and snap["ahead"] == 0:
        return {}

    state_path = _state_file_path(payload)
    state = _load_state(state_path)
    key = _state_key(payload, snap["repo_key"])
    entry = state.get(key) if isinstance(state.get(key), dict) else {}

    if entry.get("start_fingerprint") == snap["fingerprint"]:
        return {}
    if entry.get("last_prompted_fingerprint") == snap["fingerprint"]:
        return {}

    if _already_asked_about_push(payload.get("transcriptPath")):
        entry["last_prompted_fingerprint"] = snap["fingerprint"]
        state[key] = entry
        _save_state(state_path, state)
        return {}

    entry["last_prompted_fingerprint"] = snap["fingerprint"]
    state[key] = entry
    _save_state(state_path, state)

    parts: List[str] = []
    if snap["staged_or_tracked"]:
        parts.append(f"{len(snap['staged_or_tracked'])} modified/staged")
    if snap["untracked"]:
        parts.append(f"{len(snap['untracked'])} untracked")
    if snap["ahead"] > 0:
        parts.append(f"{snap['ahead']} unpushed commit(s)")
    summary = ", ".join(parts)

    return {
        "decision": "continue",
        "reason": (
            f"Uncommitted or unpushed git changes remain from this task ({summary}). "
            "Briefly ask the user if they want you to commit these changes part-by-part "
            "(using the atomic-git-push skill) and push them. Do not commit or push until they confirm."
        ),
    }


def split_command_segments(cmd: str) -> List[str]:
    """Split a shell command on ;, &&, ||, |, and newlines outside quotes."""
    segments: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    i = 0
    n = len(cmd)

    while i < n:
        ch = cmd[i]
        if quote == "'":
            if ch == "'":
                if i + 1 < n and cmd[i + 1] == "'":
                    buf.append("''")
                    i += 2
                    continue
                quote = None
            buf.append(ch)
            i += 1
        elif quote == '"':
            if ch == "`" and i + 1 < n:
                buf.append(cmd[i : i + 2])
                i += 2
                continue
            if ch == "\\":
                k = 0
                while i + k < n and cmd[i + k] == "\\":
                    k += 1
                if i + k < n and cmd[i + k] == '"':
                    if k % 2 == 1:
                        buf.append(cmd[i : i + k + 1])
                        i += k + 1
                        continue
                    buf.append(cmd[i : i + k + 1])
                    quote = None
                    i += k + 1
                    continue
                buf.append(cmd[i : i + k])
                i += k
                continue
            if ch == '"':
                quote = None
            buf.append(ch)
            i += 1
        else:
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
                i += 1
            elif ch == "`" and i + 1 < n:
                buf.append(cmd[i : i + 2])
                i += 2
            elif cmd.startswith("&&", i) or cmd.startswith("||", i):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 2
            elif ch in (";", "|", "\n", "\r"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 1
            else:
                buf.append(ch)
                i += 1

    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def tokenize_windows_safe(segment: str) -> List[str]:
    """Tokenize a single shell command segment without eating Windows backslashes."""
    tokens: List[str] = []
    i = 0
    n = len(segment)

    while i < n:
        while i < n and segment[i].isspace():
            i += 1
        if i >= n:
            break

        chars: List[str] = []
        quote: Optional[str] = None
        has_token = False

        while i < n:
            ch = segment[i]
            if quote is None:
                if ch.isspace():
                    break
                has_token = True
                if ch in ("'", '"'):
                    quote = ch
                    i += 1
                elif ch == "`" and i + 1 < n:
                    chars.append(segment[i + 1])
                    i += 2
                else:
                    chars.append(ch)
                    i += 1
            elif quote == "'":
                has_token = True
                if ch == "'":
                    if i + 1 < n and segment[i + 1] == "'":
                        chars.append("'")
                        i += 2
                    else:
                        quote = None
                        i += 1
                else:
                    chars.append(ch)
                    i += 1
            else:
                has_token = True
                if ch == "`" and i + 1 < n:
                    nxt = segment[i + 1]
                    if nxt == "n":
                        chars.append("\n")
                    elif nxt == "r":
                        chars.append("\r")
                    elif nxt == "t":
                        chars.append("\t")
                    else:
                        chars.append(nxt)
                    i += 2
                elif ch == "\\":
                    k = 0
                    while i + k < n and segment[i + k] == "\\":
                        k += 1
                    if i + k < n and segment[i + k] == '"':
                        chars.append("\\" * (k // 2))
                        if k % 2 == 1:
                            chars.append('"')
                            i += k + 1
                        else:
                            quote = None
                            i += k + 1
                    else:
                        chars.append("\\" * k)
                        i += k
                elif ch == '"':
                    quote = None
                    i += 1
                else:
                    chars.append(ch)
                    i += 1

        if has_token:
            tokens.append("".join(chars))
    return tokens


def _resolve_dir(base_cwd: str, raw_target: str) -> Optional[str]:
    if not raw_target or raw_target == "-":
        return None
    expanded = os.path.expanduser(raw_target)
    candidate = expanded if os.path.isabs(expanded) else os.path.join(base_cwd, expanded)
    norm = os.path.normpath(candidate)
    return norm if os.path.isdir(norm) else None


def _update_cwd_from_tokens(
    tokens: List[str], current_cwd: str, dir_stack: List[str]
) -> str:
    if not tokens:
        return current_cwd
    cmd = tokens[0].lower()
    if cmd in {"cd", "chdir", "sl", "set-location", "pushd"}:
        target: Optional[str] = None
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            low = tok.lower()
            if cmd == "cd" and low == "/d":
                i += 1
                continue
            if cmd in {"sl", "set-location"} and low in {"-path", "-literalpath"}:
                if i + 1 < len(tokens):
                    target = tokens[i + 1]
                break
            if tok.startswith("-") and cmd in {"sl", "set-location"}:
                i += 1
                continue
            target = tok
            break
        if target:
            resolved = _resolve_dir(current_cwd, target)
            if resolved:
                if cmd == "pushd":
                    dir_stack.append(current_cwd)
                return resolved
    elif cmd == "popd" and dir_stack:
        prev = dir_stack.pop()
        if os.path.isdir(prev):
            return prev
    return current_cwd


def _is_git_executable(token: str) -> bool:
    cleaned = token.lstrip("(")
    base = os.path.basename(cleaned.replace("\\", "/")).lower()
    return base in {"git", "git.exe", "git.cmd", "git.bat"}


def _parse_git_invocation(
    tokens: List[str], effective_cwd: str
) -> Optional[Dict[str, Any]]:
    idx = 0
    if idx < len(tokens) and tokens[idx] == "&":
        idx += 1
    if idx >= len(tokens) or not _is_git_executable(tokens[idx]):
        return None
    idx += 1

    git_cwd = effective_cwd
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            break
        if not tok.startswith("-") or tok == "-":
            break

        # Handle `--flag=value`
        if "=" in tok:
            flag_name, flag_val = tok.split("=", 1)
            if flag_name in GLOBAL_ARG_FLAGS or flag_name == "--exec-path":
                if flag_name == "-C":
                    resolved = _resolve_dir(git_cwd, flag_val)
                    if resolved:
                        git_cwd = resolved
                idx += 1
                continue

        if tok in GLOBAL_ARG_FLAGS:
            if idx + 1 < len(tokens):
                if tok == "-C":
                    resolved = _resolve_dir(git_cwd, tokens[idx + 1])
                    if resolved:
                        git_cwd = resolved
                idx += 2
                continue
            idx += 1
            continue

        # Handle attached short flags like `-Csubdir` or `-ckey=val`
        if tok.startswith("-C") and len(tok) > 2:
            resolved = _resolve_dir(git_cwd, tok[2:])
            if resolved:
                git_cwd = resolved
            idx += 1
            continue
        if tok.startswith("-c") and len(tok) > 2:
            idx += 1
            continue

        if tok in GLOBAL_NO_ARG_FLAGS:
            idx += 1
            continue

        # Unknown global flag: skip safely
        idx += 1

    if idx >= len(tokens):
        return None

    subcommand = tokens[idx].lower()
    sub_args = tokens[idx + 1 :]
    return {"subcommand": subcommand, "args": sub_args, "git_cwd": git_cwd}


def _check_git_add(inv: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    args: List[str] = inv["args"]
    if any(a in {"--help", "-h", "--dry-run", "-n"} for a in args):
        return None

    is_bulk = False
    after_double_dash = False
    for tok in args:
        if tok == "--" and not after_double_dash:
            after_double_dash = True
            continue
        if not after_double_dash and tok.startswith("-"):
            if tok in {"-A", "--all", "-u", "--update"}:
                is_bulk = True
                break
            if not tok.startswith("--") and any(c in tok[1:] for c in ("A", "u")):
                is_bulk = True
                break
            continue
        norm = tok.replace("\\", "/")
        while norm.endswith("/") and len(norm) > 1:
            norm = norm[:-1]
        if norm.startswith("./") and len(norm) > 2:
            norm = norm[2:]
        if norm in BULK_PATHSPECS or norm == "./":
            is_bulk = True
            break

    if not is_bulk:
        return None

    snap = get_git_snapshot(inv["git_cwd"])
    if not snap:
        return None

    areas = _top_level_areas(snap["all_paths"])
    if len(snap["all_paths"]) >= 4 and len(areas) >= 2:
        area_preview = ", ".join(areas[:5]) + ("..." if len(areas) > 5 else "")
        return {
            "decision": "deny",
            "reason": (
                f"Bulk `git add` blocked across mixed changes ({len(snap['all_paths'])} files "
                f"across {len(areas)} areas: {area_preview}). Stage related files explicitly "
                "per commit using the atomic-git-push skill."
            ),
        }
    return None


def _extract_commit_flags(args: List[str], git_cwd: str) -> Tuple[bool, Optional[str]]:
    """Parse git commit args for -a/--all and message text (-m / -F)."""
    has_all = False
    messages: List[str] = []
    msg_file: Optional[str] = None

    i = 0
    n = len(args)
    while i < n:
        tok = args[i]
        if tok == "--":
            break

        if tok in {"-a", "--all"}:
            has_all = True
            i += 1
            continue

        if tok in {"-m", "--message"}:
            if i + 1 < n:
                messages.append(args[i + 1])
                i += 2
                continue
            i += 1
            continue

        if tok.startswith("--message="):
            messages.append(tok.split("=", 1)[1])
            i += 1
            continue

        if tok in {"-F", "--file"}:
            if i + 1 < n:
                msg_file = args[i + 1]
                i += 2
                continue
            i += 1
            continue

        if tok.startswith("--file="):
            msg_file = tok.split("=", 1)[1]
            i += 1
            continue

        if tok in COMMIT_VALUE_FLAGS:
            i += 2
            continue

        # Combined short flags such as `-am`, `-sam`, `-am"msg"`, `-m"msg"`
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            j = 1
            consumed_next = False
            while j < len(tok):
                ch = tok[j]
                if ch == "a":
                    has_all = True
                    j += 1
                elif ch == "m":
                    rest = tok[j + 1 :]
                    if rest:
                        messages.append(rest)
                    elif i + 1 < n:
                        messages.append(args[i + 1])
                        consumed_next = True
                    break
                elif ch == "F":
                    rest = tok[j + 1 :]
                    if rest:
                        msg_file = rest
                    elif i + 1 < n:
                        msg_file = args[i + 1]
                        consumed_next = True
                    break
                elif ch in {"C", "c", "u", "t"}:
                    if j + 1 >= len(tok) and i + 1 < n:
                        consumed_next = True
                    break
                else:
                    j += 1
            i += 2 if consumed_next else 1
            continue

        i += 1

    full_msg = "\n\n".join(m for m in messages if m)
    if not full_msg and msg_file and msg_file != "-":
        try:
            fpath = Path(
                msg_file if os.path.isabs(msg_file) else os.path.join(git_cwd, msg_file)
            )
            if fpath.is_file() and fpath.stat().st_size <= 65536:
                full_msg = fpath.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass

    return has_all, (full_msg if full_msg.strip() else None)


def _check_git_commit(inv: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    args: List[str] = inv["args"]
    if any(a in {"--help", "-h"} for a in args):
        return None

    has_all, full_msg = _extract_commit_flags(args, inv["git_cwd"])

    if has_all:
        snap = get_git_snapshot(inv["git_cwd"])
        if snap:
            tracked = snap["staged_or_tracked"]
            areas = _top_level_areas(tracked)
            if len(tracked) >= 4 and len(areas) >= 2:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Bulk `git commit -a` blocked across mixed tracked changes ({len(tracked)} "
                        f"files across {len(areas)} areas). Stage and commit each logical group "
                        "explicitly using the atomic-git-push skill."
                    ),
                }

    if not full_msg:
        return None

    lines = [
        ln.strip()
        for ln in full_msg.splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    subject = lines[0] if lines else ""

    violations: List[str] = []
    if subject:
        if CONVENTIONAL_PREFIX_RE.match(subject):
            violations.append("no conventional commit prefixes (feat:/fix:/chore:/...)")
        if subject != subject.lower():
            violations.append("must be all lowercase")
        if subject.endswith("."):
            violations.append("no trailing period")
        if len(subject) > 72:
            violations.append(f"subject too long ({len(subject)} > 72 chars)")

    if AI_TRAILER_RE.search(full_msg):
        violations.append("no Co-Authored-By or AI attribution trailers")

    if violations:
        return {
            "decision": "deny",
            "reason": (
                f"Commit message rejected ({'; '.join(violations)}). "
                "Use a concise, plain lowercase human-written message like "
                "`add retry logic to matcher`."
            ),
        }
    return None


def _check_git_push(
    inv: Dict[str, Any], all_invocations: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    args: List[str] = inv["args"]
    if any(a in {"--dry-run", "-n", "--help", "-h"} for a in args):
        return None

    if any(other["subcommand"] in {"add", "commit"} for other in all_invocations):
        return {
            "decision": "deny",
            "reason": (
                "Never chain `git add`/`git commit` with `git push` in one command. "
                "Commit part-by-part first, then run `git push` as its own separate command."
            ),
        }

    snap = get_git_snapshot(inv["git_cwd"])
    if not snap:
        return None

    if snap["staged_or_tracked"]:
        return {
            "decision": "deny",
            "reason": (
                f"Cannot push with {len(snap['staged_or_tracked'])} uncommitted modified/staged "
                "file(s). Commit remaining changes part-by-part first using the atomic-git-push skill."
            ),
        }

    if snap["untracked"] and snap["ahead"] == 0:
        return {
            "decision": "deny",
            "reason": (
                f"Cannot push with 0 commits ahead and {len(snap['untracked'])} untracked file(s). "
                "Stage and commit relevant files part-by-part first."
            ),
        }

    if snap["ahead"] > 0:
        commits = snap["unpushed_lines"][:15]
        extra = snap["ahead"] - len(commits)
        listing = "\n".join(commits)
        if extra > 0:
            listing += f"\n... and {extra} more"
        reason = f"Push {snap['ahead']} commit(s) from branch '{snap['branch']}':\n{listing}"
    else:
        reason = f"Push branch '{snap['branch']}' to remote."

    if snap["untracked"]:
        reason += f"\n(Note: {len(snap['untracked'])} untracked file(s) present in working tree.)"

    return {"decision": "force_ask", "reason": reason}


def handle_pre_tool_use(payload: Dict[str, Any]) -> Dict[str, Any]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return {}

    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {}
    cmd_line = args.get("CommandLine")
    if not isinstance(cmd_line, str) or not cmd_line.strip():
        return {}

    effective_cwd = _resolve_initial_cwd(payload) or os.getcwd()
    dir_stack: List[str] = []
    invocations: List[Dict[str, Any]] = []

    for seg in split_command_segments(cmd_line):
        tokens = tokenize_windows_safe(seg)
        if not tokens:
            continue
        inv = _parse_git_invocation(tokens, effective_cwd)
        if inv is not None:
            invocations.append(inv)
        effective_cwd = _update_cwd_from_tokens(tokens, effective_cwd, dir_stack)

    if not invocations:
        return {}

    force_ask_result: Optional[Dict[str, Any]] = None
    for inv in invocations:
        sub = inv["subcommand"]
        res: Optional[Dict[str, Any]] = None
        if sub == "add":
            res = _check_git_add(inv)
        elif sub == "commit":
            res = _check_git_commit(inv)
        elif sub == "push":
            res = _check_git_push(inv, invocations)

        if res:
            if res.get("decision") == "deny":
                return res
            if force_ask_result is None:
                force_ask_result = res

    return force_ask_result or {}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            print("{}")
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            print("{}")
            return 0

        event = payload.get("hookEventName", "")
        if event == "PreInvocation":
            result = handle_pre_invocation(payload)
        elif event == "Stop":
            result = handle_stop(payload)
        elif event == "PreToolUse":
            result = handle_pre_tool_use(payload)
        else:
            result = {}

        print(json.dumps(result if isinstance(result, dict) else {}, ensure_ascii=False))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
