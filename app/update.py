"""Update this installation from its git remote (settings page button). Only fixed git/pip commands run; nothing from the browser reaches a shell.
shortcut: needs a git clone (not a ZIP); the restart loop lives in start.cmd (exit code 75)."""
import contextlib, os, shutil, sqlite3, subprocess, sys, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESTART = 75

def _find_git():
    """PATH first; a Git installed minutes ago by install.cmd is not on this process's PATH until the next login."""
    return shutil.which("git") or next((x for x in (os.path.expandvars(r"%ProgramFiles%\Git\cmd\git.exe"), os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe")) if os.path.exists(x)), "")

def _git(*a, timeout=60):
    return subprocess.run([_find_git(), *a], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})

def available() -> str:
    """'' when updating works here, otherwise the reason."""
    if os.environ.get("RENDER"):
        return "cloud"
    if not _find_git():
        return "no-git"
    if not (ROOT / ".git").exists():
        return "no-repo"
    return ""

def status() -> dict:
    why = available()
    if why:
        return {"ok": False, "why": why}
    cur = _git("log", "-1", "--format=%h|%s|%cI").stdout.strip().split("|", 2)
    out = {"ok": True, "commit": cur[0] if cur else "", "subject": cur[1] if len(cur) > 1 else "", "date": cur[2] if len(cur) > 2 else "",
           "launcher": bool(os.environ.get("AIC_LAUNCHER"))}
    f = _git("fetch", "--quiet", timeout=60)
    if f.returncode:
        return {**out, "error": (f.stderr or f.stdout).strip()[:300] or "git fetch failed"}
    behind = _git("rev-list", "--count", "HEAD..@{u}")
    if behind.returncode:
        return {**out, "error": behind.stderr.strip()[:300] or "no upstream branch"}
    out["behind"] = int(behind.stdout.strip() or 0)
    out["incoming"] = _git("log", "HEAD..@{u}", "--format=%s", "-n", "15").stdout.strip().splitlines()
    out["dirty"] = bool(_git("status", "--porcelain", "--untracked-files=no").stdout.strip())
    return out

def snapshot() -> str:
    """Copy the database into data/backups before the code changes (new code may migrate it); the newest 7 are kept."""
    from . import db
    src = db.DATA / "app.db"
    if not src.exists():
        return ""
    d = db.DATA / "backups"; d.mkdir(exist_ok=True)
    dst = d / time.strftime("app-%Y%m%d-%H%M%S.db")
    with contextlib.closing(sqlite3.connect(src)) as a, contextlib.closing(sqlite3.connect(dst)) as b:
        a.backup(b)
    for old in sorted(d.glob("app-*.db"))[:-7]:
        old.unlink(missing_ok=True)
    return str(dst)

def apply() -> dict:
    why = available()
    if why:
        raise RuntimeError(why)
    snapshot()
    p = _git("pull", "--ff-only", timeout=180)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[:400] or "git pull failed")
    pip = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"], cwd=ROOT, capture_output=True, text=True, timeout=600)
    if pip.returncode:
        raise RuntimeError("pip install failed: " + pip.stderr.strip()[-300:])
    restarting = bool(os.environ.get("AIC_LAUNCHER"))
    if restarting:
        from . import backup
        threading.Timer(1.5, lambda: (backup.push(), os._exit(RESTART))).start()
    return {"restarting": restarting, "log": p.stdout.strip()[-400:]}
