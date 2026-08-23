# 🌿 AgroAgent

**An AI agronomist agent supervising a simulated vineyard — built on MCP, LangGraph and FastAPI.**

AgroAgent is a web-based agricultural simulation supervised by an AI agent. The user
watches a vineyard as a 10×10 grid on a 2D map while an AI agent — driven through a
chat panel — moves across the field, reads simulated sensors, takes simulated drone
photos, creates checkpoints, launches asynchronous treatments and explains in natural
language what is happening and why.

## ✨ Highlights

- 🧠 **Agentic core** — a LangGraph **ReAct** agent acts on the world only through **MCP tools** (15 of them), never touching the database directly.
- 👁️ **Multimodal diagnosis** — a farmer uploads a real leaf photo; the model *sees* it, recognizes the vine disease and updates the field.
- 💾 **Persistent memory** — LangGraph Postgres **checkpointer + store** (optional pgvector semantic search) with automatic context summarization to tame the context window.
- 🌦️ **Real weather, not synthetic** — the field replays an actual 365-day ERA5 record for Conegliano (Veneto), downloaded once per game from the Open-Meteo archive.
- 📈 **A forecast model that is verified while you play** — a logistic regression trained on 2016–2023 predicts tomorrow's rain probability; the app scores every forecast against what really happened and shows Brier Skill Score, not just a hit count. **BSS +0.21** on a 580-day held-out test set.
- 🕒 **Real-time simulation** — disease spreads by leaf wetness & contagion; **1 simulated day = 5 real minutes**, with ×1–×4 speed and Normal/Hard/Apocalypse modes.
- 📊 **LLM observability** — token-by-token streaming with a live panel: time-to-first-token, time-to-first-tool, tokens/s.
- 🔌 **Model-agnostic** — any OpenAI-compatible endpoint (Qwen3 on llama.cpp, vLLM, Ollama, or a cloud provider).

---

## How it works

The field state lives as a **single source of truth on a remote MCP server**
(Model Context Protocol, Streamable HTTP transport). The agent never touches the
database directly: it observes and acts on the field exclusively through 13 MCP tools.
The browser receives real-time field updates over SSE.

```
Browser (Canvas + Chat) ◀──SSE── MCP Server (FastAPI + FastMCP) ──▶ PostgreSQL
                                        ▲
                                        │ MCP (Streamable HTTP + bearer auth)
                            Agent Service (LangGraph ReAct)
                                        │
                                        ▼ OpenAI-compatible API
                            LLM endpoint (Qwen3 on llama.cpp / vLLM / Ollama / any /v1)
```

### Key design decisions

- **The game never invents the weather.** `weather_tape` holds a real 365-day
  ERA5 record; `weather_daily` receives one day at a time as the simulated clock
  crosses it, and every game query reads `weather_daily`. The agent *cannot* see
  the future — not by discipline, but by construction. The forecast horizon is
  **one day**, because that is what the model can actually do.
- **Train and play never overlap.** The model is trained up to 2024-12-31; the
  playable tape always starts on or after 2025-01-01. Guards in the fetch script,
  in the runtime and in the test suite enforce it.
- **The model ships as coefficients, not as a framework.** A serialized logistic
  regression is a vector: a JSON plus an 8-line sigmoid. `scikit-learn`, `pandas`
  and `numpy` never enter the image.
- **The model is not trained here.** It lives in
  [rain-tomorrow](https://github.com/AlexBenin01/rain-tomorrow), which trains it on
  Conegliano, scores it on 589 held-out days and publishes `models/conegliano.json`.
  That file is mounted verbatim, because the field sits on the same ERA5 grid node.
  Keeping a second copy of the training pipeline here only meant watching the two
  diverge. `scripts/sync_model.py` updates it; the server verifies the artefact
  reproduces its own training output on startup and refuses to boot otherwise.
- **Simulated clock, not wall clock.** Treatments last *simulation hours*; the field
  engine closes tasks by comparing `sim_time` against `ends_at_sim`. No job queue,
  no real-time timers — advancing simulated time by 72h completes a 72h treatment
  instantly, as it should.
- **MCP done properly.** Official Python SDK (FastMCP), Streamable HTTP transport,
  bearer-token authentication between services. No hand-rolled JSON-RPC.
- **LLM-agnostic by construction.** The agent talks to any OpenAI-compatible
  endpoint via three environment variables (`OPENAI_BASE_URL`, `OPENAI_API_KEY`,
  `LLM_MODEL`). Reference setup: Qwen3.6-35B-A3B (GGUF) served by **llama.cpp** on
  a Colab A100, exposed through an HTTPS tunnel. vLLM, Ollama or any cloud provider
  works the same way.
- **Security baseline from day one.** No hardcoded credentials, Postgres not
  exposed on the host, explicit CORS allowlist, server-side validation of every
  tool parameter, capped agent loop, static files served safely.

## Getting started

Prerequisites: Docker Desktop, Python 3.11+ (only for the one-off image script).

```bash
# 1. configuration — fill in POSTGRES_PASSWORD, MCP_AUTH_TOKEN and the LLM endpoint
cp .env.example .env

# 2. placeholder plant photos (replace later with a PlantVillage subset if you wish)
pip install pillow
python scripts/generate_placeholder_images.py

# 3. run everything (postgres + migrations + seed happen automatically)
docker compose up --build

# 4. open the app
# http://localhost:3000
```

On first start the MCP server applies the Alembic migrations, seeds the disease
catalog (PlantVillage grape classes) plus the curative-product catalog, and
creates a demo field with an active outbreak. From the start screen you pick a
**game mode** (Normal / Hard / Apocalypse) that scales disease spread, recovery
and delivery times.

### Pointing the agent at an LLM

Any OpenAI-compatible endpoint with **tool calling** works. In `.env`:

| Setup | `OPENAI_BASE_URL` | `LLM_MODEL` |
|---|---|---|
| llama.cpp on Colab (reference) | `https://<tunnel>.trycloudflare.com/v1` | `qwen3.6-35b-a3b` |
| vLLM on Colab | `https://<tunnel>.trycloudflare.com/v1` | `Qwen/Qwen3-32B` |
| Ollama on the host | `http://host.docker.internal:11434/v1` | e.g. `qwen3:8b` |
| Cloud provider | provider `/v1` URL | provider model id |

The reference setup serves **Qwen3.6-35B-A3B (GGUF) via llama.cpp** (`llama-server`)
on a 40 GB A100 — open the ready-to-run notebook
[colab/agroagent_llm.ipynb](colab/agroagent_llm.ipynb). A **multimodal** model is
needed for the photo-diagnosis flow. With vLLM instead, enable tool calling
(`--enable-auto-tool-choice --tool-call-parser hermes`); the agent is endpoint-agnostic.
After changing `.env`, restart just the agent: `docker compose up -d agent_service`.
On Qwen3 the agent disables the hidden `<think>` reasoning (`LLM_ENABLE_THINKING=false`)
for much lower latency.

### Try the demo flow

In the chat panel:

1. *«Com'è la situazione del campo?»* — the agent reads the full field state
2. *«Ispeziona la zona malata»* — focus box moves, a simulated drone photo appears
3. *«Che malattia è? Come la curiamo?»* — diagnosis against the disease catalog
4. *«Ordina il prodotto adatto e curala»* — the agent checks the inventory,
   orders a product (variable simulated delivery time), waits for delivery, then
   starts the treatment
5. *«Avanza il tempo di 72 ore»* — the clock jumps, the task completes, the cell turns light green

The agent reply streams **token by token**, and a live **observability panel**
shows per-turn `ttft_ms` (time-to-first-token), `ttftool_ms` (time-to-first-tool)
and tokens/s — also logged in the `agent_service` logs. The header
**×1/×2/×3/×4 / ⏸** control sets the real-time speed at which the simulated clock
auto-advances — at **×1 one simulated day lasts 5 real minutes**
(`SIM_DAY_REAL_MINUTES` in `.env`); ×k multiplies it.

### Memory / knowledge base

Memory uses the **native LangGraph persistence layer** (the current documented
approach):

- **Short-term (per conversation)** — a **Postgres checkpointer**
  (`AsyncPostgresSaver`) keyed by `thread_id` = chat session. History is restored
  on reload and never re-sent by hand.
- **Context window** — a `langmem` **`SummarizationNode`** runs as the
  `pre_model_hook`, summarizing old turns above `CONTEXT_MAX_TOKENS`. Together
  with a compact `get_field_state` (summary instead of all 100 cells) this fixes
  the previous *"Context size exceeded"* errors.
- **Long-term (cross-session)** — a **Postgres Store** (`AsyncPostgresStore`,
  namespace `("agroagent", <field_id>, "memories")`) exposed to the agent via
  `manage_memory` / `search_memory` tools, so it remembers facts across sessions.
- **Semantic search** (optional) — set `EMBEDDINGS_BASE_URL` / `EMBEDDINGS_MODEL`
  / `EMBEDDINGS_DIMS` in `.env` to an OpenAI-compatible embeddings endpoint; the
  Store then indexes memories with **pgvector** (the Postgres image is
  `pgvector/pgvector:pg16`). Leave them empty to keep long-term memory without
  semantic search. The checkpointer/store tables are created automatically at
  startup (not via Alembic).

### Smoke tests

```bash
docker compose cp scripts/sprint2_smoke_test.py mcp_server:/app/t.py && docker compose exec mcp_server python /app/t.py
docker compose cp scripts/sse_smoke_test.py mcp_server:/app/s.py && docker compose exec mcp_server python /app/s.py
```

### Unit tests

```bash
pip install pytest && python -m pytest tests -q     # 45 tests, no database needed
```

`tests/test_no_leakage.py` is the one that matters: it fails if the forecast ever
starts leaking the truth again — a bug that is invisible from the outside, because
the game simply looks like it is working very well.

### Weather model — update and verify

```bash
python scripts/sync_model.py --check            # is the artefact still the published one?
python scripts/sync_model.py                    # pull it, verify it, then write it
python scripts/fetch_weather_data.py            # 365-day offline fallback tape

# does the forecast still behave like a forecast, inside a running game?
docker compose cp scripts/verify_forecast_skill.py mcp_server:/app/v.py
docker compose exec mcp_server python /app/v.py --days 120

# does the disease still hit its target incidence with real weather?
docker compose cp scripts/calibrate_disease.py mcp_server:/app/c.py
docker compose exec mcp_server python /app/c.py --days 60
```

Training, baselines, skill scores, reliability curves and the pre-registered stop
criterion live in
[rain-tomorrow](https://github.com/AlexBenin01/rain-tomorrow), which **refuses to
ship a threshold that does not beat calibrated persistence by a stated margin**.
`sync_model.py` verifies a candidate before replacing the mounted one: an artefact
that does not reproduce its own reference probabilities is never written.

## Simulation scope (MVP)

| Aspect | Choice |
|---|---|
| Crop | Grapevine (*Vitis vinifera*) |
| Field | 10×10 grid, 100 m² per cell |
| Diseases | PlantVillage grape classes: Black Rot, Esca (Black Measles), Leaf Blight |
| Sensors per cell | Soil moisture, soil temperature, nutrient index |
| Weather | **Real ERA5 record** (Conegliano, Veneto): rainfall, humidity, temperature, leaf wetness, pressure, cloud cover, wind |
| Forecast | Rain probability at +1 day from a logistic regression trained on 2016–2023, verified in-game against the observed record |
| Photos | Simulated — placeholder images out of the box; PlantVillage subset (CC BY 4.0) recommended |
| Game modes | Normal / Hard / Apocalypse (disease spread, recovery, delivery scaling) |
| Inventory | Curative products ordered by the agent, with variable simulated delivery time |

## Image dataset (PlantVillage)

The placeholder generator writes light synthetic images under
`data/images/{healthy,diseased/<class>}`. To use realistic photos, drop a subset
of the **PlantVillage** grape classes into the same folders (the app serves
whatever is there):

```bash
# Kaggle CLI (needs a kaggle.json token)
kaggle datasets download -d vipoooool/new-plant-diseases-dataset
# from the archive, copy ~10–20 images per class into:
#   data/images/diseased/black_rot/     <- Grape___Black_rot
#   data/images/diseased/esca/          <- Grape___Esca_(Black_Measles)
#   data/images/diseased/leaf_blight/   <- Grape___Leaf_blight_(Isariopsis_Leaf_Spot)
#   data/images/healthy/                <- Grape___healthy
```

Any `.jpg/.jpeg/.png` works; `capture_field_photo` picks one at random per cell,
and a representative image per disease is shown in the sensor panel when you
click a diseased cell (even before any photo is taken).

**Lab vs field — important.** PlantVillage images are shot in a **lab** (uniform
background). A farmer's real photo is **in the field** with a complex background,
so models/recognition tuned only on PlantVillage are over-optimistic on real
photos. For realistic testing of the upload-and-recognize flow, also grab
**in-the-wild** datasets:
- **PlantDoc** — real-field, annotated: https://github.com/pratikkayal/PlantDoc-Dataset
- **PlantWild / PlantSeg** — large in-the-wild sets (papers linked in the plan)
- **Roboflow Universe** — search "grapevine disease" / "grape leaf disease"

### Photo upload & vision diagnosis

A farmer can **upload a real photo** of a plant: click a cell, attach a photo
with the 📷 button in chat, and ask *"che malattia è?"*. The (multimodal) model
looks at the image, identifies the vine disease, and calls `apply_diagnosis` to
set the disease on that cell — then the normal inventory/treatment flow applies.
Uploaded photos are stored **durably** on the host under `./uploads/` (bind
mount, survives `docker compose down -v`) and served from `/uploads`. Requires a
multimodal LLM endpoint that supports the OpenAI `image_url` format.

## MCP tools exposed to the agent

`get_field_state` · `get_cell_detail` · `capture_field_photo` · `get_weather_summary` ·
`get_rain_forecast` · `get_forecast_skill` · `move_focus_area` · `create_checkpoint` ·
`start_treatment` · `advance_simulation_time` · `query_disease_catalog` ·
`get_care_protocol` · `query_inventory` · `order_product` · `apply_diagnosis`

## Data & attribution

Weather data from the [Open-Meteo](https://open-meteo.com/) archive API
(**CC BY 4.0**), derived from the **ERA5 / ERA5-Land** reanalysis produced by the
**Copernicus Climate Change Service (C3S)** at ECMWF. Neither the European
Commission nor ECMWF is responsible for any use of this data.

A note on scope: the weather is a **single grid point**, not a spatial field. At
vineyard scale the weather is uniform, so spatial downscaling would be wasted
work — this is a decision, not an oversight.

## Stack

**Backend:** Python, FastAPI, MCP Python SDK (FastMCP), LangGraph (+ langmem), SQLAlchemy + Alembic, PostgreSQL + pgvector
**Frontend:** Vanilla JS (ES modules), Canvas 2D, Server-Sent Events
**Infra:** Docker Compose (postgres, mcp_server, agent_service, frontend)
**LLM:** any OpenAI-compatible endpoint — reference: multimodal Qwen3.6-35B-A3B (GGUF) on llama.cpp (Colab A100)

## Roadmap

- [x] Technical design & security review
- [x] Sprint 1 — Foundation: Compose, DB schema, migrations, seed data, first MCP tools
- [x] Sprint 2 — Simulation engine: weather ticks, disease spread, simulated-time tasks, SSE
- [x] Sprint 3 — LangGraph agent: MCP client, ReAct graph, chat endpoint
- [x] Sprint 4 — UI: canvas grid, focus box, sensor panel, chat
- [x] Sprint 5 — Polish: timeline, inline photos, full demo flow
- [x] Sprint 6 — Gameplay: game modes, agent-managed inventory with variable
  deliveries, ×2/×3/×4 real-time accelerator, token-by-token streaming with
  TTFToken/TTFtool metrics, PlantVillage-aligned disease catalog
- [x] Sprint 7 — Memory & time: LangGraph persistence (Postgres checkpointer +
  Store), langmem summarization + compact tool outputs (fixes context overflow),
  optional pgvector semantic memory, real-time clock (1 sim day = 5 real min),
  quieter MCP logs
- [x] Sprint 8 — Photo diagnosis & observability: farmer uploads a real photo
  (durable host storage), multimodal agent recognizes the vine disease and applies
  it to the cell (`apply_diagnosis`), disease reference image on cell click; live
  LLM observability panel (TTFToken/TTFtool/tokens-per-sec); Qwen3 thinking disabled
  for ~70× lower latency
- [x] Sprint 9 — Real weather & a verified forecast: the simulator replays a real
  365-day ERA5 record instead of drawing i.i.d. samples; a logistic regression
  trained on 2016–2023 predicts tomorrow's rain probability (BSS +0.21 on 580 held-out
  days) and is scored in-game against the observed record; leaf wetness replaces mean
  humidity in the disease model, with primary/secondary infection separated and
  calibrated by measurement; closed a leak where today's "forecast" *was* tomorrow's
  weather, verbatim
- [ ] Next: end-of-season scoring & budget economy, OAuth 2.1 on `/mcp` if ever
  exposed, in-field fine-tuned classifier as a fallback to the multimodal model
