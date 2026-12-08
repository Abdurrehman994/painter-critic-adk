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
  tools.py                the Painter's 8 tools (7 drawing tools + undo)
  canvas.py               200x200 Pillow canvas + the image views shown to the models
  runlog.py               console + conversation_log.md writer
results/                  images + conversation log of the submitted run (current code)
  run1_baseline/          run 1: before the regression/texture/layering changes
  run2_before_undo/       run 2: before the undo tool and the subject checklist
```

## Design

### Design pattern: iterative refinement (generator/critic) loop

```
LoopAgent "painting_studio"  (max_iterations=30)
 ├── LlmAgent "painter"   tools: 7 drawing + undo     output_key="painter_summary"
 └── LlmAgent "critic"    tools: exit_loop (built-in)  output_key="critique"
```

The task is a classic **generator-critic / iterative refinement** problem: one agent produces, another evaluates, and the producer revises. The pattern maps directly onto ADK's `LoopAgent`:

* **One loop iteration = one round** = Painter turn, then Critic turn (the sub-agents run in order).
* **The rounds limit** is `max_iterations=30`.
* **The Critic decides when to stop.** It has ADK's built-in `exit_loop` tool, which sets `escalate=True` and ends the `LoopAgent`. No code overrides that decision. The run ends only when the Critic calls `exit_loop` or when 30 rounds are reached.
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
* *Subject checklist*: every element named in the subject, marked present / missing / damaged, re-checked in the image every round
* *Regressions since the previous round*
* *What works well*
* *What should change*
* up to 5 numbered *Suggestions*, regressions first, each naming the element, shape/tool, canvas coordinates and colour
* `Decision: CONTINUE/STOP`

A scoring rubric (0-3 missing, 4-6 crude, 7-8 good, 9-10 polished) and an explicit stop rule (≥ 9/10, or stuck at 8 for three rounds) keep it from stopping after the first acceptable sketch. It may never stop while a checklist item is missing or damaged. A purely flat, untextured picture is capped at 8/10. While texture is missing, the Critic must include at least one suggestion that uses `scatter_dots` or `draw_arc`. The Critic only knows the Painter's tool vocabulary, so its suggestions are always things the Painter can actually do.

The Painter's instruction also has an explicit **layering rule**: never draw a large background shape over finished objects, and if the background must be repainted, redraw the covered objects in the same round.

### Painter tools (7 drawing tools + undo)

| Tool | Why |
|---|---|
| `fill_background(color)` | Sets the base colour in one call (e.g. the sky). |
| `draw_rectangle(x1,y1,x2,y2,fill,outline)` | Walls, windows, doors, water and sky bands, so gradients can be built from bands. |
| `draw_ellipse(cx,cy,rx,ry,fill,outline)` | Sun, tree crowns, clouds, rocks. |
| `draw_polygon(points,fill)` | Roofs, pine trees, hills, mirrored reflections. This is the most expressive tool. |
| `draw_line(x1,y1,x2,y2,color,width)` | Trunks, horizon, frames, water ripples. |
| `draw_arc(cx,cy,rx,ry,start,end,color,width)` | Curved strokes (waves, hill outlines). |
| `scatter_dots(region,color,count,radius)` | Texture: grass, needles, sparkles on water. Seeded random, so runs are reproducible. |
| `undo_last_steps(steps)` | Reverts the most recent drawing calls, also across rounds. It was added because the Painter kept "repairing" mistakes by painting large shapes over them, which destroyed finished parts. Every drawing tool saves a snapshot first, so undo restores the exact pixels. |

Every tool draws many pixels per call (shapes, not single pixels), so progress is visible each round. Colours accept CSS names or hex codes. Bad arguments return an `{"status": "error", ...}` result instead of raising, so the model can correct itself. Each successful call is recorded in session state (`draw_history`), which gives the Painter a memory of what it already drew.

### Safety rails (ADK callbacks)

* `before_agent_callback` (Painter) increments the round counter and resets the per-round tool budget.
* `before_tool_callback` (Painter) limits each round to 40 drawing calls, so one round cannot run forever.
* `after_agent_callback` (Painter) saves `round_NNN.png` to disk and as an ADK artifact.
* `RunConfig(max_llm_calls=3000)` raises ADK's default limit of 500 model calls, which 30 rounds could exceed.

## Observations on the output

Three complete runs were made. The design was improved after each run, based on what went wrong in it. [`results/`](results/) holds **run 3, produced by the current code**. The two earlier runs are kept for comparison.

| | Run 1 ([baseline](results/run1_baseline/)) | Run 2 ([before undo](results/run2_before_undo/)) | **Run 3 ([submitted](results/))** |
|---|---|---|---|
| Changes compared with the previous run | – | before-image for the Critic, texture rule, layering rule | + `undo_last_steps` tool, subject checklist, no hard stop guard |
| Rounds (stopped by Critic) | 8 | 24 | **12** |
| Critic scores | 4 6 7 8 8 8 9 10 | 4 5 6 6 7 8 6 7 6 6 5 **2** 5 7 8 7 8 8.5 7.5 8.5 8.8 9.2 9.5 9.8 | 4 6 5 6 **4** 5 7 8 8 8 9 10 |
| All subject elements at the end | yes | **no** (window frames lost) | **yes** |
| Texture | none | yes | yes |
| Drawing calls | 73 | 304 | 135 |

### Run 3 (submitted)

![progression run 3](results/progression.png)

**How the picture developed**

* **Round 1 (4/10):** every element is blocked in: sky, lake, cottage with door and window, two pines and the sun. It is flat and crude.
* **Rounds 2–4 (6 → 5 → 6):** the sky becomes a sunset gradient of horizontal bands. The pines get needle texture (`scatter_dots`) and mirrored reflections, the sun gets a reflection, and the water gets light ripple lines. In round 3 the Critic's checklist reported "Shore of a calm blue lake: missing", and in round 4 the Painter added a shoreline strip.
* **Round 5 (4/10), a regression:** while refining the sky gradient, the Painter drew a band (y 60–75) straight across the roof. Comparing with the before-image, the Critic reported: "The dark roof of the cottage has completely disappeared … now looks like a flat red rectangle". In round 6 the Painter rebuilt the roof and moved the sun away from the building.
* **Rounds 7–12 (7 → 8 → 8 → 8 → 9 → 10):** steady refinement:
  * a brown and grass-dotted shoreline
  * vertical plank lines on the red walls (a "wooden" cottage), with white window frames and door
  * more ripple lines
  * reflections of the cottage (with its windows), both pines and the sun
  * a glowing sun

  In round 12 every checklist item was "present", and the Critic stopped with `exit_loop`.

**What went well**

* **The checklist prevents lost elements.** Every round, the Critic goes through all ten elements of the subject (cottage, white door, white window frames, dark roof, shore, lake, pines, sunset sky, low sun, reflections) and marks each one present, missing or damaged. Missing items became the top suggestion and were fixed in the next round: the shore in round 4, the roof in round 6. Unlike in run 2, the final picture contains every element.
* **The Critic's feedback is based on the image.** It describes damage the Painter's own summary never mentions (the roof in round 5) and gives canvas coordinates read off the grid. The Painter acts on those coordinates accurately.
* **Steadier improvement than run 2.** After the one setback in round 5, the score rises every round or stays level. Run 2 had several collapses (down to 2/10) and needed 24 rounds.
* **Texture.** Needle texture on the pines, grass dots on the shore, plank lines on the walls and ripples on the water all come from `scatter_dots` and thin `draw_line` strokes, which run 1 never used.

**What went wrong**

* **The Painter never used `undo_last_steps`.** The tool works (verified in a test), but when the roof was destroyed the model chose to redraw it rather than revert. Making a tool available does not mean the model will use it. The Critic did not suggest undo either: it described the damage instead of naming the call that caused it.
* **The sun became messy.** From round 10, the "glow" suggestions turned the sun into a cloud of yellow and white dots that overlaps the right-hand pine, and its reflection is a white dot cluster. The sun disc itself is no longer clearly visible.
* **The colours are harsh in places.** The top sky band is a strong magenta rather than a soft pink, and the bands remain visibly stepped instead of a smooth gradient. With only flat-colour tools, a smooth gradient needs many thin bands, and the model used few, wide ones.
* **The Critic's final score is too generous.** 10/10 ("Nothing. The piece has reached a high level of polish") overlooks the messy sun and the stepped sky. Once all checklist items are present, the Critic tends to treat the picture as finished. The checklist made it reliable about *completeness*, but not about *quality*.
* **The reflections are approximate.** They are recognisable but not true mirror images. For example, the cottage reflection has no roof shape.

### Comparison with the earlier runs

* **Run 1** ([progression](results/run1_baseline/progression.png)): it improved steadily and every element was present, but the picture stayed flat "vector art" with no texture. The Critic stopped after 8 rounds at 10/10, which was clearly too lenient. **This led to** the stricter rubric, the texture rule and the before-image for regressions.
* **Run 2** ([progression](results/run2_before_undo/progression.png)): it gave the richest texture (a glowing sun, a sparkling reflection path), and the before-image let the Critic catch regressions immediately ("The cottage has been completely destroyed", round 12). But the Painter's habit of repairing by painting over things caused repeated collapses, and the window frames were lost without the Critic noticing. **This led to** the undo tool and the per-round subject checklist.
* **Run 3:** the checklist solved the lost-element problem and the run was shorter and steadier. The quality ceiling (messy sun, harsh sky) remains.

### Lessons

* **The Critic's output format shapes what the system improves.** Adding a regression section made the Critic catch damage, and adding a checklist made it catch missing elements. Things not in the format (overall harmony, a smooth gradient) are only loosely enforced.
* **The Painter is the weaker agent.** Gemma follows explicit coordinate instructions well, but plans layers poorly and does not use undo on its own. A next step would be to have the Critic name the responsible drawing calls, so it can say "undo the last 3 calls", or to undo automatically when the Critic reports a regression.
* **LLM judges become lenient towards the end.** In all three runs the final score was 9.8–10. A separate scoring pass that ignores the Painter's history, or comparing against a fixed reference rubric, would give more honest final scores.
