# kb-delta-sync

Python 3.11 syncs Markdown from Zendesk Help Center to Gemini File Search. The corpus combines [pinned article IDs](article_ids.json) with up to 60 published articles most recently updated. See the [manifest](data/manifest.json). Each file starts with an absolute `Article URL:` and a `Base URL:`. Relative and external link targets are preserved as authored.

## Setup and run

Copy `.env.sample` to `.env`. Set `GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME`. To initialize an empty store, run `python upload.py` once and save the printed store name.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python main.py
python ask.py "How do I add a YouTube video?"
python -m pytest -q
docker build -t kb-delta-sync .
docker run --rm --env-file .env kb-delta-sync
```

## Synchronization

The added, updated and skipped decisions live in `main.py`, and `upload.py` wraps the Gemini File Search API and runs the single-file smoke test.

Every run compares Markdown SHA-256 against remote document metadata keyed by article ID. An edit is indexed and verified active before the previous version is deleted. An unavailable source article counts as failed and its remote copy is retained. An unpinned older article outside the top 60 is left untouched in the store, and an edit refreshes its `updated_at` so it can re-enter the top 60. The job logs added, updated, skipped and failed counts and exits nonzero on failure.

File Search uses 500 whitespace tokens per chunk with up to 50 overlap. The upload and document APIs do not expose the embedded chunk count. The log estimates it by sliding a 500-word window in 450-word steps over the source Markdown before API preprocessing. [Google File Search API](https://aistudio.google.com/api-reference/file-search/file-search-stores/upload-to-file-search-store)

## Daily run and assistant evidence

The daily job is deployed on GitHub Actions with a **02:00 UTC (09:00 Vietnam)** cron and supports manual runs via `workflow_dispatch`. Scheduled runs require the repository variable `ENABLE_GITHUB_DAILY_SYNC=true`.

| Verification | Selected | Added | Skipped |
| --- | ---: | ---: | ---: |
| Local discovery run | 83 | 53 | 30 |
| [GitHub Actions run](https://github.com/Long241005/kb-delta-sync/actions/runs/50081573118) | 83 | 0 | 83 |

**Assignment deviation** · In Google AI Studio Playground, Tools did not show a File Search store picker with Gemini 4 Hydrogen or Gemini 3.5 Flash-Lite. The API assistant defaults to `gemini-3.5-flash-lite` and uses the [verbatim system prompt](system_prompt.txt). Existing settings from the initial sample resolve to the new default.

![Assistant answering the YouTube question](docs/assistant-screenshot.png)
