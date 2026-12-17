from scrape import Article, article_slug, html_to_markdown
from upload import estimate_chunks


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
