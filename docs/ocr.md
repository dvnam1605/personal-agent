# Scanned PDFs (OCR)

Scanned (image-only) PDFs are processed **outside** the runtime, on a GPU machine, and the resulting Markdown is ingested. The `paddleocr_vl_1_6` engine uses the finetuned PaddleOCR-VL 1.6 checkpoint (round 11): a local transformers folder with `config.json`, `model.safetensors`, the `*_paddleocr_vl.py` code and the tokenizer. It reads pages the same way as the OCR webapp's scan path: PP-DocLayoutV2 (CPU) finds the blocks and reading order, the VL model reads each block with its own prompt (`OCR:`, `Table Recognition:`, `Formula Recognition:`), and the blocks are assembled into Markdown (HTML tables, `$$…$$` formulas). The code lives in `scripts/ingestion/ocr_vl/`.

Install into a separate venv, not the runtime one:

```bash
UV_PROJECT_ENVIRONMENT=~/.venvs/pai-ocr uv sync --frozen --python 3.12 --extra ocr-paddle   # or --extra ocr-surya
UV_PROJECT_ENVIRONMENT=~/.venvs/pai-ocr uv run --no-sync python scripts/ingestion/ocr_batch.py \
  --input-dir ./scanned_pdfs --output-dir ./parsed_md \
  --engine paddleocr_vl_1_6 --model-path /path/to/round11/ckpt --model-name round11 --device cuda:0
```

- `--model-path` is required (or set `OCR_VL_MODEL_PATH`). `--model-name` is only a readable label; it defaults to the checkpoint folder name.
- The `.ocr.json` sidecar records `engine_version` as `round11 sha256:dcdbc90e51ce; paddleocr 3.7.0; pipeline scan-v2`. The hash comes from the weight file, so switching checkpoints makes the next batch run OCR again and changes the ingestion fingerprint; so does raising `PIPELINE_VERSION`, which must happen whenever the Markdown output changes.
- Images, stamps and page margins (headers, footers, page numbers, footnotes) are left out of the Markdown; a table that spans two pages is merged into one.
- `--vram-gb` (default 5.5) caps the process's GPU memory, useful on a shared GPU. Ampere and newer GPUs run bf16; Turing (GTX 16xx, T4) runs fp16, as in the model's evaluation.
- On Windows, PyPI only ships CPU builds of torch. After syncing, reinstall the CUDA build of the same version, for example `uv pip install --python ~/.venvs/pai-ocr torch==2.13.0 torchvision==0.28.0 --index-url https://download.pytorch.org/whl/cu126 --reinstall-package torch --reinstall-package torchvision`.

Extracted images live in `storage/doc_images/` (also never committed) and are served through `GET /documents/images/{key}` only to users who can read a document that refers to them.

After OCR, ingest the Markdown folder like any other source (see the README, *Ingesting documents*).
