"""Runs the Painter/Critic loop once and records everything it produces.

Usage:
    python main.py                      # up to 30 rounds, output/run_<timestamp>/
    python main.py --max-rounds 5 --output output/test

All turn-taking happens inside ADK's LoopAgent: this script sends ONE message
to the runner and only consumes the resulting event stream for logging.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import math
from pathlib import Path

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types
from PIL import Image, ImageDraw

from painter_critic import agent as studio
from painter_critic.canvas import CANVAS
from painter_critic.runlog import log, open_log

APP_NAME = "painter_critic"
USER_ID = "student"


def _short(value, limit: int = 300) -> str:
  text = json.dumps(value, ensure_ascii=False, default=str)
  return text if len(text) <= limit else text[: limit - 3] + "..."


def log_event(event) -> None:
  """Writes one ADK event (text, tool call or tool result) to the log."""
  if not event.content or not event.content.parts:
    return
  for part in event.content.parts:
    if part.thought:
      continue
    if part.text and part.text.strip():
      log(f"\n[{event.author}]\n{part.text.strip()}")
    elif part.function_call:
      fc = part.function_call
      log(f"[{event.author} -> tool] {fc.name}({_short(fc.args)})")
    elif part.function_response:
      fr = part.function_response
      log(f"[tool -> {event.author}] {fr.name}: {_short(fr.response)}")


def make_contact_sheet(out_dir: Path) -> Path | None:
  """Combines all round images into one overview image."""
  frames = sorted(out_dir.glob("round_*.png"))
  if not frames:
    return None
  cols = min(5, len(frames))
  rows = math.ceil(len(frames) / cols)
  tile, pad, label = 200, 8, 18
  sheet = Image.new(
      "RGB",
      (cols * (tile + pad) + pad, rows * (tile + pad + label) + pad),
      "white",
  )
  draw = ImageDraw.Draw(sheet)
  for i, frame in enumerate(frames):
    x = pad + (i % cols) * (tile + pad)
    y = pad + (i // cols) * (tile + pad + label)
    draw.text((x, y), frame.stem, fill="black")
    sheet.paste(Image.open(frame).convert("RGB"), (x, y + label))
  path = out_dir / "progression.png"
  sheet.save(path)
  return path


async def run(max_rounds: int, out_dir: Path) -> None:
  out_dir.mkdir(parents=True, exist_ok=True)
  studio.set_output_dir(out_dir)
  CANVAS.reset()
  started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
  open_log(
      out_dir / "conversation_log.md",
      f"# Painter/Critic conversation log\n\nStarted: {started}\n\n"
      f"Subject: {studio.SUBJECT}\n",
  )

  root_agent = studio.build_root_agent(max_rounds=max_rounds)
  runner = InMemoryRunner(agent=root_agent, app_name=APP_NAME)
  session = await runner.session_service.create_session(
      app_name=APP_NAME, user_id=USER_ID
  )

  prompt = (
      f"Please paint the following subject on the 200x200 canvas: {studio.SUBJECT}"
  )
  log(f"\n[user]\n{prompt}")

  stopped_by_critic = False
  async for event in runner.run_async(
      user_id=USER_ID,
      session_id=session.id,
      new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
      run_config=RunConfig(max_llm_calls=3000),
  ):
    log_event(event)
    if event.actions and event.actions.escalate:
      stopped_by_critic = True

  final = await runner.session_service.get_session(
      app_name=APP_NAME, user_id=USER_ID, session_id=session.id
  )
  rounds = final.state.get("round", 0)
  CANVAS.save(out_dir / "final.png")
  sheet = make_contact_sheet(out_dir)
  reason = (
      "the Critic called exit_loop"
      if stopped_by_critic
      else f"the maximum of {max_rounds} rounds was reached"
  )
  log(f"\n{'=' * 70}\n## FINISHED after {rounds} round(s): {reason}.")
  log(f"Images: {out_dir.as_posix()}/round_*.png, final.png")
  if sheet:
    log(f"Progression overview: {sheet.as_posix()}")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument(
      "--max-rounds",
      type=int,
      default=studio.MAX_ROUNDS,
      help="LoopAgent max_iterations (default 30)",
  )
  parser.add_argument(
      "--output",
      type=Path,
      default=Path("output") / f"run_{datetime.now():%Y%m%d_%H%M%S}",
      help="directory for round images and the conversation log",
  )
  args = parser.parse_args()
  asyncio.run(run(args.max_rounds, args.output))


if __name__ == "__main__":
  main()
