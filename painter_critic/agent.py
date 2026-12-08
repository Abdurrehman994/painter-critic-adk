"""Painter/Critic multi-agent system built with Google ADK.

Architecture (iterative refinement / generator-critic pattern):

    LoopAgent "painting_studio" (max_iterations = 30)
      ├── LlmAgent "painter"  -- draws with 7 canvas tools
      └── LlmAgent "critic"   -- looks at the image, writes feedback,
                                 calls ADK's built-in `exit_loop` to stop

Both agents *see* the canvas: a before_model_callback attaches the current
PNG as an image part (`types.Part` with `inline_data`) to every model request,
which LiteLLM converts into an OpenAI-style `image_url` message.
"""

from __future__ import annotations

import os
from pathlib import Path
import warnings

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.agents import LoopAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.lite_llm import LiteLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.tools import exit_loop
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from .canvas import CANVAS, CANVAS_SIZE, GRID_STEP, VIEW_SCALE
from .runlog import log
from .tools import HISTORY_KEY, PAINTER_TOOLS

load_dotenv()

# LoopAgent is deprecated in favour of Workflow in ADK 2.x but still supported
# in the pinned version (the assignment explicitly allows it).
warnings.filterwarnings("ignore", message=r".*LoopAgent is deprecated.*")

SUBJECT = os.getenv(
    "PAINT_SUBJECT",
    "A red wooden Finnish summer cottage (with a white door, white window"
    " frames and a dark roof) on the shore of a calm blue lake, surrounded by"
    " a few dark-green pine trees, under a warm orange-pink sunset sky with a"
    " low golden sun. The sun and the trees are reflected in the lake.",
)

MAX_ROUNDS = 30
MIN_ROUNDS_BEFORE_STOP = int(os.getenv("MIN_ROUNDS_BEFORE_STOP", "3"))
MAX_TOOL_CALLS_PER_ROUND = int(os.getenv("MAX_TOOL_CALLS_PER_ROUND", "40"))
HISTORY_IN_PROMPT = 60

_output_dir = Path(os.getenv("OUTPUT_DIR", "output"))


def set_output_dir(path: Path) -> None:
  global _output_dir
  _output_dir = path


# --------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------


def _require_env(name: str) -> str:
  value = os.getenv(name)
  if not value:
    raise SystemExit(
        f"Missing {name}: copy .env.example to .env and set {name} (or set"
        " LLM_PROVIDER to the endpoint you have a key for)."
    )
  return value


def build_model() -> LiteLlm:
  """Gemma 4 31B via an OpenAI-compatible endpoint (Lehmus or Bedrock)."""
  provider = os.getenv("LLM_PROVIDER", "bedrock").lower()
  if provider == "lehmus":
    model_id = os.getenv("LEHMUS_MODEL", "jwwqblcgkizlhxjjbkcp")
    api_base = os.getenv("LEHMUS_API_BASE", "https://api.lehmus-ai.oulu.fi/v1")
    api_key = _require_env("LEHMUS_API_KEY")
  elif provider == "bedrock":
    model_id = os.getenv("BEDROCK_MODEL", "google.gemma-4-31b")
    api_base = os.getenv(
        "BEDROCK_API_BASE",
        "https://bedrock-mantle.eu-central-1.api.aws/openai/v1",
    )
    api_key = _require_env("AWS_BEARER_TOKEN_BEDROCK")
  else:
    raise ValueError(f"Unknown LLM_PROVIDER {provider!r} (lehmus|bedrock)")
  return LiteLlm(
      model=f"openai/{model_id}",
      api_base=api_base,
      api_key=api_key,
      num_retries=3,
      timeout=300,
  )


# --------------------------------------------------------------------------
# Instructions (InstructionProviders so they can include live session state)
# --------------------------------------------------------------------------

_VIEW_NOTE = (
    f"The canvas is {CANVAS_SIZE}x{CANVAS_SIZE} pixels. (0,0) is the top-left"
    f" corner, ({CANVAS_SIZE - 1},{CANVAS_SIZE - 1}) the bottom-right; x grows"
    " to the right and y grows DOWNWARDS. Images of the canvas are shown"
    f" upscaled {VIEW_SCALE}x so details are visible."
)


def painter_instruction(ctx: ReadonlyContext) -> str:
  state = ctx.state
  round_no = state.get("round", 1)
  critique = state.get("critique")
  history = state.get(HISTORY_KEY, [])[-HISTORY_IN_PROMPT:]

  if critique:
    feedback = (
        "## Critic feedback on your previous round (act on it!)\n"
        f"{critique}\n\n"
        "Work through the Critic's numbered suggestions in order of"
        " importance. Keep what the Critic says works well; fix what it says"
        " is wrong by painting over those areas (later shapes cover earlier"
        " ones). Do NOT call fill_background unless the Critic explicitly"
        " asks you to start over."
    )
  else:
    feedback = (
        "## First round\n"
        "The canvas is blank. Plan the composition first (where is the"
        " horizon, the main object, the secondary objects?), then paint back"
        " to front: fill_background / sky, large background areas (water,"
        " ground, hills), the main subject, then foreground objects and"
        " finally small details. By the end of this round EVERY element of"
        " the subject should be on the canvas at least roughly."
    )

  history_text = "\n".join(history) if history else "(nothing drawn yet)"
  return f"""You are the PAINTER, a digital artist who draws pictures on a pixel canvas by calling drawing tools.

## Your subject
{SUBJECT}

## The canvas
{_VIEW_NOTE}
Before every step you are shown the CURRENT canvas with a magenta coordinate grid every {GRID_STEP} px and axis labels (in canvas coordinates) around the border. The grid and labels are only a measuring aid; they are not part of the drawing. Read coordinates off the grid so every shape lands exactly where you intend. After each tool call, look at the new image to verify the result.

## How to work
- This is round {round_no} of at most {MAX_ROUNDS}. In each round, a Critic reviews your canvas afterwards.
- Draw ONLY by calling your tools: fill_background, draw_rectangle, draw_ellipse, draw_polygon, draw_line, draw_arc, scatter_dots, and undo_last_steps (reverts the most recent drawing calls). You may call several tools in one step.
- Make roughly 6 to 30 drawing calls this round (hard limit {MAX_TOOL_CALLS_PER_ROUND}). Prefer shapes that cover many pixels; build up detail gradually.
- Use rich, specific colors (hex codes such as "#c0392b" are fine) and keep a coherent lighting/palette.
- LAYERING: every shape covers whatever is underneath it. Never draw a large shape (sky band, water, ground) over an area that already contains finished objects such as the house, trees or sun. If you must repaint the background, redraw the covered objects on top in the same round. After each step, check the image to make sure nothing you wanted to keep was covered. If a step damaged the picture, call undo_last_steps instead of painting over the damage. If the Critic reports a regression from your last round, undo the responsible calls (count them in your drawing history below) or carefully redraw what was lost.
- Add texture and curves with scatter_dots and draw_arc (e.g. grass, needles, ripples, sparkles), not only flat polygons.
- When you are finished with this round, STOP calling tools and reply with a short plain-text summary (2-5 sentences) of what you drew or changed and which Critic points you addressed.

{feedback}

## Your recent drawing operations (oldest first, for memory)
{history_text}
"""


def critic_instruction(ctx: ReadonlyContext) -> str:
  state = ctx.state
  round_no = state.get("round", 1)
  previous = state.get("critique") or "(this is the first review)"
  comparison = (
      "\n  3. the canvas as it was BEFORE this round (the previous round's"
      " result). Compare it with image 1 to see what changed, and to catch"
      " regressions: things that were there before but are now covered,"
      " missing or damaged."
      if round_no > 1
      else ""
  )
  return f"""You are the CRITIC, an experienced art teacher who reviews a digital drawing and coaches the Painter. You never draw yourself.

## The subject the Painter must depict
{SUBJECT}

## What you receive
{_VIEW_NOTE}
You receive images of the Painter's canvas after round {round_no} of at most {MAX_ROUNDS}:
  1. the drawing exactly as it is (judge the art on this one),
  2. the same drawing with a magenta grid every {GRID_STEP} px and canvas-coordinate labels (use it to give precise positions).{comparison}
The Painter can only use: fill_background, draw_rectangle, draw_ellipse, draw_polygon, draw_line, draw_arc, scatter_dots, and undo_last_steps (reverts the most recent drawing calls). Give suggestions that these tools can carry out.

## Your previous review (for continuity; check whether it was acted on)
{previous}

## Your task
Look carefully at the actual image. Evaluate composition, whether every element of the subject is present and recognizable, proportions and placement, colors and lighting (e.g. a real sunset gradient), depth, and detail/texture. Be honest and demanding, like a teacher grading a portfolio piece:
  - 0-3: elements missing or unrecognizable
  - 4-6: all elements present but flat, crude or with clear placement/color problems
  - 7-8: good, coherent picture with some remaining weaknesses
  - 9-10: polished, detailed, convincing illustration of the whole subject
A picture made only of flat, untextured geometric shapes cannot score above 8; 9-10 also needs texture or shading (e.g. grass, needles, ripples, light on water) and convincing reflections. While texture is missing, include at least one suggestion that adds it with scatter_dots or draw_arc. If something got damaged this round, you may suggest undo_last_steps.
Only describe what you actually SEE in the image, not what the Painter claims to have drawn. Then answer in EXACTLY this format:

ROUND {round_no} REVIEW
Score: <0-10>/10
Subject checklist (EVERY element named in the subject, one per line, re-checked in the image every round):
- <element>: present / missing / damaged
Regressions since the previous round:
- <anything that got covered, lost or worse, or "none">
What works well:
- <bullet points>
What should change:
- <bullet points describing concrete visual problems>
Suggestions for the next round (most important first, at most 5; restoring missing checklist items and fixing regressions comes first):
1. <one specific, actionable instruction: which element, which shape/tool, canvas coordinates, and colors>
2. ...
Decision: CONTINUE or STOP

## When to stop
Choose STOP only when every item of your subject checklist is present, the drawing depicts them clearly and attractively, there are no significant problems left, and your score is at least 9/10 (or the score has stayed at 8/10 without further improvement for three rounds in a row). Never STOP while any checklist item is missing or damaged. Do not stop before round {MIN_ROUNDS_BEFORE_STOP}.
If and only if your decision is STOP: write the full review first, then call the `exit_loop` tool. Never call `exit_loop` when your decision is CONTINUE.
"""


# --------------------------------------------------------------------------
# Callbacks
# --------------------------------------------------------------------------


def _image_part(png: bytes) -> types.Part:
  return types.Part(inline_data=types.Blob(mime_type="image/png", data=png))


# Canvas as it was when the current round started (the previous round's
# result); the Critic compares against it to spot regressions.
_previous_round_png: bytes | None = None


def painter_before_agent(callback_context: CallbackContext):
  """Starts a new round: bump the round counter, reset the tool budget."""
  global _previous_round_png
  round_no = callback_context.state.get("round", 0) + 1
  callback_context.state["round"] = round_no
  callback_context.state["tool_calls_this_round"] = 0
  _previous_round_png = CANVAS.critic_view_png() if round_no > 1 else None
  log(f"\n{'=' * 70}\n## ROUND {round_no}\n{'=' * 70}")
  return None


async def painter_after_agent(callback_context: CallbackContext):
  """Saves this round's canvas as round_NNN.png (on disk and as an artifact)."""
  round_no = callback_context.state.get("round", 1)
  filename = f"round_{round_no:03d}.png"
  path = _output_dir / filename
  CANVAS.save(path)
  await callback_context.save_artifact(
      filename, types.Part.from_bytes(data=CANVAS.png_bytes(), mime_type="image/png")
  )
  log(f"\n[system] Saved canvas after round {round_no}: {path.as_posix()}")
  return None


def painter_before_model(
    callback_context: CallbackContext, llm_request: LlmRequest
):
  """Lets the Painter see the current canvas (with coordinate grid)."""
  calls = callback_context.state.get("tool_calls_this_round", 0)
  llm_request.contents.append(
      types.Content(
          role="user",
          parts=[
              types.Part.from_text(
                  text=(
                      f"Current canvas (round {callback_context.state.get('round', 1)},"
                      f" {calls} drawing calls made so far this round), upscaled"
                      f" {VIEW_SCALE}x with a coordinate grid every {GRID_STEP} px:"
                  )
              ),
              _image_part(CANVAS.painter_view_png()),
          ],
      )
  )
  return None


def critic_before_model(
    callback_context: CallbackContext, llm_request: LlmRequest
):
  """Gives the Critic the actual rendered image (plus a gridded copy)."""
  round_no = callback_context.state.get("round", 1)
  log(f"\n[system] Critic receives the rendered image round_{round_no:03d}.png")
  parts = [
      types.Part.from_text(
          text=f"Image 1: the Painter's canvas after round {round_no}."
      ),
      _image_part(CANVAS.critic_view_png()),
      types.Part.from_text(
          text="Image 2: the same canvas with a coordinate grid."
      ),
      _image_part(CANVAS.painter_view_png()),
  ]
  if _previous_round_png is not None:
    parts += [
        types.Part.from_text(
            text=f"Image 3: the canvas before round {round_no} (for comparison)."
        ),
        _image_part(_previous_round_png),
    ]
  llm_request.contents.append(types.Content(role="user", parts=parts))
  return None


def painter_before_tool(
    tool: BaseTool, args: dict, tool_context: ToolContext
) -> dict | None:
  """Enforces a per-round drawing budget so a round cannot run forever."""
  calls = tool_context.state.get("tool_calls_this_round", 0) + 1
  tool_context.state["tool_calls_this_round"] = calls
  if calls > MAX_TOOL_CALLS_PER_ROUND:
    return {
        "status": "error",
        "error_message": (
            f"Drawing budget of {MAX_TOOL_CALLS_PER_ROUND} calls for this round"
            " is used up. Stop calling tools and write your round summary."
        ),
    }
  return None


# --------------------------------------------------------------------------
# Agents
# --------------------------------------------------------------------------


def build_root_agent(max_rounds: int = MAX_ROUNDS) -> LoopAgent:
  model = build_model()

  painter = LlmAgent(
      name="painter",
      model=model,
      description="Draws the subject on a 200x200 canvas using drawing tools.",
      instruction=painter_instruction,
      tools=PAINTER_TOOLS,
      # Only the current turn (the Critic's latest review + this round's own
      # tool calls) goes to the model; long-term memory comes from the
      # instruction (critique + drawing history) and from SEEING the canvas.
      include_contents="none",
      output_key="painter_summary",
      generate_content_config=types.GenerateContentConfig(temperature=0.4),
      before_agent_callback=painter_before_agent,
      after_agent_callback=painter_after_agent,
      before_model_callback=painter_before_model,
      before_tool_callback=painter_before_tool,
  )

  critic = LlmAgent(
      name="critic",
      model=model,
      description="Visually evaluates the canvas and gives actionable feedback.",
      instruction=critic_instruction,
      tools=[exit_loop],
      include_contents="none",
      output_key="critique",
      generate_content_config=types.GenerateContentConfig(temperature=0.2),
      before_model_callback=critic_before_model,
  )

  return LoopAgent(
      name="painting_studio",
      description="Painter and Critic take turns until the Critic stops.",
      sub_agents=[painter, critic],
      max_iterations=max_rounds,
  )


root_agent = build_root_agent()
