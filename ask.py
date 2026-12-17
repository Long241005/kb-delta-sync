"""Query the API-backed File Search store with the assignment prompt."""

import argparse
from collections import defaultdict
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from httpx2 import HTTPError

SYSTEM_PROMPT = Path(__file__).with_name("system_prompt.txt")
DEFAULT_QUESTION = "How do I add a YouTube video?"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
CITATION_PREFIX = "Article URL:"
MAX_CITATIONS = 3
MAX_ATTEMPTS = 3


def resolve_model(configured_model: str | None) -> str:
    """Migrate the legacy default from existing local configuration."""
    if not configured_model or configured_model == "gemini-3.8-flash":
        return DEFAULT_MODEL
    return configured_model


def grounded_article_urls(contexts, documents, store: str) -> list[str]:
    """Resolve grounded document names or unique display names to stored URLs."""
    by_name = {}
    by_title = defaultdict(list)
    for document in documents:
        if document.name:
            by_name[document.name] = document
        if document.display_name:
            by_title[document.display_name].append(document)

    urls = {}
    for context in contexts:
        if context.file_search_store and context.file_search_store != store:
            continue
        document = by_name.get(context.document_name or context.uri)
        if document is None and not context.document_name:
            title_matches = by_title.get(context.title, [])
            if len(title_matches) == 1:
                document = title_matches[0]
        if document is None:
            continue
        for field in document.custom_metadata or []:
            if field.key == "article_url" and field.string_value:
                url = field.string_value
                parsed = urlsplit(url)
                if parsed.scheme in {"https", "http"} and parsed.netloc and not any(
                    character.isspace() for character in url
                ):
                    urls[url] = None
                break
    return list(urls)


def add_article_citations(answer: str, urls: list[str]) -> str:
    """Keep verified citations already in the answer and append missing ones."""
    lines = []
    cited = set()
    allowed = set(urls)
    for line in answer.strip().splitlines():
        if not line.strip().startswith(CITATION_PREFIX):
            lines.append(line)
            continue
        url = line.strip().removeprefix(CITATION_PREFIX).strip()
        if url in allowed and url not in cited and len(cited) < MAX_CITATIONS:
            lines.append(f"{CITATION_PREFIX} {url}")
            cited.add(url)

    pending = [url for url in dict.fromkeys(urls) if url not in cited]
    new_lines = [f"{CITATION_PREFIX} {url}" for url in pending[: MAX_CITATIONS - len(cited)]]
    return "\n\n".join(part for part in ("\n".join(lines).rstrip(), "\n".join(new_lines)) if part)


def ask_once(client: genai.Client, store: str, model: str, question: str) -> str:
    result = client.models.generate_content(
        model=model,
        contents=question,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT.read_text(encoding="utf-8").rstrip("\n"),
            tools=[types.Tool(file_search=types.FileSearch(file_search_store_names=[store]))],
        ),
    )
    answer = result.text
    if not answer:
        raise ValueError("Gemini returned no answer.")

    candidate = next(iter(result.candidates or []), None)
    grounding = candidate.grounding_metadata if candidate else None
    contexts = [
        chunk.retrieved_context
        for chunk in (grounding.grounding_chunks or [] if grounding else [])
        if chunk.retrieved_context is not None
    ]
    if not contexts:
        raise ValueError("Gemini returned no File Search document references.")
    urls = grounded_article_urls(
        contexts, client.file_search_stores.documents.list(parent=store), store
    )
    if not urls:
        raise ValueError("Grounded documents did not resolve to any article_url metadata.")
    return add_article_citations(answer, urls)


def describe_error(error: Exception, key: str) -> str:
    return f"{type(error).__name__}: {str(error).replace(key, '[REDACTED]')}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION)
    args = parser.parse_args()
    load_dotenv()
    key = os.getenv("GEMINI_API_KEY") or os.getenv("API_KEY")
    store = os.getenv("FILE_SEARCH_STORE_NAME")
    if not key or not store:
        parser.error("Set GEMINI_API_KEY and FILE_SEARCH_STORE_NAME locally in .env.")

    model = resolve_model(os.getenv("GEMINI_MODEL"))
    with genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=90000, retry_options=types.HttpRetryOptions(attempts=1)
    )) as client:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                print(ask_once(client, store, model, args.question))
                return 0
            except errors.APIError as error:
                print(describe_error(error, key), file=sys.stderr)
                if error.code not in {503, 504} or attempt == MAX_ATTEMPTS:
                    return 1
                delay = 5 * 2 ** (attempt - 1)
                print(f"Retrying {model} in {delay}s ({attempt + 1}/{MAX_ATTEMPTS}).",
                      file=sys.stderr)
                time.sleep(delay)
            except (HTTPError, ValueError) as error:
                print(describe_error(error, key), file=sys.stderr)
                return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
