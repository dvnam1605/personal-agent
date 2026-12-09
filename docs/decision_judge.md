# Decision judge (optional reranking)

Document questions are answered from a dense search (top 50, at most 16 chunks, no per-document cap). A fine-tuned LLM judge (DecisionRAG) can reorder those candidates. One switch in `.env` controls it:

| `DECISION_JUDGE__ENABLED` | What the knowledge route does |
|---|---|
| `false` (default) | dense order as is — no judge, nothing else to run |
| `true` | the judge reorders the top `DECISION_JUDGE__RERANK_DEPTH` (40) dense candidates |

On the 201-query evaluation set (169 answerable), the round-2 judge raised Hit@1 from 0.734 to 0.864 and nDCG@5 from 0.790 to 0.873. The cost is about 25 s more per question on a Kaggle T4. If the judge cannot be reached, the dense order is kept and a warning is logged, so a stopped judge never breaks answering.

The judge is any OpenAI-compatible endpoint that returns first-token `logprobs`. The training notebook (`scripts/training/decision_judge/kaggle_train_decision_judge.ipynb`) writes `lora/`, `merged/` and `metrics.json`; copy `"temperature"` from `metrics.json` into `DECISION_JUDGE__TEMPERATURE` (round 2: `1.2949`). After any change to `DECISION_JUDGE__*`, run `docker restart assistant_backend`.

**With a GPU on the machine** (about 10 GB VRAM or more for the 16-bit 4B model; a 4 GB card is not enough). Serve `merged/` with a vLLM version that supports the base model:

```bash
vllm serve ./merged --served-model-name decision-judge --enable-prefix-caching --max-logprobs 20 --port 8001
```

```env
DECISION_JUDGE__ENABLED=true
DECISION_JUDGE__BASE_URL=http://host.docker.internal:8001/v1   # the backend runs in Docker
DECISION_JUDGE__TEMPERATURE=1.2949
```

**Without a GPU** — serve the judge on a free Kaggle GPU. CPU inference is too slow (40 candidates per question).

1. Upload `lora/` as a **private** Kaggle dataset.
2. Copy `scripts/training/decision_judge/kaggle_serve_judge.ipynb` and fill in `API_KEY` (a random secret) and `NTFY_TOPIC` (a private, hard-to-guess topic name). The repository copy keeps `<set-me>` placeholders; never commit the filled copy.
3. Run it on Kaggle with a GPU (T4) and the dataset attached. It loads the LoRA in 4-bit, opens a Cloudflare quick tunnel and posts the `https://….trycloudflare.com/v1` URL (never the key) to `https://ntfy.sh/<NTFY_TOPIC>`. Requests without the key get 401.
4. Point the backend at it and restart:

```env
DECISION_JUDGE__ENABLED=true
DECISION_JUDGE__BASE_URL=https://<from ntfy>.trycloudflare.com/v1
DECISION_JUDGE__API_KEY=                # the API_KEY you set in step 2
DECISION_JUDGE__TEMPERATURE=1.2949
DECISION_JUDGE__TIMEOUT_SECONDS=120   # remote GPU over a tunnel
```

The session stops after `SERVE_HOURS` (3 h) and counts against the account's weekly Kaggle GPU quota. Each run gets a new tunnel URL, so update `DECISION_JUDGE__BASE_URL` and restart the backend. When the session ends, set `DECISION_JUDGE__ENABLED=false`. Left on, answers fall back to dense: after `DECISION_JUDGE__BREAKER_FAILURES` (2) failed reranks in a row the judge is skipped for `DECISION_JUDGE__BREAKER_COOLDOWN_SECONDS` (60), then one question tries it again. One rerank never waits longer than `DECISION_JUDGE__DEADLINE_SECONDS` (twice the per-request timeout when unset).

`DECISION_JUDGE__MIN_SCORE` (default `0`, off) drops candidates the judge scores below it, which shortens the answer prompt; the best candidate is always kept. Choose the value from the judge scores on the evaluation set before turning it on.
