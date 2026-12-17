"""Upload Markdown through Gemini File Search and verify indexing."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from httpx2 import HTTPError
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scrape import ARTICLES_DIR, YOUTUBE_ARTICLE_ID, Article, article_slug

CHUNK_SIZE = 500
CHUNK_OVERLAP = 50
API_URL = "https://generativelanguage.googleapis.com/v1beta"
POLL_TIMEOUT = 180
GOOGLE_ERRORS = (errors.APIError, HTTPError, requests.RequestException, RuntimeError, ValueError)


class GeminiResourceError(RuntimeError):
    def __init__(self, code: int, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class UploadResult:
    document_name: str
    estimated_chunks: int


def estimate_chunks(markdown: str) -> int:
    """Estimate from whitespace-delimited words before API preprocessing."""
    words = len(markdown.split())
    if words == 0:
        return 0
    stride = CHUNK_SIZE - CHUNK_OVERLAP
    return 1 + (max(0, words - CHUNK_SIZE) + stride - 1) // stride


class FileSearchStore:
    def __init__(self, client: genai.Client, key: str, store_name: str):
        self.client = client
        self.name = store_name
        self.session = requests.Session()
        self.session.headers.update({"x-goog-api-key": key})
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=3, allowed_methods={"GET"}, status_forcelist={500, 502, 503, 504},
            backoff_factor=1,
        )))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.session.close()

    def list_documents(self):
        return self.client.file_search_stores.documents.list(parent=self.name)

    def delete_document(self, name: str) -> None:
        try:
            self.client.file_search_stores.documents.delete(name=name, config={"force": True})
        except errors.APIError as error:
            if error.code != 404:
                raise

    def get_resource(self, name: str) -> dict:
        response = self.session.get(f"{API_URL}/{name}", timeout=(5, 25), allow_redirects=False)
        if not response.ok:
            raise GeminiResourceError(response.status_code, f"HTTP {response.status_code}: {response.text}")
        return response.json()

    def wait_for_resource(self, name: str, status_field: str, pending_states: set) -> dict:
        deadline = time.monotonic() + POLL_TIMEOUT
        while time.monotonic() < deadline:
            resource = self.get_resource(name)
            if resource.get(status_field) not in pending_states:
                return resource
            time.sleep(2)
        raise GeminiResourceError(504, f"Timed out waiting for {name}")

    def wait_until_active(self, name: str) -> dict:
        document = self.wait_for_resource(
            name, "state", {"STATE_PENDING", "STATE_UNSPECIFIED", None}
        )
        if document.get("state") != "STATE_ACTIVE":
            raise RuntimeError(f"Document {name} state: {document.get('state')}")
        return document

    def upload(self, article: Article, path: Path) -> UploadResult:
        metadata = {
            "article_id": str(article.article_id),
            "slug": article.slug,
            "sha256": article.content_hash,
            "article_url": article.url,
        }
        display_name = f"{article.slug}--{article.content_hash[:20]}"
        operation = self.client.file_search_stores.upload_to_file_search_store(
            file_search_store_name=self.name,
            file=path,
            config={
                "mime_type": "text/markdown",
                "display_name": display_name,
                "custom_metadata": [
                    {"key": field, "string_value": value} for field, value in metadata.items()
                ],
                "chunking_config": {
                    "white_space_config": {
                        "max_tokens_per_chunk": CHUNK_SIZE,
                        "max_overlap_tokens": CHUNK_OVERLAP,
                    }
                },
            },
        )
        if not operation.name:
            raise RuntimeError("Gemini did not return an upload operation name.")
        upload = self.wait_for_resource(operation.name, "done", {False, None})
        if "error" in upload:
            error = upload["error"]
            raise GeminiResourceError(error.get("code", 0), json.dumps(error, ensure_ascii=False))
        document_name = upload.get("response", {}).get("documentName")
        if not document_name:
            raise RuntimeError("The completed upload did not return a document name.")
        document = self.wait_until_active(document_name)
        returned = {item["key"]: item.get("stringValue")
                    for item in document.get("customMetadata", [])}
        if returned != metadata or document.get("displayName") != display_name:
            raise RuntimeError(f"Gemini did not round-trip expected metadata for {document_name}.")
        return UploadResult(document_name, estimate_chunks(article.markdown))


def gemini_client(key: str) -> genai.Client:
    return genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=90000, retry_options=types.HttpRetryOptions(attempts=1)
    ))


def main() -> int:
    """Run the single-file smoke upload against an empty store."""
    load_dotenv()
    key = os.getenv("GEMINI_API_KEY") or os.getenv("API_KEY")
    if not key:
        print("Missing GEMINI_API_KEY. Set it locally in .env.", file=sys.stderr)
        return 2

    try:
        path = ARTICLES_DIR / "360051014713-how-to-use-youtube-with-optisigns.md"
        markdown = path.read_text(encoding="utf-8")
        url_line, _, _, title_line, *_ = markdown.splitlines()
        url = url_line.removeprefix("Article URL: ")
        slug = article_slug(url, YOUTUBE_ARTICLE_ID)
        if slug != path.stem:
            raise ValueError("The prepared YouTube Markdown has an unexpected article URL.")
        article = Article(YOUTUBE_ARTICLE_ID, title_line.removeprefix("# "), url, "", slug, markdown)
        with gemini_client(key) as client:
            store_name = os.getenv("FILE_SEARCH_STORE_NAME")
            if not store_name:
                store_name = client.file_search_stores.create(
                    config={"display_name": "kb-delta-sync"}
                ).name
            print(f"FILE_SEARCH_STORE_NAME={store_name}", flush=True)
            with FileSearchStore(client, key, store_name) as store:
                if next(iter(store.list_documents()), None) is not None:
                    raise ValueError("The single-file smoke test requires an empty store.")
                result = store.upload(article, path)
        print(f"document_name={result.document_name} state=STATE_ACTIVE uploaded=1")
        print(f"estimated_chunks={result.estimated_chunks} "
              f"method=whitespace_window chunk_size={CHUNK_SIZE} overlap={CHUNK_OVERLAP}")
    except GOOGLE_ERRORS + (OSError,) as error:
        print(str(error).replace(key, "[REDACTED]"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
