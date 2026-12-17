"""Scrape and synchronize the pinned Help Center corpus once."""

from collections import defaultdict
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re

from dotenv import load_dotenv
from google.genai import types

from scrape import Article, scrape_corpus
from upload import CHUNK_OVERLAP, CHUNK_SIZE, GOOGLE_ERRORS, FileSearchStore, gemini_client

DISPLAY_VERSION = re.compile(r"(?P<id>[0-9]+)(?:-[a-z0-9-]+)?--(?P<hash>[0-9a-f]{20})")


@dataclass
class SyncCounts:
    added: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    uploaded: int = 0
    estimated_chunks: int = 0


def index_documents(documents) -> dict[int, list[tuple[types.Document, str]]]:
    by_article = defaultdict(list)
    for document in documents:
        if not document.name:
            continue
        metadata = {item.key: item.string_value for item in document.custom_metadata or []}
        article_id = metadata.get("article_id")
        content_hash = metadata.get("sha256")
        if article_id and content_hash and article_id.isdecimal():
            by_article[int(article_id)].append((document, content_hash))
        elif match := DISPLAY_VERSION.fullmatch(document.display_name or ""):
            by_article[int(match["id"])].append((document, match["hash"]))
    return by_article


def sync_article(store: FileSearchStore, article: Article, path: Path,
                 previous: list[tuple[types.Document, str]], counts: SyncCounts) -> None:
    matching = [doc for doc, digest in previous if digest in {article.content_hash, article.content_hash[:20]}]
    active = next((doc for doc in matching if doc.state == types.DocumentState.STATE_ACTIVE), None)
    if active and len(previous) == 1:
        counts.skipped += 1
        return

    if active:
        keep = active.name
    else:
        pending = next((doc for doc in matching if doc.state == types.DocumentState.STATE_PENDING), None)
        if pending:
            store.wait_until_active(pending.name)
            keep = pending.name
        else:
            upload = store.upload(article, path)
            keep = upload.document_name
            counts.uploaded += 1
            counts.estimated_chunks += upload.estimated_chunks

    # Retire older versions only after a replacement is active and queryable.
    for document, _ in previous:
        if document.name != keep:
            store.delete_document(document.name)

    if previous:
        counts.updated += 1
    else:
        counts.added += 1


def log_summary(counts: SyncCounts) -> None:
    logging.info(
        "sync added=%d updated=%d skipped=%d failed=%d uploaded=%d estimated_chunks=%d "
        "estimate_method=whitespace_window chunk_size=%d overlap=%d",
        counts.added, counts.updated, counts.skipped, counts.failed, counts.uploaded,
        counts.estimated_chunks, CHUNK_SIZE, CHUNK_OVERLAP,
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # The SDK transport's request logger can include API request details.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("google_genai").setLevel(logging.WARNING)
    load_dotenv()
    key = os.getenv("GEMINI_API_KEY") or os.getenv("API_KEY")
    store_name = os.getenv("FILE_SEARCH_STORE_NAME")
    if not key or not store_name:
        logging.error("Set GEMINI_API_KEY (or API_KEY) and FILE_SEARCH_STORE_NAME.")
        return 2

    counts = SyncCounts()
    try:
        articles, counts.failed = scrape_corpus()
    except (OSError, ValueError, TypeError) as error:
        logging.error("scrape setup failed error=%s", error)
        counts.failed = 1
        log_summary(counts)
        return 1

    try:
        with gemini_client(key) as client, FileSearchStore(client, key, store_name) as store:
            index = index_documents(store.list_documents())
            for position, (article, path) in enumerate(articles):
                try:
                    sync_article(store, article, path, index.get(article.article_id, []), counts)
                except GOOGLE_ERRORS as error:
                    counts.failed += 1
                    logging.error("sync failed article_id=%s error=%s",
                                  article.article_id, str(error).replace(key, "[REDACTED]"))
                    if getattr(error, "code", None) in {401, 403, 429}:
                        remaining = len(articles) - position - 1
                        counts.failed += remaining
                        logging.error("sync halted after API access error unattempted=%d", remaining)
                        break
    except GOOGLE_ERRORS as error:
        counts.failed += len(articles)
        logging.error("store setup failed error=%s", str(error).replace(key, "[REDACTED]"))

    log_summary(counts)
    return int(counts.failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
