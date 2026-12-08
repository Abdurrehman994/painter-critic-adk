"""Drawing tools available to the Painter agent.

Every tool draws many pixels at once (shapes, lines, dot clusters) so each call
makes visible progress. Coordinates are canvas pixels: (0, 0) is the top-left
corner, (199, 199) the bottom-right corner, x grows to the right, y grows down.
"""

from __future__ import annotations

import random

from google.adk.tools.tool_context import ToolContext

from .canvas import CANVAS, parse_color

HISTORY_KEY = "draw_history"


def _record(tool_context: ToolContext, description: str) -> dict:
  CANVAS.operation_count += 1
  round_no = tool_context.state.get("round", 0)
  history = list(tool_context.state.get(HISTORY_KEY, []))
  history.append(f"r{round_no}: {description}")
  tool_context.state[HISTORY_KEY] = history
  return {"status": "success", "result": description}


def _error(message: str) -> dict:
  return {"status": "error", "error_message": message}


def _colors(*colors: str) -> list[tuple[int, int, int] | None]:
  return [parse_color(c) if c else None for c in colors]


def fill_background(color: str, tool_context: ToolContext) -> dict:
  """Fills the ENTIRE canvas with one color, erasing everything drawn so far.

  Use this only at the very start of a drawing or to restart from scratch.

  Args:
    color: CSS color name (e.g. "skyblue") or hex code (e.g. "#87ceeb").
  """
  try:
    (rgb,) = _colors(color)
  except ValueError as e:
    return _error(str(e))
  CANVAS.push_undo()
  CANVAS.draw.rectangle([0, 0, CANVAS.size, CANVAS.size], fill=rgb)
  return _record(tool_context, f"fill_background({color})")


def draw_rectangle(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    fill_color: str,
    tool_context: ToolContext,
    outline_color: str = "",
    outline_width: int = 1,
) -> dict:
  """Draws an axis-aligned filled rectangle between two corner points.

  Good for walls, windows, doors, ground strips, sky bands, water.

  Args:
    x1: Left edge x (0-199).
    y1: Top edge y (0-199).
    x2: Right edge x (0-199).
    y2: Bottom edge y (0-199).
    fill_color: Fill color name or hex code. Use "" for no fill (outline only).
    outline_color: Optional outline color; "" for no outline.
    outline_width: Outline thickness in pixels.
  """
  try:
    fill, outline = _colors(fill_color, outline_color)
  except ValueError as e:
    return _error(str(e))
  box = [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
  CANVAS.push_undo()
  CANVAS.draw.rectangle(
      box, fill=fill, outline=outline, width=max(1, int(outline_width))
  )
  return _record(
      tool_context, f"draw_rectangle({box}, fill={fill_color or 'none'})"
  )


def draw_ellipse(
    center_x: int,
    center_y: int,
    radius_x: int,
    radius_y: int,
    fill_color: str,
    tool_context: ToolContext,
    outline_color: str = "",
    outline_width: int = 1,
) -> dict:
  """Draws a filled ellipse or circle (radius_x == radius_y gives a circle).

  Good for the sun or moon, tree crowns, clouds, bushes, rocks, round windows.

  Args:
    center_x: x of the center (0-199).
    center_y: y of the center (0-199).
    radius_x: Horizontal radius in pixels.
    radius_y: Vertical radius in pixels.
    fill_color: Fill color name or hex code. Use "" for no fill.
    outline_color: Optional outline color; "" for no outline.
    outline_width: Outline thickness in pixels.
  """
  try:
    fill, outline = _colors(fill_color, outline_color)
  except ValueError as e:
    return _error(str(e))
  rx, ry = abs(radius_x), abs(radius_y)
  box = [center_x - rx, center_y - ry, center_x + rx, center_y + ry]
  CANVAS.push_undo()
  CANVAS.draw.ellipse(
      box, fill=fill, outline=outline, width=max(1, int(outline_width))
  )
  return _record(
      tool_context,
      f"draw_ellipse(center=({center_x},{center_y}), radii=({rx},{ry}),"
      f" fill={fill_color or 'none'})",
  )


def draw_polygon(
    points: list[int],
    fill_color: str,
    tool_context: ToolContext,
    outline_color: str = "",
) -> dict:
  """Draws a filled polygon through a list of points.

  Good for roofs (triangles), pine trees, mountains, hills, boats, reflections.

  Args:
    points: Flat list of coordinates [x1, y1, x2, y2, x3, y3, ...] with at
      least 3 points (6 numbers). Example triangle: [60, 100, 100, 60, 140, 100].
    fill_color: Fill color name or hex code.
    outline_color: Optional outline color; "" for no outline.
  """
  if len(points) < 6 or len(points) % 2:
    return _error(
        "points must be a flat list [x1, y1, x2, y2, ...] with at least 3"
        " points (an even count of at least 6 numbers)."
    )
  try:
    fill, outline = _colors(fill_color, outline_color)
  except ValueError as e:
    return _error(str(e))
  xy = [(int(points[i]), int(points[i + 1])) for i in range(0, len(points), 2)]
  CANVAS.push_undo()
  CANVAS.draw.polygon(xy, fill=fill, outline=outline)
  return _record(tool_context, f"draw_polygon({xy}, fill={fill_color})")


def draw_line(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: str,
    tool_context: ToolContext,
    width: int = 2,
) -> dict:
  """Draws a straight line of the given thickness.

  Good for tree trunks, branches, horizon lines, fences, window frames,
  ripples on water and light rays.

  Args:
    x1: Start x (0-199).
    y1: Start y (0-199).
    x2: End x (0-199).
    y2: End y (0-199).
    color: Line color name or hex code.
    width: Thickness in pixels (1-20).
  """
  try:
    (rgb,) = _colors(color)
  except ValueError as e:
    return _error(str(e))
  width = min(max(1, int(width)), 20)
  CANVAS.push_undo()
  CANVAS.draw.line([(x1, y1), (x2, y2)], fill=rgb, width=width)
  return _record(
      tool_context, f"draw_line(({x1},{y1})->({x2},{y2}), {color}, w={width})"
  )


def draw_arc(
    center_x: int,
    center_y: int,
    radius_x: int,
    radius_y: int,
    start_angle: int,
    end_angle: int,
    color: str,
    tool_context: ToolContext,
    width: int = 2,
) -> dict:
  """Draws a curved line: part of an ellipse outline.

  Angles are in degrees, 0 = right (3 o'clock), increasing CLOCKWISE
  (90 = bottom, 180 = left, 270 = top). Good for hill tops, smiles, bird
  wings, waves, crescent edges and other curves.

  Args:
    center_x: x of the ellipse center.
    center_y: y of the ellipse center.
    radius_x: Horizontal radius in pixels.
    radius_y: Vertical radius in pixels.
    start_angle: Start angle in degrees.
    end_angle: End angle in degrees.
    color: Line color name or hex code.
    width: Thickness in pixels (1-20).
  """
  try:
    (rgb,) = _colors(color)
  except ValueError as e:
    return _error(str(e))
  rx, ry = abs(radius_x), abs(radius_y)
  box = [center_x - rx, center_y - ry, center_x + rx, center_y + ry]
  width = min(max(1, int(width)), 20)
  CANVAS.push_undo()
  CANVAS.draw.arc(box, start_angle, end_angle, fill=rgb, width=width)
  return _record(
      tool_context,
      f"draw_arc(center=({center_x},{center_y}), radii=({rx},{ry}),"
      f" {start_angle}->{end_angle}deg, {color})",
  )


def scatter_dots(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: str,
    count: int,
    tool_context: ToolContext,
    dot_radius: int = 1,
) -> dict:
  """Scatters small dots randomly inside a rectangular region.

  Good for texture: stars in the sky, snowflakes, grass, flowers, leaves,
  sparkles on water.

  Args:
    x1: Left edge of the region.
    y1: Top edge of the region.
    x2: Right edge of the region.
    y2: Bottom edge of the region.
    color: Dot color name or hex code.
    count: Number of dots (1-300).
    dot_radius: Radius of each dot in pixels (0 = single pixel, max 4).
  """
  try:
    (rgb,) = _colors(color)
  except ValueError as e:
    return _error(str(e))
  left, right = sorted((x1, x2))
  top, bottom = sorted((y1, y2))
  count = min(max(1, int(count)), 300)
  r = min(max(0, int(dot_radius)), 4)
  CANVAS.push_undo()
  rng = random.Random(f"{left},{top},{right},{bottom},{color},{count}")
  for _ in range(count):
    x, y = rng.randint(left, right), rng.randint(top, bottom)
    if r == 0:
      CANVAS.draw.point((x, y), fill=rgb)
    else:
      CANVAS.draw.ellipse([x - r, y - r, x + r, y + r], fill=rgb)
  return _record(
      tool_context,
      f"scatter_dots([{left},{top},{right},{bottom}], {color}, n={count})",
  )


def undo_last_steps(steps: int, tool_context: ToolContext) -> dict:
  """Reverts the most recent drawing operations, restoring the canvas.

  Use this when a recent shape covered or damaged something that should have
  stayed (e.g. a sky band painted over the house). Undo goes back across
  rounds too, one drawing call per step; see your drawing history to count.

  Args:
    steps: How many of the most recent drawing calls to revert (1-60).
  """
  steps = min(max(1, int(steps)), 60)
  undone = CANVAS.undo(steps)
  if not undone:
    return _error("Nothing to undo.")
  history = list(tool_context.state.get(HISTORY_KEY, []))
  removed = history[-undone:]
  del history[-undone:]
  tool_context.state[HISTORY_KEY] = history
  return {
      "status": "success",
      "result": f"Reverted the last {undone} drawing call(s).",
      "reverted": removed,
  }


PAINTER_TOOLS = [
    fill_background,
    draw_rectangle,
    draw_ellipse,
    draw_polygon,
    draw_line,
    draw_arc,
    scatter_dots,
    undo_last_steps,
]
