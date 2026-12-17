from contextlib import nullcontext
import json
from unittest.mock import Mock

from google.genai import types

import scrape
from main import SyncCounts, sync_article
from scrape import ARTICLES_ENDPOINT, BASE_URL, YOUTUBE_ARTICLE_ID, Article, article_slug, html_to_markdown
from upload import UploadResult, estimate_chunks


def test_converts_article_and_preserves_original_link_targets():
    html = """
        <nav>Navigation</nav><div class="related-articles">Related</div>
        <script>noise()</script><h2>Setup</h2>
        <ul><li><a href="/hc/example">Guide</a></li></ul>
        <p><a href="https://example.com/video">Video</a></p>
        <img src="../image.png" alt="Screen settings">
        <pre><code class="language-python">print(1)</code></pre>
        <table><tr><th>Option</th></tr><tr><td>On</td></tr></table>
    """
    markdown = html_to_markdown(html)
    assert "## Setup" in markdown
    assert "- [Guide](/hc/example)" in markdown
    assert "[Video](https://example.com/video)" in markdown
    assert "![Screen settings](../image.png)" in markdown
    assert "```python\nprint(1)\n```" in markdown
    assert "| Option |" in markdown
    assert "Navigation" not in markdown
    assert "Related" not in markdown
    assert "noise()" not in markdown


def test_slug_keeps_id_and_normalizes_title():
    assert article_slug("https://example.com/123-A_Sample-Article?from=list", 123) == (
        "123-a-sample-article"
    )


def test_hash_uses_markdown_and_ignores_update_time():
    first = Article(1, "Title", "https://example.com", "2026-01-01", "1-title", "abc")
    same = Article(1, "Title", "https://example.com", "2026-01-02", "1-title", "abc")
    assert first.content_hash == same.content_hash
    assert first.content_hash == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_chunk_estimate_accounts_for_overlap():
    assert estimate_chunks("") == 0
    assert estimate_chunks("word " * 500) == 1
    assert estimate_chunks("word " * 501) == 2
    assert estimate_chunks("word " * 950) == 2
    assert estimate_chunks("word " * 951) == 3


def article_payload(article_id, *, draft=False):
    return {
        "id": article_id,
        "title": f"Article {article_id}",
        "body": f"<p>Body for {article_id}</p>",
        "html_url": f"{BASE_URL}/hc/en-us/articles/{article_id}-Example",
        "updated_at": "2026-12-17T02:00:00Z",
        "draft": draft,
    }


def mock_zendesk(monkeypatch, tmp_path, pinned_ids, pages):
    config = tmp_path / "article_ids.json"
    manifest = tmp_path / "manifest.json"
    config.write_text(json.dumps(pinned_ids), encoding="utf-8")
    monkeypatch.setattr(scrape, "ARTICLE_IDS_FILE", config)
    monkeypatch.setattr(scrape, "ARTICLES_DIR", tmp_path / "articles")
    monkeypatch.setattr(scrape, "MANIFEST_FILE", manifest)
    monkeypatch.setattr(scrape, "REQUEST_INTERVAL_SECONDS", 0)
    session = Mock()
    session.get.side_effect = [Mock(**{"json.return_value": page}) for page in pages]
    monkeypatch.setattr(scrape, "make_session", lambda: nullcontext(session))
    return session, manifest


def test_listed_31st_article_is_added_without_detail_requests(monkeypatch, tmp_path):
    pinned_ids = [YOUTUBE_ARTICLE_ID, *range(1, 30)]
    listed_ids = [31, *reversed(pinned_ids)]
    session, manifest = mock_zendesk(monkeypatch, tmp_path, pinned_ids, [
        {"articles": [article_payload(article_id) for article_id in listed_ids], "next_page": None},
    ])

    articles, failed = scrape.scrape_corpus()
    assert failed == 0
    assert [a.article_id for a, _ in articles] == [*pinned_ids, 31]
    session.get.assert_called_once_with(
        ARTICLES_ENDPOINT,
        params={"per_page": 100, "sort_by": "updated_at", "sort_order": "desc"},
        timeout=(5, 30),
    )
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert [row["article_id"] for row in data] == [*pinned_ids, 31]
    assert "Body for 31" in articles[-1][1].read_text(encoding="utf-8")

    store = Mock()
    store.upload.return_value = UploadResult("new-document", 1)
    counts = SyncCounts()
    for article, path in articles:
        previous = []
        if article.article_id in pinned_ids:
            previous = [(
                types.Document(name=f"doc-{article.article_id}", state="STATE_ACTIVE"),
                article.content_hash,
            )]
        sync_article(store, article, path, previous, counts)
    assert counts == SyncCounts(added=1, skipped=30, uploaded=1, estimated_chunks=1)
    store.upload.assert_called_once_with(*articles[-1])
    store.delete_document.assert_not_called()


def test_follows_next_page_caps_published_articles_and_fetches_only_missing_pins(
    monkeypatch, tmp_path
):
    next_page = f"{ARTICLES_ENDPOINT}?page=2&per_page=100&sort_by=updated_at&sort_order=desc"
    pinned_ids = [91, 1, 91]
    first_ids = [YOUTUBE_ARTICLE_ID, *range(1, 58)]
    session, _ = mock_zendesk(monkeypatch, tmp_path, pinned_ids, [
        {"articles": [article_payload(i) for i in first_ids] + [article_payload(99, draft=True)],
         "next_page": next_page},
        {"articles": [article_payload(i) for i in [1, 58, 59, 60]], "next_page": "unused"},
        {"article": article_payload(91)},
    ])

    articles, failed = scrape.scrape_corpus()

    assert failed == 0
    assert [a.article_id for a, _ in articles] == [91, *range(1, 60), YOUTUBE_ARTICLE_ID]
    assert [request.args[0] for request in session.get.call_args_list] == [
        ARTICLES_ENDPOINT,
        next_page,
        f"{BASE_URL}/api/v2/help_center/en-us/articles/91.json",
    ]
