from dataclasses import replace
from pathlib import Path

from google.genai import types
import pytest

from main import SyncCounts, index_documents, sync_article
from scrape import Article
from upload import UploadResult

ARTICLE = Article(123, "Example", "https://support.optisigns.com/hc/example",
                  "2026-01-01", "123-example", "New content")
FILE = Path("123-example.md")


class Store:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def upload(self, article, path):
        self.calls.append(("upload", article.article_id, path))
        if self.fail:
            raise RuntimeError("Indexing failed")
        self.calls.append(("active", "new"))
        return UploadResult("new", 1)

    def wait_until_active(self, document):
        self.calls.append(("active", document))

    def delete_document(self, document):
        self.calls.append(("delete", document))


def remote(name, state="STATE_ACTIVE"):
    return types.Document(name=name, state=state)


def test_new_article_uploads_once():
    store = Store()
    counts = SyncCounts()
    sync_article(store, ARTICLE, FILE, [], counts)
    assert counts == SyncCounts(added=1, uploaded=1, estimated_chunks=1)
    assert store.calls == [("upload", ARTICLE.article_id, FILE), ("active", "new")]


def test_same_hash_skips_active_document():
    store = Store()
    counts = SyncCounts()
    sync_article(store, ARTICLE, FILE, [(remote("current"), ARTICLE.content_hash)], counts)
    assert counts == SyncCounts(skipped=1)
    assert store.calls == []


def test_changed_article_replaces_old_version_after_upload_is_active():
    store = Store()
    counts = SyncCounts()
    sync_article(store, ARTICLE, FILE, [(remote("old"), "old-hash")], counts)
    assert counts == SyncCounts(updated=1, uploaded=1, estimated_chunks=1)
    assert store.calls == [("upload", ARTICLE.article_id, FILE), ("active", "new"), ("delete", "old")]


def test_failed_upload_preserves_old_version():
    store = Store(fail=True)
    counts = SyncCounts()
    with pytest.raises(RuntimeError, match="Indexing failed"):
        sync_article(store, ARTICLE, FILE, [(remote("old"), "old-hash")], counts)
    assert counts == SyncCounts()
    assert store.calls == [("upload", ARTICLE.article_id, FILE)]


def test_recovers_pending_upload_without_uploading_again():
    store = Store()
    counts = SyncCounts()
    sync_article(store, ARTICLE, FILE, [
        (remote("old"), "old-hash"),
        (remote("in-progress", "STATE_PENDING"), ARTICLE.content_hash),
    ], counts)
    assert counts == SyncCounts(updated=1)
    assert store.calls == [("active", "in-progress"), ("delete", "old")]


def test_index_uses_metadata_or_recovers_id_and_hash_from_display_name():
    by_metadata = types.Document(
        name="full", custom_metadata=[
            types.CustomMetadata(key="article_id", string_value="123"),
            types.CustomMetadata(key="sha256", string_value=ARTICLE.content_hash),
        ]
    )
    by_display = types.Document(
        name="compact", display_name=f"{ARTICLE.slug}--{ARTICLE.content_hash[:20]}"
    )
    unrelated = types.Document(name="unrelated", display_name="An unmanaged document")
    assert index_documents([by_metadata, by_display, unrelated]) == {
        123: [(by_metadata, ARTICLE.content_hash), (by_display, ARTICLE.content_hash[:20])]
    }


def test_changed_hash_from_store_metadata_is_updated():
    old_hash = replace(ARTICLE, markdown="Original content").content_hash
    current = types.Document(
        name="old", state="STATE_ACTIVE", custom_metadata=[
            types.CustomMetadata(key="article_id", string_value=str(ARTICLE.article_id)),
            types.CustomMetadata(key="sha256", string_value=old_hash),
        ]
    )
    store = Store()
    counts = SyncCounts()

    sync_article(store, ARTICLE, FILE, index_documents([current])[ARTICLE.article_id], counts)

    assert counts == SyncCounts(updated=1, uploaded=1, estimated_chunks=1)
    assert store.calls == [("upload", ARTICLE.article_id, FILE), ("active", "new"), ("delete", "old")]
