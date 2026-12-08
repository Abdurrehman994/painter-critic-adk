"""The shared 200x200 digital canvas and the image views shown to the agents."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

CANVAS_SIZE = 200
BACKGROUND = "white"

# The model sees an upscaled view: 200 px is too small for reliable vision.
VIEW_SCALE = 3
GRID_STEP = 20
MARGIN = 34
MAX_UNDO = 500


class Canvas:
  """Wraps a Pillow RGB image of CANVAS_SIZE x CANVAS_SIZE pixels."""

  def __init__(self, size: int = CANVAS_SIZE, background: str = BACKGROUND):
    self.size = size
    self.reset(background)

  def reset(self, background: str = BACKGROUND) -> None:
    self.image = Image.new("RGB", (self.size, self.size), background)
    self.draw = ImageDraw.Draw(self.image)
    self.operation_count = 0
    self._undo_stack: list[Image.Image] = []

  def push_undo(self) -> None:
    """Remembers the current image so the next operation can be undone."""
    self._undo_stack.append(self.image.copy())
    del self._undo_stack[:-MAX_UNDO]

  def undo(self, steps: int) -> int:
    """Reverts the last `steps` drawing operations; returns how many."""
    steps = min(max(0, steps), len(self._undo_stack))
    if steps:
      self.image = self._undo_stack[-steps]
      del self._undo_stack[-steps:]
      self.draw = ImageDraw.Draw(self.image)
    return steps

  @property
  def undo_depth(self) -> int:
    return len(self._undo_stack)

  def save(self, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    self.image.save(path, format="PNG")

  def png_bytes(self) -> bytes:
    """The raw 200x200 canvas as PNG bytes."""
    return _to_png(self.image)

  def critic_view_png(self) -> bytes:
    """Clean, upscaled view of the drawing (no overlays) for the Critic."""
    big = self.image.resize(
        (self.size * VIEW_SCALE, self.size * VIEW_SCALE), Image.NEAREST
    )
    return _to_png(big)

  def painter_view_png(self) -> bytes:
    """Upscaled view with a labelled coordinate grid for the Painter.

    The grid lets the Painter read off exact canvas coordinates instead of
    guessing where shapes are, which is what makes targeted fixes possible.
    """
    s = VIEW_SCALE
    side = self.size * s
    view = Image.new("RGB", (side + 2 * MARGIN, side + 2 * MARGIN), "white")
    view.paste(
        self.image.resize((side, side), Image.NEAREST), (MARGIN, MARGIN)
    )

    overlay = Image.new("RGBA", view.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for v in range(0, self.size + 1, GRID_STEP):
      p = MARGIN + v * s
      alpha = 110 if v % 100 == 0 else 55
      od.line([(p, MARGIN), (p, MARGIN + side)], fill=(255, 0, 255, alpha))
      od.line([(MARGIN, p), (MARGIN + side, p)], fill=(255, 0, 255, alpha))
    view = Image.alpha_composite(view.convert("RGBA"), overlay).convert("RGB")

    d = ImageDraw.Draw(view)
    font = _font(13)
    for v in range(0, self.size + 1, GRID_STEP):
      p = MARGIN + v * s
      label = str(v)
      w = d.textlength(label, font=font)
      d.text((p - w / 2, 4), label, fill="black", font=font)  # x axis, top
      d.text((p - w / 2, MARGIN + side + 6), label, fill="black", font=font)
      d.text((MARGIN - w - 4, p - 7), label, fill="black", font=font)  # y axis
      d.text((MARGIN + side + 4, p - 7), label, fill="black", font=font)
    d.rectangle(
        [MARGIN - 1, MARGIN - 1, MARGIN + side, MARGIN + side], outline="black"
    )
    return _to_png(view)


def parse_color(color: str) -> tuple[int, int, int]:
  """Accepts CSS color names ('navy') or hex codes ('#1e90ff')."""
  color = color.strip()
  if len(color) in (3, 6) and all(c in "0123456789abcdefABCDEF" for c in color):
    color = "#" + color
  return ImageColor.getrgb(color)[:3]


def _to_png(image: Image.Image) -> bytes:
  buf = io.BytesIO()
  image.save(buf, format="PNG")
  return buf.getvalue()


def _font(size: int):
  for name in ("arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc"):
    try:
      return ImageFont.truetype(name, size)
    except OSError:
      continue
  return ImageFont.load_default()


# One canvas per process: the tools and callbacks all draw on / read this.
CANVAS = Canvas()
