"""Fetch the pinned OptiSigns Help Center articles and normalize them as Markdown."""

from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urlsplit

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


def fetch_article(article_id: int, session: requests.Session) -> Article:
    response = session.get(
        f"{BASE_URL}/api/v2/help_center/en-us/articles/{article_id}.json",
        timeout=(5, 30),
    )
    response.raise_for_status()
    source = response.json()["article"]
    title = source["title"]
    url = source["html_url"]
    body = html_to_markdown(source["body"])
    if source["id"] != article_id or not body or not url.startswith(f"{BASE_URL}/"):
        raise ValueError(f"Unexpected or empty article returned for {article_id}")
    markdown = f"Article URL: {url}\nBase URL: {BASE_URL}\n\n# {title}\n\n{body}\n"
    return Article(article_id, title, url, source["updated_at"],
                   article_slug(url, article_id), markdown)


def scrape_corpus() -> tuple[list[tuple[Article, Path]], int]:
    article_ids = json.loads(ARTICLE_IDS_FILE.read_text(encoding="utf-8"))
    if (len(article_ids) < 30 or len(article_ids) != len(set(article_ids))
            or YOUTUBE_ARTICLE_ID not in article_ids):
        raise ValueError("article_ids.json must contain at least 30 unique IDs, including YouTube.")

    articles = []
    failed = 0
    with make_session() as session:
        for index, article_id in enumerate(article_ids):
            if index:
                time.sleep(REQUEST_INTERVAL_SECONDS)
            try:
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
