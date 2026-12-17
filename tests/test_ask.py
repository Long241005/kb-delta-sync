from google.genai import types

from ask import DEFAULT_MODEL, add_article_citations, grounded_article_urls, resolve_model

STORE = "fileSearchStores/test"
BASE = "https://support.optisigns.com/hc/en-us/articles"


def document(identifier, title, url):
    return types.Document(
        name=f"{STORE}/documents/{identifier}",
        display_name=title,
        custom_metadata=[types.CustomMetadata(key="article_url", string_value=url)],
    )


def test_resolves_urls_from_stored_metadata_by_name_or_unique_title():
    youtube = document("youtube", "YouTube guide", f"{BASE}/123-youtube")
    screens = document("screens", "Screens guide", f"{BASE}/456-screens")
    contexts = [
        types.GroundingChunkRetrievedContext(document_name=youtube.name, title="Wrong title"),
        types.GroundingChunkRetrievedContext(title=screens.display_name, uri="https://example.org"),
        types.GroundingChunkRetrievedContext(title=youtube.display_name),
    ]
    assert grounded_article_urls(contexts, [youtube, screens], STORE) == [
        f"{BASE}/123-youtube", f"{BASE}/456-screens"
    ]


def test_skips_unmatched_sources_ambiguous_titles_and_other_stores():
    first = document("first", "Same title", f"{BASE}/123")
    second = document("second", "Same title", f"{BASE}/456")
    contexts = [
        types.GroundingChunkRetrievedContext(title="Same title"),
        types.GroundingChunkRetrievedContext(uri=f"{BASE}/123"),
        types.GroundingChunkRetrievedContext(document_name=first.name, file_search_store="other"),
    ]
    assert grounded_article_urls(contexts, [first, second], STORE) == []


def test_appends_up_to_three_verified_article_url_lines():
    urls = [f"{BASE}/{index}" for index in range(1, 5)]
    assert add_article_citations("Answer.", urls) == (
        f"Answer.\n\nArticle URL: {urls[0]}\nArticle URL: {urls[1]}\nArticle URL: {urls[2]}"
    )


def test_keeps_existing_verified_citation_once_and_drops_unverified_line():
    first, second = f"{BASE}/123", f"{BASE}/456"
    answer = (
        f"Answer.\n\nArticle URL: {first}\nArticle URL: {first}\n"
        "Article URL: https://example.org/wrong"
    )
    assert add_article_citations(answer, [first, second]) == (
        f"Answer.\n\nArticle URL: {first}\n\nArticle URL: {second}"
    )


def test_model_resolution_upgrades_only_the_legacy_default():
    assert DEFAULT_MODEL == "gemini-3.5-flash-lite"
    assert resolve_model(None) == DEFAULT_MODEL
    assert resolve_model("") == DEFAULT_MODEL
    assert resolve_model("gemini-3.8-flash") == DEFAULT_MODEL
    assert resolve_model("gemini-4-hydrogen") == "gemini-4-hydrogen"
