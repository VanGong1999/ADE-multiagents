<div align="center">

# OmniOCR-Hub

**Turn a scan into a structured record you can trace back to the page.**

Local document processing · Multi-engine OCR · ADE agents · Human review

[简体中文](README.md)　/　**English**

[Quick start](#start)　·　[Workbench](#workbench)　·　[OCR engines](#engines)　·　[ADE workflow](#ade)　·　[API & SDK](#api)　·　[Evaluation](#eval)

</div>

[Mac setup and batch OCR](WORKBENCH-START.md#english) · [Workbench guide](WORKBENCH.md)

Back up the database and artifact directory before upgrading. Migration `0022` supports both previously shipped `0020` schemas. It adds any missing review note or number index column and keeps existing values.

Page one of a purchase contract says **¥293,618.67**. An attachment on page four says **¥18,600.00**. Both numbers are legible. Which one belongs in the contract total?

Select a field in OmniOCR-Hub to jump to its source. Read the surrounding lines, compare the candidates and decide whether to accept a value, correct it or leave the question open. In the example below, processing has finished and two critical fields still need review.

[![English workbench showing a four-page synthetic contract, text overlays, field values, source pages and review states](docs/images/workbench-en.png)](docs/images/workbench-en.png)

> **Source preview · 0.1.0.dev0 · MIT**  
> The screenshots use generated documents and a deterministic test provider. The quick start uses the CPU pipeline. Once dependencies and language packs are installed, the basic workflow runs offline without a GPU or cloud credentials.

## What you can build

| Use case | Work in the viewer | Take downstream |
| --- | --- | --- |
| Contract intake | Check identifiers, parties, totals, dates and signers across the main document and annexes | Fields with citations and review status, revision history, spreadsheets |
| Invoice reconciliation | Compare line items, taxes and totals, including rows that continue on another page | Tables, row evidence and unresolved discrepancies |
| Scan recovery | Compare skew correction, motion recovery or stamp suppression with the original | Source images, processing decisions and alternative readings |
| Search and retrieval | Keep page references and relationships within each document | Markdown, JSONL, searchable PDF and structured records for an index |
| Engine selection | Run competing OCR and extraction strategies on matching inputs | Field-level errors, omissions, conflicts and review workload |

<a id="start"></a>
## Quick start

Use **Linux, Python 3.12, uv, Node.js 22.12+ and npm**. Run the commands from the project root. For a CLI-only installation, skip the npm steps.

### 1 · Install the local tools

CPU OCR uses Tesseract. The mixed Chinese and English examples use the `chi_sim` and `eng` language packs and a CJK font. On Debian or Ubuntu, install any missing packages as needed.

```bash
sudo apt-get install tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng fonts-noto-cjk
tesseract --list-langs

uv sync --frozen
npm --prefix web ci
npm --prefix web run build
```

### 2 · Parse your first contract

Start with two reproducible synthetic PDFs. The commands below create a workspace, process the first PDF and verify the exported archive.

```bash
uv run --frozen omniocr dataset generate --profile smoke --count 2 --seed 1000 --out ./var/demo

uv run --frozen omniocr workspace init --var ./var/workspace

uv run --frozen omniocr parse ./var/demo/smoke-1000.pdf \
  --profile cpu --template purchase_contract --languages auto \
  --var ./var/workspace --out ./var/exports

uv run --frozen omniocr verify-export ./var/exports/export.zip
```

The CLI prints the job status, document ID, revision and output paths. Open `var/exports/result.json` and find `contract_no` in `fields`. Here are three properties from a sample result.

```json
{
  "name": "contract_no",
  "raw": "HT-2025-1625",
  "disposition": "needs_review"
}
```

`raw` preserves the original reading. Each `page_index` in `evidence` starts at zero, while the viewer labels the first page as page 1. A `needs_review` value is awaiting a decision. `verify-export` checks the manifest and file integrity. Use the source page to confirm that the field belongs to the right contract.

### 3 · Open the workbench

```bash
uv run --frozen omniocr serve --profile cpu --var ./var/workspace --supervise
```

Open the `workbench` URL printed by the server. Sign in using the contents of the `key_file` returned during workspace initialization. The example creates `var/workspace/cli/api_key`. Keep that credential local and out of tickets, screenshots and version control.

The service binds to loopback on an available port. With `--supervise`, the parent keeps the listening socket and can restart a failed child up to five times. Press **Ctrl+C** to stop the service. Reuse the same `--var` directory to reopen the workspace.

<a id="workbench"></a>
## Your first review

1. **Import documents.** Try `smoke-1001.pdf` or files you have permission to use. Import up to 20 files at once. Start a mixed batch with automatic template selection and override the language or template for individual files.
2. **Triage the batch.** Open the batch from Jobs. Look for failed pages, incomplete cross-checks and conflicting readings. Inspect the page to see which engines actually returned results.
3. **Follow a field to its source.** Select the contract amount or identifier. Compare the highlighted area, nearby lines, page number and other candidates. Use `J` / `K` to move through fields, `N` for the next pending item and `E` for evidence.
4. **Record a decision.** A reviewer with the appropriate permission can claim the item and record a correction. Leave illegible text unresolved. Reprocessing creates a new revision and preserves earlier readings.
5. **Export for the next step.** Use XLSX for a business team, JSON for an application or Markdown and JSONL for retrieval. Carry the revision, references and pending decisions into the receiving system.

[![Batch view showing individual documents, progress and cross-check coverage](docs/images/batch-en.png)](docs/images/batch-en.png)

[Batch review](docs/adr/0024-batch-review.md) · [File-level review](docs/adr/0046-batch-review-files.md) · [Independent annotations and adjudication](docs/adr/0091-contract-references.md)

<a id="engines"></a>
## Choose an OCR path

| Input | Starting point | What to inspect |
| --- | --- | --- |
| PDF with selectable text | `--native-text auto` | Inspect the text layer by page. Use `verify` for an image-based cross-check |
| Scan or photograph | Tesseract (E09) in the CPU profile | Language packs, orientation and reading order across columns |
| Small print or faint digits | `--high-res-roi` | A 200 DPI PDF pass with eligible regions reread at 400 DPI |
| Slightly skewed scan | `--deskew` | Check that corrected boxes line up with the original page |
| Camera shake or a red stamp over text | Experimental `--scan-recovery`, including deskew | Compare the original and recovered readings. Keep fully obscured characters unknown |
| Two local OCR readings | Tesseract + PP-OCRv5 Mobile (E10) | Check routing, independent sources and disagreements. Both engines can make the same mistake |
| Separately hosted OCR services | Optional MinerU and GLM-OCR adapters | Verify contracts and authorization locally. Text-only evidence has no invented coordinates |

**Did the OCR engine read the image?** Force the image path on the same PDF, use a separate output directory and compare the evidence in both results.

```bash
uv run --frozen omniocr parse ./var/demo/smoke-1000.pdf \
  --profile cpu --template purchase_contract --native-text off \
  --languages auto --high-res-roi --mode audit \
  --var ./var/workspace --out ./var/image-only
```

<details>
<summary><strong>Optional · Run two OCR engines on your CPU</strong></summary>

The Mobile path needs ONNX Runtime and a pair of model files. The explicit `--fetch` option downloads public weights. Check their terms first. If you already have the files, supply their directory and omit `--fetch`.

```bash
uv sync --frozen --extra ppocr
.venv/bin/omniocr ppocr-models ./var/models/ppv5 --fetch
.venv/bin/omniocr parse ./var/demo/smoke-1001.pdf \
  --profile cpu --ppocr-models ./var/models/ppv5 \
  --engine E10 --engine E09 --mode audit --native-text off \
  --template purchase_contract --languages chi_sim \
  --var ./var/workspace --out ./var/dual
```

To use both engines in the UI, stop the existing service and launch `.venv/bin/omniocr serve --profile cpu --var ./var/workspace --ppocr-models ./var/models/ppv5`. Select the two-engine option during import. Include `--extra ppocr` when syncing this environment again.

[Model files, versions and checksums](docs/adr/0055-local-ppocr.md) · [Page-level language selection](docs/adr/0022-page-language.md)

</details>

<details>
<summary><strong>Optional · Service adapters and model proposals</strong></summary>

MinerU can supply layout candidates with coordinates. GLM-OCR can provide a second text reading. Operators must verify their own service contracts, input scope, output ownership, resource limits and stop conditions. This distribution supplies no service credentials, active grants or model weights. PaddleOCR-VL is a separate integration from PP-OCRv5 Mobile and is disabled by default.

The DeepSeek adapter supports controlled sample verification. Model proposals remain separate from OCR evidence. Enabling external processing requires a server-side credential reference, approved data lineage, verified endpoint and model, spending limits, an authorization window and a kill switch. The workbench does not need provider keys.

[Dual-engine evidence](docs/adr/0021-dual-evidence.md) · [Local GLM scope](docs/adr/0042-local-glm.md) · [Per-project storage](docs/adr/0045-local-output.md) · [Engine registry](docs/operations/capability-registry.md)

</details>

<a id="ade"></a>
## How the ADE agents work together

Open the process timeline to inspect the work behind a result. When a page is incomplete, follow its dispatch, candidate readings, retries and final revision.

[![ADE timeline showing processing stages and execution details](docs/images/flow-en.png)](docs/images/flow-en.png)

```mermaid
flowchart LR
  A[Inspect] --> B[Render] --> C[Recognize by page]
  C --> D[Reconcile] --> E[Ground evidence]
  E --> F[Extract fields] --> G[Verify]
  G -->|Eligible region| H[Repair]
  H -->|Within budget| C
  G -->|Record outcome| I[Finalize revision]
  I -->|Unresolved| J[Human review]
  I --> K[Exports and integrations]
```

- **Bounded plans.** Each plan pins agent, tool and skill versions. The broker rechecks permission, scope and budget before each operation.
- **Traceable joins.** The plan distinguishes required from optional results. Rereading the same source preserves its lineage and does not create an extra independent vote.
- **Recoverable work.** Durable handoffs, attempts and leases explain interruptions. A late worker that lost its right to commit cannot overwrite a completed revision. Event cursors let clients resume progress updates.
- **Separate business decisions.** A successful job can still contain fields that need review. Critical decisions depend on location, attribution, conflict checks and calibrated risk.

[Architecture and source map](docs/architecture.md) · [Process supervision](docs/adr/0092-ade-supervision.md) · [Recovery drills](docs/operations/drills.md)

<a id="api"></a>
## Integrate with your application

### Python SDK

Keep the workbench running. Open another terminal in the project root. Set `OMNIOCR_URL` to the printed `listening` address, without `/app/`. The example reads the workspace credential directly from its local file.

```python
import os
from pathlib import Path
from omniocr.sdk import Client

key = Path("var/workspace/cli/api_key").read_text().strip()
with Client(os.environ["OMNIOCR_URL"], key) as client:
    job = client.submit(
        "var/demo/smoke-1001.pdf",
        options={"schema": {"template": "purchase_contract"}},
    )
    status = client.wait(job["job_id"], timeout=600)
    if status["status"] not in {"succeeded", "partial"}:
        raise RuntimeError(status["status"])
    result = client.result(job["job_id"])
    for field in result["fields"]:
        pages = sorted({e["page_index"] + 1 for e in field["evidence"]})
        print(field["name"], field["disposition"], pages)
```

Run the [complete SDK example](examples/sdk_quickstart.py) with the following commands in Bash. It prints the synthetic field values and writes an XLSX file next to the input PDF. Avoid logging raw values when working with sensitive documents.

```bash
read -r -p "Listening URL: " OMNIOCR_URL
OMNIOCR_URL="$OMNIOCR_URL" OMNIOCR_API_KEY="$(cat var/workspace/cli/api_key)" \
  .venv/bin/python examples/sdk_quickstart.py var/demo/smoke-1001.pdf
```

### HTTP API

Use `Authorization: Bearer <workspace credential>`. Discover operations for the current principal first. The running service publishes request and response schemas at `/openapi.json`.

| Operation | Method and path | Integration detail |
| --- | --- | --- |
| Discover capabilities | `GET /api/v1/capabilities` | Check allowed operations, engines, templates and limits |
| Submit a document | `POST /api/v1/jobs` | Send multipart `file` and `options`. Reuse `Idempotency-Key` when retrying the same submission |
| Follow progress | `GET /api/v1/jobs/{job_id}/events` | Resume the SSE stream with `Last-Event-ID` |
| Read a revision | `GET /api/v1/jobs/{job_id}/result` | Handle `partial` results and field-level review states |
| Check references | `POST /api/v1/documents/{document_id}/verify` | Validate evidence on the selected revision |
| Export | `POST /api/v1/documents/{document_id}/exports` | Pin the revision and select an output format |

For a custom schema, start with [the example field definitions](examples/contract_fields.json) and replace `--template purchase_contract` with `--fields examples/contract_fields.json`. See the [API index](docs/llms.txt) for additional operations.

<a id="eval"></a>
## Measure the results

Use the benchmark view to compare the original, a degraded image and the recovered result on matching inputs. The generator covers **12 transformations** across blur, compression, rotation, perspective, noise, shadows, contrast, occlusion, downsampling, watermarks and stamps. Generating these conditions and recovering text under them are separate capabilities.

One [combined-degradation comparison](docs/adr/0028-combined-scan.md) used two synthetic contracts in its second group, eight images per contract and six fields per image. The previous strategy matched **15 of 96** fields. The updated strategy matched **88 of 96**, leaving six omissions and two transcription errors. The images share source documents. For production decisions, evaluate independently sourced documents with blinded labels and track incorrect automatic acceptance on critical fields.

[Reproduction guide](docs/benchmarks/README.md) · [Image processing registry](docs/algorithms/cv-register.md) · [Synthetic transformations](docs/adr/0025-augment12.md)

## Troubleshooting

| Symptom | First check |
| --- | --- |
| Workbench does not load | Confirm the process is running, open the current `workbench` URL and build the frontend before starting from source |
| Chinese text is missing | Look for `chi_sim` in `tesseract --list-langs` and check page language and font availability |
| Only one reading appears | Inspect capabilities, page routing, text-layer use and the model directory |
| A rerun shows an old result | Compare workspace, job ID, revision and idempotency key. Use a fresh output directory for each experiment |
| The job succeeded but the amount needs review | Compare words and digits, gross and net amounts, deposits and totals, and any competing candidates in annexes |

## Development and distribution

```bash
make check
npm --prefix web test
make preview-package
```

`make check` runs Python formatting and lint checks, type checks, non-live tests and traceability checks. `make preview-package` requires installed frontend dependencies and a cached build backend. Install Playwright Chromium before browser tests. Use synthetic or approved public fixtures for contributions.

[Contributing](CONTRIBUTING.md) · [Security and privacy](SECURITY.md) · [Changelog](CHANGELOG.md) · [Traceability](docs/requirements-traceability.csv) · [Citation](CITATION.cff)

Project code is distributed under the [MIT license](LICENSE). Third-party software, models, fonts and input documents remain subject to their own terms. See the [third-party notices](docs/licenses/README.md).
