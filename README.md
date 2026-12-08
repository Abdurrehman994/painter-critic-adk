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
results/                  images and conversation log of the submitted run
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
* **Critic:** gets two images: (1) the clean drawing, upscaled 3×, to judge the art, and (2) the gridded copy, to give precise, coordinate-based suggestions. Its instruction says to describe what it actually *sees*, not what the Painter claims to have drawn.

Only the request is modified. The images are not stored in the session history, which keeps the context small over 30 rounds.

### How the feedback flows

* The Critic writes its review into session state (`output_key="critique"`). The Painter's instruction is an `InstructionProvider` function that inserts the latest critique, plus its own recent drawing operations, into its instructions every round.
* Both agents use `include_contents="none"`. Each model call contains only the current turn: the other agent's latest message, plus the agent's own tool calls in this round. The context therefore does not grow without bound over 30 rounds, while the state-based instruction keeps the memory that matters.
* The Critic also gets its own previous review, so it can check whether its suggestions were carried out.

### Structured Critic output

The Critic must answer in a fixed format: `Score x/10`, *What works well*, *What should change*, up to 5 numbered *Suggestions* (each naming the element, shape/tool, canvas coordinates and colour), then `Decision: CONTINUE/STOP`. A scoring rubric (0-3 missing, 4-6 crude, 7-8 good, 9-10 polished) and an explicit stop rule (≥ 9/10, or stuck at 8 for three rounds) keep it from stopping after the first acceptable sketch. The Critic only knows the Painter's tool vocabulary, so its suggestions are always things the Painter can actually do.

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

Submitted run ([`results/`](results/)): **8 rounds**, ending when the Critic called `exit_loop` in round 8. Critic scores per round: 4 → 6 → 7 → 8 → 8 → 8 → 9 → 10. The Painter made 73 drawing calls in total.

![progression](results/progression.png)

**What went well**

* **Feedback is clearly used.** Almost every Painter turn starts by working through the Critic's numbered suggestions. Examples:
  * Round 1 → 2: sunset gradient, sun and extra trees added.
  * Round 3 → 4: the roof reflection was changed from a block to a mirrored polygon.
  * Round 7 → 8: reflections of the door, the window and the right-hand tree added.
* **The Critic really looks at the image.** It caught problems that the Painter's own summary did not mention:
  * In round 5, the golden sun had disappeared (painted over by new sky bands). The Critic reported "the low golden sun itself is missing from the sky", and the Painter re-drew it in round 6.
  * In round 3, the sun's reflection looked like an "unnatural yellow pillar".
* **The coordinate grid works.** The Critic's suggestions contain canvas coordinates ("roof apex at (100, 40)", "x=150, y=60"), and the Painter places shapes at those coordinates accurately. Shapes almost never land in the wrong place.
* **All elements of the subject are present at the end:** red cottage with white door and window frames, dark roof, pines, lake, low sun, orange-pink banded sky, and reflections of the cottage, trees and sun.

**What went wrong**

* **Layering mistakes.** The canvas has no layers or undo, and the Painter sometimes forgets that new shapes cover old ones. In round 2 it painted a pink sky band (y 61-95) straight over the cottage, which almost disappeared. Its summary still reported only improvements. In round 5, new sky bands erased the sun, and a tree reflection covered the sun's shimmer lines. In both cases the Critic noticed, and the Painter repaired the damage in the next round.
* **The geometry of the reflections stays crude.** The cottage reflection is a red band plus a dark octagon. It is not a true mirror image, the wall reflection merges with the house, and the sun's reflection is only a thin yellow line partly hidden behind a tree.
* **The Critic becomes lenient.** The final 10/10 ("nothing to change") is generous for a flat, geometric picture with no texture. The grading rubric delayed stopping (the first version of the Critic rated 7/10 already in round 2). Even so, an LLM judge seems to raise its score as it sees its own suggestions being carried out.
* **Limited tool variety.** The Painter mostly used rectangles, polygons and lines (26 / 21 / 20 calls), with 5 ellipses and 1 background fill. It never used `scatter_dots` or `draw_arc`, so there is no texture (grass, ripples, sparkles) or curves. The Critic did not ask for texture either, so the style stayed flat "vector art".
* **Painter summaries are not always reliable.** It sometimes describes what it *intended* rather than what is on the canvas. This is why the Critic's instruction tells it to judge only what it sees.

**Possible improvements:** require at least one texture or detail suggestion per review, let the Critic compare the current image with the previous round's image, and add an "eraser/undo" tool or explicit layer guidance to prevent covering finished objects.
