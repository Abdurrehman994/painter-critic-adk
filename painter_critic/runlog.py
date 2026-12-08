"""Tiny run logger: echoes to the console and appends to the conversation log."""

from __future__ import annotations

from pathlib import Path

_log_path: Path | None = None


def open_log(path: Path, header: str) -> None:
  global _log_path
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(header + "\n", encoding="utf-8")
  _log_path = path


def log(text: str = "") -> None:
  print(text, flush=True)
  if _log_path is not None:
    with _log_path.open("a", encoding="utf-8") as f:
      f.write(text + "\n")
