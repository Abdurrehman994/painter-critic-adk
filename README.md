# Assignment 3: Painter/Critic Agents with Google ADK

Two Gemma 4 31B agents take turns producing a drawing. The **Painter** draws on a 200×200 canvas with drawing tools. The **Critic** looks at the rendered image and gives structured feedback, or stops the process. The rounds are orchestrated by ADK's `LoopAgent`.

## Subject prompt

> A red wooden Finnish summer cottage (with a white door, white window frames and a dark roof) on the shore of a calm blue lake, surrounded by a few dark-green pine trees, under a warm orange-pink sunset sky with a low golden sun. The sun and the trees are reflected in the lake.

I chose this subject because it has several separate elements (cottage, lake, trees, sun, sky gradient, reflections) that the Critic can check one by one. The elements also have clear spatial relations: the cottage is *on* the shore, and reflections sit *below* the objects. Simple shapes are enough to draw it recognisably, and the detail can still improve a lot over the rounds.

## How to run

Requires Python 3.11+ (tested with 3.13 on Windows).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then put the API key(s) in .env
python main.py                     # up to 30 rounds -> output/run_<timestamp>/
```

Options:

```bash
python main.py --max-rounds 5 --output output/test   # shorter run, custom folder
```

* `LLM_PROVIDER=lehmus` uses the Lehmus endpoint (University network/VPN only, key in `LEHMUS_API_KEY`).
* `LLM_PROVIDER=bedrock` (the default) uses the replacement endpoint (`AWS_BEARER_TOKEN_BEDROCK`). Lehmus was not reachable from my network, so the submitted run used Bedrock (`google.gemma-4-31b`). Both endpoints serve the same model.
* The subject can be changed with `PAINT_SUBJECT` in `.env`.
* The agent is also an ADK agent package (`painter_critic/agent.py` exports `root_agent`), so `adk web` works too.

Each run writes the following to its output folder:

| File | Content |
|---|---|
| `round_001.png`, `round_002.png`, … | the 200×200 canvas after each Painter turn |
| `final.png` | the last canvas |
| `progression.png` | all rounds side by side |
| `conversation_log.md` | full log: user prompt, every Painter tool call and result, Painter summaries, Critic reviews, stop event |

The submitted run is in [`results/`](results/).

## Project structure

```
main.py                   entry point: one runner.run_async() call + logging
painter_critic/
  agent.py                model, instructions, callbacks, Painter, Critic, LoopAgent
  tools.py                the 7 drawing tools of the Painter
  canvas.py               200x200 Pillow canvas + the image views shown to the models
  runlog.py               console + conversation_log.md writer
results/                  images + conversation log of the submitted run (current code)
  run1_baseline/          first run, before the regression/texture/layering changes
```

## Design

### Design pattern: iterative refinement (generator/critic) loop

```
LoopAgent "painting_studio"  (max_iterations=30)
 ├── LlmAgent "painter"   tools: 7 drawing tools      output_key="painter_summary"
 └── LlmAgent "critic"    tools: exit_loop (built-in)  output_key="critique"
```

The task is a classic **generator-critic / iterative refinement** problem: one agent produces, another evaluates, and the producer revises. The pattern maps directly onto ADK's `LoopAgent`:

* **One loop iteration = one round** = Painter turn, then Critic turn (the sub-agents run in order).
* **The rounds limit** is `max_iterations=30`.
* **The Critic decides when to stop.** It has ADK's built-in `exit_loop` tool, which sets `escalate=True` and ends the `LoopAgent`.
* **There is no Python loop around the agents.** `main.py` sends one user message to `runner.run_async()` and only reads the event stream for logging. All turn-taking happens inside ADK.

I chose `LoopAgent` over a `Workflow` graph because the control flow is a fixed two-step cycle with one exit condition, which is exactly what `LoopAgent` expresses. The deprecation warning it prints in ADK 2.14.1 is suppressed, as the assignment allows.

### How the agents see the canvas (multimodal)

Both agents have a `before_model_callback` that appends the **current rendered canvas** to the model request as a `types.Part(inline_data=Blob(mime_type="image/png", ...))`. LiteLLM converts this into an OpenAI `image_url` (base64 data URI) message, so Gemma's vision is used on every call.

* **Painter:** the image is attached before *every* model call, including after each batch of tool calls. The Painter therefore sees the effect of its last strokes and can correct them within the same round. Its view is upscaled 3× and has a **labelled magenta coordinate grid** every 20 px. Without the grid, the model had to guess pixel positions. With it, it can read off coordinates (for example, "the roof apex is at (100, 40)"). The grid exists only in the model's view and never in the saved PNGs.
* **Critic:** gets three images: (1) the clean drawing, upscaled 3×, to judge the art, (2) the gridded copy, to give precise, coordinate-based suggestions, and (3) from round 2 on, the canvas as it was **before** this round. Image 3 lets it spot *regressions*: things the Painter covered or broke this round. This was added after the first run, where the Painter painted over the cottage and the sun and the Critic only noticed late. Its instruction says to describe what it actually *sees*, not what the Painter claims to have drawn.

Only the request is modified. The images are not stored in the session history, which keeps the context small over 30 rounds.

### How the feedback flows

* The Critic writes its review into session state (`output_key="critique"`). The Painter's instruction is an `InstructionProvider` function that inserts the latest critique, plus its own recent drawing operations, into its instructions every round.
* Both agents use `include_contents="none"`. Each model call contains only the current turn: the other agent's latest message, plus the agent's own tool calls in this round. The context therefore does not grow without bound over 30 rounds, while the state-based instruction keeps the memory that matters.
* The Critic also gets its own previous review, so it can check whether its suggestions were carried out.

### Structured Critic output

The Critic must answer in a fixed format:

* `Score x/10`
* *Regressions since the previous round*
* *What works well*
* *What should change*
* up to 5 numbered *Suggestions*, regressions first, each naming the element, shape/tool, canvas coordinates and colour
* `Decision: CONTINUE/STOP`

A scoring rubric (0-3 missing, 4-6 crude, 7-8 good, 9-10 polished) and an explicit stop rule (≥ 9/10, or stuck at 8 for three rounds) keep it from stopping after the first acceptable sketch. A purely flat, untextured picture is capped at 8/10. While texture is missing, the Critic must include at least one suggestion that uses `scatter_dots` or `draw_arc`. The Critic only knows the Painter's tool vocabulary, so its suggestions are always things the Painter can actually do.

The Painter's instruction also has an explicit **layering rule**: never draw a large background shape over finished objects, and if the background must be repainted, redraw the covered objects in the same round.

### Painter tools (7)

| Tool | Why |
|---|---|
| `fill_background(color)` | Sets the base colour in one call (e.g. the sky). |
| `draw_rectangle(x1,y1,x2,y2,fill,outline)` | Walls, windows, doors, water and sky bands, so gradients can be built from bands. |
| `draw_ellipse(cx,cy,rx,ry,fill,outline)` | Sun, tree crowns, clouds, rocks. |
| `draw_polygon(points,fill)` | Roofs, pine trees, hills, mirrored reflections. This is the most expressive tool. |
| `draw_line(x1,y1,x2,y2,color,width)` | Trunks, horizon, frames, water ripples. |
| `draw_arc(cx,cy,rx,ry,start,end,color,width)` | Curved strokes (waves, hill outlines). |
| `scatter_dots(region,color,count,radius)` | Texture: grass, needles, sparkles on water. Seeded random, so runs are reproducible. |

Every tool draws many pixels per call (shapes, not single pixels), so progress is visible each round. Colours accept CSS names or hex codes. Bad arguments return an `{"status": "error", ...}` result instead of raising, so the model can correct itself. Each successful call is recorded in session state (`draw_history`), which gives the Painter a memory of what it already drew.

### Safety rails (ADK callbacks)

* `before_agent_callback` (Painter) increments the round counter and resets the per-round tool budget.
* `before_tool_callback` (Painter) limits each round to 40 drawing calls, so one round cannot run forever.
* `before_tool_callback` (Critic) rejects `exit_loop` before round 3, so one lenient first review cannot end the run. Rejecting the call only blocks a premature stop: the Critic still decides when to stop.
* `after_agent_callback` (Painter) saves `round_NNN.png` to disk and as an ADK artifact.
* `RunConfig(max_llm_calls=3000)` raises ADK's default limit of 500 model calls, which 30 rounds could exceed.

## Observations on the output

Two complete runs were made. [`results/`](results/) holds the run produced by the **current code**. [`results/run1_baseline/`](results/run1_baseline/) holds the first run, made before the regression check, texture rule and layering rule were added. Comparing the two showed which design changes mattered.

| | Run 1 (baseline) | Run 2 (submitted, current code) |
|---|---|---|
| Rounds | 8, stopped by Critic | 24, stopped by Critic |
| Critic scores | 4 → 6 → 7 → 8 → 8 → 8 → 9 → 10 | 4 → 5 → 6 → 6 → 7 → 8 → **6** → 7 → 6 → 6 → 5 → **2** → 5 → 7 → 8 → 7 → 8 → 8.5 → 7.5 → 8.5 → 8.8 → 9.2 → 9.5 → 9.8 |
| Drawing calls | 73 | 304 |
| Tools used | rectangle, polygon, line, ellipse, background | + `scatter_dots` (29×) |

### Run 2 (submitted)

![progression run 2](results/progression.png)

**What went well**

* **Visible improvement of the final picture.** Compared with round 1 and with run 1, the final image looks much more like a painting and much less like flat geometry:
  * The pines have needle texture (`scatter_dots` over the polygons).
  * The shoreline is a ragged strip of grass and sand dots instead of a ruler-straight line.
  * The sun has a warm glow and a sparkling, broken reflection path on the water.
  * The cottage and the trees have reflections with horizontal ripple lines.
  * The lake has small sparkles all over.
* **The texture rule worked.** In run 1 the Painter never used `scatter_dots`. Once the Critic was told that flat pictures cannot score above 8 and had to suggest texture, the Critic started asking for it and the Painter used the tool 29 times.
* **The regression check works.** With the before-image, the Critic now catches damage straight away and puts the repair first:
  * Round 7: "The cottage reflection has been almost entirely deleted … The lake now has a large, flat, grey-blue rectangular block (x=40 to 140, y=120 to 200) that looks like a mistake."
  * Round 12: "The cottage has been completely destroyed. It is now just a flat red rectangle … with no roof, no white door, and no white window frames." The next suggestion was "Restore the cottage …", and by round 13 the cottage was back with roof, door and windows.
* **Feedback is used, and coordinates are accurate.** The Critic's suggestions contain canvas coordinates read from the grid, and the Painter places shapes there accurately.

**What went wrong**

* **The Painter still makes destructive edits.** The layering rule was not enough. When fixing something, the model's habit is to draw a new large rectangle over the area, which wipes out what was there:
  * Round 7: a grey-blue block over the lake.
  * Rounds 10–11: an oversized sun covering the cottage.
  * Round 12: sky bands painted over the roof, door and windows.

  The score curve shows these setbacks, and a good part of the 24 rounds was spent repairing them. The canvas has no layers or undo, so every mistake has to be painted over.
* **The window frames were lost.** From about round 16 the cottage shows only a white door. The windows were covered during a repair and never redrawn. The Critic did not notice: its later reviews mention "door/window frames" together, and in round 24 it called the cottage "perfectly depicted (red walls, white door, dark roof)". It quietly dropped the window requirement from its checklist.
* **The sun's glow is too large.** The peach glow disc partly covers the right side of the cottage roof and the right-hand pine. The Critic praised the lighting instead.
* **The Critic's final score is too generous.** 9.8/10 is high for a picture with a missing element and an overlapping sun. LLM judges tend to raise their score as their own suggestions get carried out, and the comparison with the previous image makes the Critic focus on *changes* rather than re-checking the full subject every round.
* **`draw_arc` was never used,** in either run. The model clearly prefers straight-edged shapes, plus dots for texture.

### Run 1 (baseline) for comparison

![progression run 1](results/run1_baseline/progression.png)

* It improved steadily (no big setbacks) and all elements were present at the end, including the window frames, but the picture stayed flat, untextured "vector art".
* It already showed the layering problem: the cottage was covered by a sky band in round 2, and the sun was covered in round 5. Without a before-image, the Critic noticed only some of this.
* The Critic stopped at 10/10 after 8 rounds, which was clearly too lenient. This led to the stricter rubric and the texture rule.

### Lessons and possible improvements

* An LLM painter on a canvas with no undo needs protection against destructive edits. Next steps would be an `undo_last` tool or a per-round snapshot to revert to, possibly triggered when the Critic reports a regression.
* The Critic should re-check the **full subject checklist** (cottage, white door, *white window frames*, dark roof, pines, lake, sun, reflections) in every review, not only the changes since the last round. A required checklist section in its output format would make the missing windows impossible to miss.
* A stricter Critic gives a richer final picture but a longer, bumpier path to it. The stopping rule is the main trade-off between quality and cost.
