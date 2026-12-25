"""The Files page: view and change the app's own source, safely.

A save is refused when the file would not even parse, and the previous
version is always copied to backups/ first, so any edit can be undone.
"""
from __future__ import annotations
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

SUFFIX = {".py", ".js", ".cjs", ".json", ".md", ".txt", ".css", ".html",
          ".bat", ".ps1", ".spec", ".csv"}
SKIP_DIRS = {"node_modules", ".venv", "venv", ".git", "__pycache__", "backups", "logs", "data",
             "dist", "build", ".cache", ".wwebjs_auth", ".wwebjs_cache", ".baileys_auth",
             "requests_history", "exports"}
SKIP_NAMES = {"package-lock.json", "requests.json", "polls.json", "polls_options.json",
              "seen_users.txt", "told_admin.txt", "arrival_sched.txt"}
MAX = 2_000_000


class FileError(Exception):
    pass


class Files:
    def __init__(self, base: Path):
        self.base = base.resolve()
        self.backups = self.base / "backups"

    # ------------------------------------------------------------ backups --
    def backup(self, p: Path) -> Path | None:
        """Copy a file to backups/<its path>/<time>; keep the newest 30."""
        if not p.exists():
            return None
        try:
            rel = p.resolve().relative_to(self.base)
        except ValueError:
            rel = Path(p.name)
        d = self.backups / rel
        d.mkdir(parents=True, exist_ok=True)
        to = d / f"{datetime.now():%Y%m%d-%H%M%S-%f}{p.suffix}"
        to.write_bytes(p.read_bytes())
        for old in sorted(x for x in d.iterdir() if x.is_file())[:-30]:
            old.unlink(missing_ok=True)
        return to

    def history(self, rel: str) -> list:
        d = self.backups / self._path(rel).relative_to(self.base)
        if not d.is_dir():
            return []
        return [{"id": x.name, "at": datetime.fromtimestamp(x.stat().st_mtime).isoformat("T", "seconds"),
                 "size": x.stat().st_size}
                for x in sorted((x for x in d.iterdir() if x.is_file()), reverse=True)]

    # -------------------------------------------------------------- files --
    def _allowed(self, rel: Path) -> bool:
        return (rel.suffix.lower() in SUFFIX and rel.name not in SKIP_NAMES
                and not rel.name.startswith(".env")
                and not any(x in SKIP_DIRS for x in rel.parts[:-1]))

    def _path(self, rel: str) -> Path:
        p = (self.base / str(rel)).resolve()
        try:
            r = p.relative_to(self.base)
        except ValueError:
            raise FileError("That file is outside the app folder.")
        if not self._allowed(r):
            raise FileError("This file cannot be edited here.")
        return p

    def tree(self) -> list:
        out = []
        for root, dirs, names in os.walk(self.base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for n in sorted(names):
                p = Path(root) / n
                rel = p.relative_to(self.base)
                if self._allowed(rel) and p.stat().st_size <= MAX:
                    out.append({"path": rel.as_posix(), "size": p.stat().st_size})
        return out

    def read(self, rel: str, version: str = "") -> dict:
        p = self._path(rel)
        if version:
            src = self.backups / p.relative_to(self.base) / Path(version).name
        else:
            src = p
        if not src.is_file():
            raise FileError("File not found.")
        b = src.read_bytes()
        try:
            text = b.decode("utf-8")
        except UnicodeDecodeError:
            raise FileError("This file is not UTF-8 text.")
        return {"path": rel, "text": text.replace("\r\n", "\n"),
                "hash": hashlib.sha1(b).hexdigest()}

    def check(self, p: Path, text: str) -> str:
        """'' when the file parses, else where it does not."""
        sfx = p.suffix.lower()
        if sfx in (".py", ".spec"):
            try:
                compile(text, p.name, "exec")
            except (SyntaxError, ValueError) as e:
                return f"Line {getattr(e, 'lineno', '?')}: {getattr(e, 'msg', e)}"
        elif sfx == ".json":
            try:
                json.loads(text)
            except ValueError as e:
                return str(e)
        elif sfx in (".js", ".cjs"):
            fd, tmp = tempfile.mkstemp(suffix=".cjs" if sfx == ".cjs" else ".mjs")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(text.encode("utf-8"))
                r = subprocess.run([os.getenv("NODE_EXE") or "node", "--check", tmp],
                                   capture_output=True, timeout=30,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if r.returncode:
                    err = r.stderr.decode("utf-8", "replace").replace(tmp, p.name)
                    return "\n".join(err.splitlines()[:5])
            except FileNotFoundError:
                return ""                    # no Node here: nothing to check with
            finally:
                os.unlink(tmp)
        return ""

    def save(self, rel: str, text: str, seen: str, create: bool = False) -> dict:
        p = self._path(rel)
        if create and p.exists():
            raise FileError("A file with that name already exists.")
        if not create and not p.exists():
            raise FileError("File not found.")
        text = text.replace("\r\n", "\n")
        if len(text) > MAX:
            raise FileError("The file is too large to save here.")
        if p.exists() and hashlib.sha1(p.read_bytes()).hexdigest() != seen:
            raise FileError("The file changed on disk since you opened it. Reload it first.")
        problem = self.check(p, text)
        if problem:
            raise FileError(f"Not saved, because the file has an error.\n{problem}")
        crlf = p.exists() and b"\r\n" in p.read_bytes()
        body = (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")
        self.backup(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".saving")
        tmp.write_bytes(body)
        tmp.replace(p)
        return {"hash": hashlib.sha1(body).hexdigest(),
                "live": rel.startswith("webapp/static/")}

    def delete(self, rel: str) -> None:
        p = self._path(rel)
        if not p.is_file():
            raise FileError("File not found.")
        self.backup(p)
        p.unlink()
