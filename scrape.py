"""Fetch pinned and recently updated OptiSigns Help Center articles and normalize them as Markdown."""

from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import markdownify
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://support.optisigns.com"
YOUTUBE_ARTICLE_ID = 360051014713
ROOT = Path(__file__).resolve().parent
ARTICLE_IDS_FILE = ROOT / "article_ids.json"
DATA_DIR = ROOT / "data"
ARTICLES_DIR = DATA_DIR / "articles"
MANIFEST_FILE = DATA_DIR / "manifest.json"
REQUEST_INTERVAL_SECONDS = 0.35
RECENT_ARTICLE_LIMIT = 60
ARTICLES_ENDPOINT = f"{BASE_URL}/api/v2/help_center/en-us/articles.json"


@dataclass(frozen=True)
class Article:
    article_id: int
    title: str
    url: str
    updated_at: str
    slug: str
    markdown: str

    @property
    def content_hash(self) -> str:
        return sha256(self.markdown.encode("utf-8")).hexdigest()

    def write(self) -> Path:
        target = ARTICLES_DIR / f"{self.slug}.md"
        write_text(target, self.markdown)
        return target


def write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(content.encode("utf-8"))
        except BaseException:
            temporary.close()
            temporary_path.unlink(missing_ok=True)
            raise
    try:
        temporary_path.replace(target)
    finally:
        temporary_path.unlink(missing_ok=True)


def article_slug(url: str, article_id: int) -> str:
    tail = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    tail = tail.removeprefix(f"{article_id}-")
    slug = re.sub(r"[^a-z0-9]+", "-", tail.lower()).strip("-")
    return f"{article_id}-{slug}" if slug and slug != str(article_id) else str(article_id)


def html_to_markdown(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select(
        "script, style, nav, footer, .related-articles, .article-relatives, "
        ".article-related, .advertisement"
    ):
        node.decompose()
    for image in soup.find_all("img"):
        if not image.get("src") and image.get("data-src"):
            image["src"] = image["data-src"]

    def code_language(element):
        code = element.find("code") or element
        return next(
            (value.removeprefix("language-") for value in code.get("class", [])
             if value.startswith("language-")),
            None,
        )

    return markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        code_language_callback=code_language,
    ).strip()


def make_session() -> requests.Session:
    retry = Retry(
        total=3,
        allowed_methods={"GET"},
        status_forcelist={429, 500, 502, 503, 504},
        backoff_factor=1,
    )
    session = requests.Session()
    session.headers.update({"Accept": "application/json"})
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def list_recent_articles(session: requests.Session) -> dict[int, dict]:
    params = {"per_page": 100, "sort_by": "updated_at", "sort_order": "desc"}
    url = ARTICLES_ENDPOINT
    seen_pages = set()
    articles = {}
    while url:
        if url in seen_pages:
            raise ValueError("Zendesk article pagination repeated a page URL.")
        seen_pages.add(url)
        response = session.get(url, params=params, timeout=(5, 30))
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, dict) or not isinstance(page.get("articles"), list):
            raise ValueError("Zendesk list response did not contain an articles array.")
        for source in page["articles"]:
            if not source.get("draft"):
                articles.setdefault(source["id"], source)
                if len(articles) == RECENT_ARTICLE_LIMIT:
                    return articles
        next_page = page.get("next_page")
        if not next_page:
            break
        url = urljoin(url, next_page)
        params = None
        time.sleep(REQUEST_INTERVAL_SECONDS)
    return articles


def article_from_payload(article_id: int, source: dict) -> Article:
    title = source["title"]
    url = source["html_url"]
    body = html_to_markdown(source["body"])
    if (source["id"] != article_id or source.get("draft") or not body
            or not url.startswith(f"{BASE_URL}/")):
        raise ValueError(f"Unexpected, draft or empty article returned for {article_id}")
    markdown = f"Article URL: {url}\nBase URL: {BASE_URL}\n\n# {title}\n\n{body}\n"
    return Article(article_id, title, url, source["updated_at"],
                   article_slug(url, article_id), markdown)


def fetch_article(article_id: int, session: requests.Session) -> Article:
    response = session.get(
        f"{BASE_URL}/api/v2/help_center/en-us/articles/{article_id}.json",
        timeout=(5, 30),
    )
    response.raise_for_status()
    return article_from_payload(article_id, response.json()["article"])


def scrape_corpus() -> tuple[list[tuple[Article, Path]], int]:
    pinned_ids = json.loads(ARTICLE_IDS_FILE.read_text(encoding="utf-8"))
    if not isinstance(pinned_ids, list) or any(type(article_id) is not int for article_id in pinned_ids):
        raise ValueError("article_ids.json must contain an array of integer article IDs.")

    articles = []
    failed = 0
    with make_session() as session:
        recent = list_recent_articles(session)
        # Preserve the authored pin order and make the remaining order independent of timestamps.
        article_ids = list(dict.fromkeys(pinned_ids + sorted(recent)))
        if len(article_ids) < 30 or YOUTUBE_ARTICLE_ID not in article_ids:
            raise ValueError("The combined article selection must have at least 30 unique IDs, including YouTube.")
        for article_id in article_ids:
            try:
                if article_id in recent:
                    article = article_from_payload(article_id, recent[article_id])
                else:
                    time.sleep(REQUEST_INTERVAL_SECONDS)
                    article = fetch_article(article_id, session)
                path = article.write()
                for old_file in ARTICLES_DIR.glob(f"{article_id}-*.md"):
                    if old_file != path:
                        old_file.unlink()
                articles.append((article, path))
            except (requests.RequestException, KeyError, TypeError, ValueError, OSError) as error:
                failed += 1
                logging.error("scrape failed article_id=%s error=%s", article_id, error)

    manifest = [
        {"article_id": a.article_id, "title": a.title, "url": a.url,
         "updated_at": a.updated_at, "sha256": a.content_hash, "file": f"articles/{path.name}"}
        for a, path in articles
    ]
    write_text(MANIFEST_FILE, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    logging.info("scrape selected=%d scraped=%d failed=%d", len(article_ids), len(articles), failed)
    return articles, failed


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    _, failures = scrape_corpus()
    raise SystemExit(int(failures > 0))
