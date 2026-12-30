# Lumen Learn (Socratic Whiteboard / 苏格拉底互动白板)

<p align="center">
  <b>A protocol-driven Socratic AI tutor with synchronized handwriting, voice narration, 2D/3D interactive widgets, and adaptive learning.</b><br>
  <b>基于全双工 Action 协议的苏格拉底式 AI 互动白板导师系统：音画同步、逐步板书、探针交互教具、即时打断与自适应因材施教。</b>
</p>

---

## What is this?

**Lumen Learn** compiles a textbook PDF or lecture markdown into a live, one-on-one whiteboard lesson:

- **Synchronized handwriting & audio** — notes appear line by line on a handwritten canvas, in lockstep with voice narration (character-level TTS marks drive the client's audio clock).
- **Visual signals** — formulas and key conclusions get circled, underlined and spotlighted exactly as they are spoken.
- **Interactive explorables** — sandboxed 2D canvas widgets (live probes, envelopes) and 3D scenes, with teacher-driven controls timed to speech.
- **Socratic gates** — the tutor pauses to ask prediction and concept-check questions; wrong answers climb a remediation ladder (re-ask → deeper retelling → prerequisite replay).
- **Interruptions** — speak up or type at any moment; the tutor branches into a 1–3 step detour, then returns to the exact mainline beat.
- **Adaptive teaching** — entry diagnosis, novice/standard/fast play policies, per-step deeper/compressed variants, a four-axis mastery model and a course concept graph.
- **BYOK** — bring any OpenAI-compatible key (DeepSeek / MiniMax M3 / Kimi / Ollama / vLLM…) via the in-app ⚙ settings panel; keys stay in a git-ignored local file and apply without a restart. TTS engines: macOS `say` / edge-tts / MiniMax.

Everything runs on a typed wire protocol (`src/protocol/actions.py` — the single source of truth) with an explicit `action_step_complete` handshake and reveal gating.

## Repository layout

This repository holds the **runnable system only**. Course packages, lecture sources, design/decision docs, research and evaluation data live in the private companion repo **`lumen-learn-class`**:

```bash
git clone git@github.com:fakechris/lumen-learn.git
git clone git@github.com:fakechris/lumen-learn-class.git   # private: courses, docs, eval data
export LUMEN_COURSES_ROOT="$PWD/lumen-learn-class/courses"   # serve its course catalog (HK_COURSES_ROOT still accepted)
```

A tiny synthetic demo course ships here (`examples/courses/course_demo`) so the UI is never empty; real content comes from the companion repo or your own generation.

## Generate a source-linked course

On the author server, configure an LLM and open `/?create=guided` or select
**从讲义生成 → 原课对照**. Add lectures in order. Timed inputs accept Lumen Pod
JSON, a timed cue array, WebVTT or SRT. An optional HTTPS link opens the original.
A video URL alone does not supply a transcript. PDF, Markdown, text, Python and
Notebook files can form separate lectures. Tick the attachment box on a Notebook,
code or text row following a timed lecture to align it to that lecture's lessons.
The importer reads source text and stored PNG figures without executing uploaded code.
Only upload materials you can share with the configured model and course learners.

Review lesson goals, references and planned experiments before building. Coverage
counts assigned source fragments, not semantic completeness. Each generated lesson
has a prediction, problem setup, derivation, open task, worked check and separate
transfer exercise. Audio uses the configured TTS engine. Failed coverage or final
QA stops the guided build. Retrying the same reviewed plan can reuse compiled steps
with matching lesson settings and existing media. The ordinary single-document
workflow remains available without an LLM.

The same multipart `POST /api/v1/ingest` accepts ordered `sources`, optional
parallel `links` (empty for local files), and zero-based `attachments` indices.
Pass the returned `doc_key` through the existing plan and build jobs in `llm` mode.
Python callers can use `ContentPipeline.ingest_sources([(path, display_name, url), ...],
title, attachments=[1])`, then await `plan(key, doc)` and `build(doc, plan)`.
Serve the resulting output root to learners using the student listener.

## Video study

Add a `watch.json` file alongside `course_structure.json` to link source material to native whiteboard lessons.
The manifest contains a `sources` array validated by `src/content/watch.py`. Each unit's
`sid` identifies an existing lesson and uses its normal exercises and grading.
Use seconds for `start`. Set `follow` to false for supplemental units that revisit a clip.
A source's optional `track` names a sibling JSON file containing timed cues or a Lumen Pod
episode or transcript. Set `language` to the Pod translation key. For a paper, place
`reading.pdf` beside the manifest and set `pdf` to true. Keep source materials outside this repo.

Open `/?course=<course_id>` or `/?course=<course_id>&lesson=<sid>`. The board owns teaching, questions, labs and exercise progress. The collapsible source panel reads optional unit `reading` entries (title, text, optional inline image) and a one-based PDF `page`. Crossing a time anchor suggests a lesson without replacing an unanswered question. Local audio, video and temporary Pod imports stay in
the browser. Position and notes use the server learner identity. For videos with embedding
disabled, set `external_only` to true. Use the independent clock or optionally load
`tools/video-companion` as an unpacked Chrome extension. The extension supports the classroom
at `http://127.0.0.1:18777/`. Open one matching YouTube watch tab in the same
browser, then connect from the classroom to follow playback or seek by clicking a cue.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# no keys needed to browse and play compiled courses
.venv/bin/uvicorn server.app:app --port 8000
# open http://localhost:8000 → ⚙ settings → paste an OpenAI-compatible key → generate

# CLI generation from your own lecture markdown / textbook PDF
.venv/bin/python -m src.content.pipeline --input my_lecture.md --mode llm

# tests
.venv/bin/python -m pytest
```

Requirements: Python ≥ 3.11, `ffmpeg` for audio transcode; Node ≥ 18 only for optional headless widget QA.

## Student listener and recovery

From an editable checkout, install `pip install -e ".[pdf]"` for numbered text PDF import. Run
`tools/serve_students.sh` to serve the learner interface on loopback (default port 8000).
The regular authoring server retains its local settings and build tools. Keep it private.
The student listener excludes those tools and requires an existing model configuration
for live tutoring. `GET /healthz` checks database readability. The local authoring
process reports its own usage at `/api/v1/usage`. Missing rates appear under
`unpriced_models`, so a partial total can omit billable calls.

Local mode uses anonymous browser cookies. For shared use, set `LUMEN_GATEWAY_TOKEN`
on the student process and place it behind an authenticated HTTPS gateway. The gateway
must strip incoming identity headers, authenticate users, check request origins and
supply `X-Lumen-Gateway` (the configured secret) and `X-Lumen-Learner` (a stable,
unique 32-character lowercase hex ID) on HTTP and WebSocket requests. Only the health
probe is public in this mode. Keep these headers out of logs. Give the student service
only catalogs intended for its entire audience.

Use `.venv/bin/python tools/study_db.py output/lumen.db /private/path/snapshot.db`
for an online SQLite copy. Substitute the configured output directory and actual database
name (older installations use `hk.db`). The destination must be new. To restore, run
the same command with the snapshot as source and a new output directory's `lumen.db`
as destination, then start with `LUMEN_OUTPUT_ROOT` pointing to that directory.
Protect backups as learner data. Course files, audio and settings are separate.

## Architecture

```
textbook.pdf / lecture.md
   ▼ [Ingest]  document parser: TOC, headings, page refs, figures
   ▼ [Plan]    curriculum planner (LLM): Unit → Session → Segments (editable plan tree)
   ▼ [Build]   session synthesizer: validators · widget/illustration/exercise generators · TTS
   ▼ [Compile] CompiledSession — ordered typed actions with step_ids, reveal gates, timings
   ▼ [Run]     FastAPI + WebSocket runtime (teaching / awaiting_answer / interjecting / paused)
   ▼ [Client]  vanilla ES modules — audio clock → handwritten page → KaTeX decorations → sandboxed iframes
```

## License

MIT. Course packages and generated content in the companion repo have their own provenance rules — see `lumen-learn-class/README.md`.
