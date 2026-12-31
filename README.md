# Personal AI Assistant

A Vietnamese-speaking personal assistant for Google Workspace and your internal document library.

You ask in plain sentences. It reads your calendar, mail and Drive, answers from your documents with citations, prepares meetings and writes reports. Reading happens right away; anything that sends, schedules or deletes waits for your approval.

![Noat — home screen](docs/screenshots/assistant-light.png)

An answer from the document library, with numbered citations (invented sample data):

![A cited answer](docs/screenshots/answer-light.png)

## What it does

| Area | Examples |
|---|---|
| Calendar, Gmail, Drive, Tasks | "Lịch ngày mai?", "Đọc email mới nhất từ anh Nam", "thêm việc: gọi anh Nam hạn thứ 6" |
| Internal documents | Answers with document, section and page citations; counts and lists come from SQL ("có bao nhiêu quyết định năm 2025"); relations between documents; follow-up questions; figures and formulas |
| Multi-step requests | "Tra quy chế công tác phí, xem lịch tuần sau rồi soạn email báo cáo cho An": planned and run by agents |
| Document generation | Reports, proposals, minutes as `.docx`, tables as `.xlsx`: outline → you approve → write → self-review |
| Proactive | Morning briefing, meeting brief 30 minutes before, follow-up suggestion after, important-mail alerts, minutes from Meet transcripts |
| Goals, watches, routines | "Đặt mục tiêu…", "Báo tôi khi nam@… trả lời", "Tạo quy trình mỗi thứ 6 lúc 17h: tổng hợp email tuần này" |
| Also | Spreadsheet analysis (the model writes a query plan, never code), long-term memory you control, web search (on request, for live topics such as prices or news, or when your documents have no answer), Telegram bot, MCP server |

## How it works

### Request flow

Every message goes through `POST /query` (or `/query/stream` for SSE). The turn is read first, then a triage picks one of four paths.

```mermaid
flowchart LR
    Q[User message] --> TR[Read the turn<br/>source · follow-up · full question]
    TR --> T{Triage}
    T -->|one source, one task| D[Direct handler<br/>calendar · mail · tasks · commands]
    T -->|document question| K[Knowledge pipeline]
    T -->|known workflow| W[Fixed workflow<br/>meeting prep · follow-up]
    T -->|several sources| S[Agentic supervisor]
    S -. failure .-> R[Rule pipeline fallback]
    D & K & W & S & R --> G{Writes anything?}
    G -->|no| A[Answer]
    G -->|yes| P[Approval card] --> A
```

Single-domain requests stay on the fast paths (about one LLM call). Only requests that span several sources go to the agents.

Reading the turn is what makes follow-ups work. One small LLM call, with word rules as the fallback, says which source the message is about and whether it continues the previous answer, and rewrites it as a full question. "Mail thứ 2 nói gì?", "bài đầu tiên" or "cái cuối" point at an item of the last list; a name mentioned earlier in the conversation is recalled the same way. A follow-up about a listed mail opens that mail and reads the public pages it links to, through a reader that refuses private addresses.

### Agentic supervisor

Built on LangGraph. An LLM planner splits the request into a task graph. Specialist agents run their tasks in parallel where the graph allows, each in a ReAct loop over **read-only** tools.

```mermaid
flowchart TB
    P[Planner<br/>task DAG] --> V[Validate]
    V --> X[Run ready tasks in parallel]
    X --> KA[Knowledge agent<br/>retrieval · web]
    X --> CA[Calendar agent<br/>calendar]
    X --> MA[Communication agent<br/>gmail · drive]
    KA & CA & MA --> E{All done?}
    E -->|missing context| RP[Replan] --> X
    E -->|yes| SY[Write the answer]
    MA -. propose_action .-> AP[Email draft → recipient check → critic → approval]
```

- An agent that wants to write never calls a write tool. It proposes the action, and you approve exactly what it proposed.
- Tool calls use native OpenAI function calling over the gateway.
- A task that only needs documents skips the ReAct loop and calls the knowledge pipeline directly; its citations are renumbered into the final answer.
- If a run fails or times out, the rule pipeline answers instead. Switch with `AGENTIC__SUPERVISOR_MODE=agentic|rules`.

### Knowledge pipeline (answering from documents)

```mermaid
flowchart LR
    Q[Question] --> SH{Answer shape}
    SH -->|count · list · filter| SQL[SQL over document profiles]
    SH -->|who · replaced · based on| REL[Relation table]
    SH -->|content| H[Dense search<br/>top 50]
    H --> J[Optional judge rerank]
    J --> F[Keep up to 16 passages<br/>→ expansion to parent sections]
    F --> B[Evidence packing within budget]
    B --> SU{Sufficient?}
    SU -->|no| RT[Bounded retry or say what is missing]
    SU -->|yes| SY[Synthesis with citations E1…]
```

Retrieved text reaches the model only inside an injection boundary. Images reach it only as descriptions; the real figure is placed under the step that cites it.

Document questions use the dense order as is, with no cap per document: an answer often sits in several neighbouring passages of one long document. A fine-tuned LLM judge can reorder the candidates when `DECISION_JUDGE__ENABLED=true` (off by default). It is asked one yes/no question per candidate and its score is the probability of "Yes" read from the first token: see [docs/decision_judge.md](docs/decision_judge.md).

### Ingestion pipeline

```mermaid
flowchart LR
    F[PDF · DOCX · MD · XLSX] --> PA[Parse to a section tree<br/>Docling · PyMuPDF · openpyxl]
    SC[Scanned PDF] --> OCR[Offline OCR<br/>PaddleOCR-VL] --> PA
    PA --> FO[Formulas → LaTeX]
    FO --> IM[Images stored by hash<br/>and described by a vision model]
    IM --> PR[Profile<br/>type · number · date · signer]
    PR --> CH[Parent chunks by section]
    CH --> RE[Relations]
    RE --> CC[Child chunks by sentence]
    CC --> EM[Vietnamese embeddings]
    EM --> DB[(PostgreSQL<br/>pgvector + full-text)]
```

Profiles use rules first and call the LLM only when ambiguous. A new version is activated atomically, and an unchanged file is skipped by fingerprint.

### Approvals

```mermaid
sequenceDiagram
    participant A as Assistant
    participant U as You
    participant G as Google
    A->>U: Approval card (exact parameters)
    U->>A: Approve
    A->>A: Single-use signed token, bound to run and proposal
    A->>G: Execute the write
```

The card shows what will be written, and nothing different is stored or executed. A proposal that would have to be cut or redacted is refused.

### Proactive jobs

A background worker wakes every minute and runs each job for each user who has connected Google: briefing, meeting prep, follow-up, minutes, mail watch, watcher, goals, routines. Results go to the notification bell (pushed over SSE) and to Telegram. The jobs only read and suggest.

## Safety

- Every write to Google (calendar, mail, Drive, tasks) needs approval. Approval tokens are single-use.
- Document and tool content is untrusted: it is wrapped in an injection boundary and can never act as instructions.
- Each account sees only its own data, plus the shared corpus.
- In staging and production, self-registration is closed and session tokens are checked against an active account.

## Quick start

You need Python 3.11–3.14 with [uv](https://docs.astral.sh/uv/), Docker (on Windows inside WSL), and an OpenAI-compatible LLM gateway (the project uses 9router). Node 22 is only needed for frontend work.

```bash
uv sync --extra dev
cp .env.example .env      # fill it in, never commit it
docker compose up -d      # Postgres, Redis, backend (runs migrations), frontend
ADMIN_EMAIL=admin@example.com uv run python scripts/create_admin.py
```

Key `.env` settings:

| Setting | Purpose |
|---|---|
| `SECURITY__API_KEY`, `SECURITY__APPROVAL_SIGNING_KEY` | API key and approval signing key (≥ 32 characters) |
| `POSTGRES_*`, `REDIS_PASSWORD` | Database and cache credentials |
| `ROUTER_BASE_URL`, `ROUTER_API_KEY`, `ROUTER_MODEL` | LLM gateway; the model must accept images and tool calls |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE__POST_CONNECT_URL` | Google OAuth and where the browser returns |
| `AGENTIC__SUPERVISOR_MODE` | `agentic` (default) or `rules` for multi-source requests |
| `SECURITY__ALLOW_REGISTRATION` | Self-registration; unset = open only in development |
| `TELEGRAM__BOT_TOKEN`, `WEB_SEARCH__API_KEY` (Tavily), `PROACTIVE__*` | Optional: Telegram bot, web search, proactive schedule |

Then open http://localhost:5173 and press **Kết nối** (Connect) to link Google. The API docs are at http://127.0.0.1:8000/api/v1/docs.

After a Python change, `docker restart assistant_backend` is enough (`./app` is mounted). After rebuilding images, run `docker builder prune -af` so the WSL disk does not grow.

## Ingesting documents

Put files under `data/<folder>/` (never committed) and ingest them inside the backend image, which has the GPU. Stop the backend first:

```bash
docker stop assistant_backend
docker compose run --rm --no-deps --entrypoint /app/.venv/bin/python \
  backend scripts/ingestion/ingest_corpus.py --root data/DoAn   # --force to re-ingest
docker start assistant_backend
```

Add `--prune` to archive the documents under `--root` whose file was deleted, renamed or moved (`--prune --dry-run` only lists them). `scripts/backfill/` refreshes profiles, relations or formulas without parsing again (each script has `--dry-run`). Scanned PDFs go through offline OCR first: see [docs/ocr.md](docs/ocr.md).

## Other ways in

- **API:** `POST /query` with `Authorization: Bearer <token>` or `X-API-Key`. A write returns `approval_id`; approve it with `POST /approvals/{id}/approve {"execute": true}`. Documents are generated with `POST /documents/outline` → `/documents/{id}/approve` → `/documents/{id}/download`.
- **Telegram:** set `TELEGRAM__BOT_TOKEN`, then in the app open Cài đặt → Telegram → Tạo mã liên kết and send `/link <code>` to the bot. Approvals come as buttons. The bot uses long polling, so no public address is needed.
- **Voice:** run `uv run python scripts/fetch_speech_models.py` once (about 280 MB into `models/speech/`), then press the microphone in the chat box or send a voice message to the bot. Speech is transcribed on this machine and the audio of these messages is never stored.
- **Recordings ("Ghi âm" tab):** record in the browser or upload a file (up to `RECORDING__MAX_MINUTES`, 60 by default). A background process transcribes it by speaker; you can listen, correct words, name and merge speakers, then read the summary and create minutes or a report as Word (kept under "Tạo tài liệu"). The audio stays in `storage/recordings/` and is deleted after `RECORDING__AUDIO_RETENTION_DAYS` (30); the transcript stays until you delete it. Audio never leaves the machine; the transcript text goes to the configured language model for the summary and reports. Speaker separation needs Linux, which the backend image is; elsewhere the transcript has a single speaker.
- **Speech models:** recognition uses [Gipformer 1.5](https://huggingface.co/g-group-ai-lab/gipformer1.5-68M-rnnt) (CC BY-NC 4.0, **non-commercial use only**); punctuation uses [CunCAPU](https://github.com/cun-research/CunCAPU) by Nguyễn Trung Nhẫn (Cún Research), CC BY-SA 4.0; speakers use [Nemotron-3-Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) (OpenMDW 1.1) with [NeMo-Speech.cpp](https://github.com/NVIDIA/NeMo-Speech.cpp), and ERes2NetV2 from [3D-Speaker](https://github.com/modelscope/3D-Speaker) (Apache 2.0).
- **MCP:** `scripts/mcp_server.py` is a stdio server (`ask_assistant`, `list_notifications`, `list_memories`, `remember`) for Claude Desktop and other agents. It has no approval tool, so writes still need your approval.
- **Google Workspace MCP (optional):** with `GOOGLE_MCP__ENABLED=true` the agentic path reads Gmail, Calendar, Drive and Tasks through Google's MCP servers instead of REST (`app/integrations/google_mcp/`). Writes still go through your approval. See `docs/plans/google-workspace-agent-access.md` for the Google Cloud setup.
- **Ask about a Drive file in chat:** "tóm tắt file X trên Google Drive" finds the file by name, reads it (MCP when enabled, else REST, read-only) and answers from its text; the next turns ("trong file đó, …") keep answering from the same file.

## Repository layout

```
app/
  api/            routers (query + SSE, documents, approvals, auth, …) and request identity
  services/
    routing/      triage, QueryOrchestrator, agentic bridge, rule workflows
    retrieval/    search/ → evidence/ → answer/, plus metadata/ (SQL) and relations/
    ingestion/    parsing/, profiling/, relations/, chunking/, enrichment/
    documents/    report and table generation, docx/xlsx rendering
    proactive/    worker and jobs/
    approvals/, google/, context/, telegram/, speech/, recordings/, …
  harness/        LangGraph supervisor, live tool executor
  agents/         specialist agents and the ReAct runner
  tools/, integrations/   tool declarations and Google/Tavily/Telegram clients
  core/, domain/, infrastructure/   settings, models, database and Redis
frontend/src/     React app (Vite)
scripts/          ingestion/, backfill/, benchmarks/, create_admin.py, mcp_server.py
alembic/          migrations
tests/            unit/ (mirrors app/), integration/, e2e/, evaluation/
```

## Development

```bash
uv run pytest                              # integration tests skip without Postgres
uv run ruff check app tests scripts && uv run ruff format --check app tests scripts
uv run pyright
cd frontend && npx tsc -p tsconfig.app.json --noEmit && npx oxlint src && npm run build
```

Quality benchmarks: `scripts/benchmarks/eval_rag.py` (answers, needs the backend and an LLM) and `scripts/benchmarks/eval_agent.py` (agent behaviour, offline).

Coding conventions and every CI step to run before a push are in [AGENTS.md](AGENTS.md).

## Stack

FastAPI · LangGraph · React (Vite) · PostgreSQL 16 + pgvector · Redis 7 · Docling / PyMuPDF / openpyxl · PaddleOCR-VL · Vietnamese embedding and reranking · Google Calendar / Gmail / Drive / Tasks
