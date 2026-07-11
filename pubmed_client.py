import json
import math
import os
import random
import time
import requests
import re
from pathlib import Path
from typing import Any, Callable
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from lxml import etree

PUBMED_ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
BATCH_SIZE = 500
EFETCH_BATCH_SIZE = 50
CONFIG_PATH = Path(__file__).parent / "config.json"
REQUEST_TIMEOUT = 30
MAX_RETRIES = 5


def _load_config_api_key() -> str:
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                config = json.load(f)
                return str(config.get("ncbi_api_key", "")).strip()
    except Exception:
        pass
    return ""


# API key priority: NCBI_API_KEY environment variable, then config.json file.
NCBI_API_KEY = os.environ.get("NCBI_API_KEY", "").strip() or _load_config_api_key()
NCBI_EMAIL = os.environ.get("NCBI_EMAIL", "").strip()
REQUEST_DELAY = 0.15 if NCBI_API_KEY else 0.36


# Share a single session across all PubMed calls for connection reuse.
_retry_strategy = Retry(
    total=MAX_RETRIES,
    backoff_factor=2,
    status_forcelist=[502, 503, 504],
    allowed_methods=["GET", "POST"],
    raise_on_status=False,
)
_session = requests.Session()
_session.mount("https://", HTTPAdapter(max_retries=_retry_strategy))
_session.mount("http://", HTTPAdapter(max_retries=_retry_strategy))


def _with_api_key(params: dict[str, Any]) -> dict[str, Any]:
    if NCBI_API_KEY:
        params = params.copy()
        params["api_key"] = NCBI_API_KEY
    if NCBI_EMAIL:
        params = params.copy()
        params["email"] = NCBI_EMAIL
    return params


def _sleep_with_jitter() -> None:
    """Sleep the base rate-limit delay plus a small random jitter."""
    time.sleep(REQUEST_DELAY + random.uniform(0.1, 0.3))


def _request_with_retry(method: str, url: str, **kwargs: Any) -> requests.Response:
    """Make a request using the shared session, with manual retries for SSL/connection errors."""
    last_exception: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            response = _session.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError) as e:
            last_exception = e
            if attempt == MAX_RETRIES - 1:
                raise
            sleep_seconds = (2 ** attempt) + random.uniform(0.1, 0.3)
            print(f"PubMed connection/SSL error (attempt {attempt + 1}/{MAX_RETRIES}): {e}. Retrying in {sleep_seconds:.1f}s...")
            time.sleep(sleep_seconds)
        except requests.HTTPError as e:
            # The HTTPAdapter retry strategy should already handle 502/503/504,
            # but retry any remaining 5xx manually just in case.
            last_exception = e
            if e.response is None or e.response.status_code < 500 or attempt == MAX_RETRIES - 1:
                raise
            sleep_seconds = (2 ** attempt) + random.uniform(0.1, 0.3)
            print(f"PubMed HTTP error {e.response.status_code} (attempt {attempt + 1}/{MAX_RETRIES}). Retrying in {sleep_seconds:.1f}s...")
            time.sleep(sleep_seconds)

    raise last_exception if last_exception else RuntimeError("Unexpected retry failure")


def _has_boolean_syntax(query: str) -> bool:
    return bool(re.search(r"\b(AND|OR|NOT)\b", query, re.IGNORECASE))


def _build_query(disease_query: str) -> str:
    if _has_boolean_syntax(disease_query):
        return disease_query
    return f"({disease_query}[MeSH Terms] OR {disease_query}[Title/Abstract])"


def _add_year_filters(base_query: str, year_from: int | None, year_to: int | None) -> str:
    parts = [base_query]
    if year_from is not None:
        parts.append(f"{year_from}[PDAT] : 3000[PDAT]")
    if year_to is not None:
        parts.append(f"1[PDAT] : {year_to}[PDAT]")
    return " AND ".join(parts)


def search_pubmed(disease_query: str, year_from: int | None = None, year_to: int | None = None) -> list[str]:
    base_query = _build_query(disease_query)
    query = _add_year_filters(base_query, year_from, year_to)

    params = _with_api_key({
        "db": "pubmed",
        "term": query,
        "retmax": 9999,
        "retmode": "xml",
        "sort": "Date",
    })
    response = _request_with_retry("GET", PUBMED_ESEARCH, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    root = etree.fromstring(response.content)
    id_nodes = root.xpath("//IdList/Id")
    ids = [node.text for node in id_nodes if node.text]
    return ids


def fetch_papers(
    pmids: list[str],
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    all_papers: list[dict[str, Any]] = []
    total = len(pmids)
    total_batches = math.ceil(total / EFETCH_BATCH_SIZE) if total else 0

    for i in range(0, total, EFETCH_BATCH_SIZE):
        batch = pmids[i:i + EFETCH_BATCH_SIZE]
        current_batch = (i // EFETCH_BATCH_SIZE) + 1

        if progress_callback:
            progress_callback({
                "status": "searching",
                "stage": "fetching_papers",
                "total_found": total,
                "fetched_count": len(all_papers),
                "batch": current_batch,
                "total_batches": total_batches,
            })

        batch_papers = _fetch_batch(batch)
        all_papers.extend(batch_papers)
        if i + EFETCH_BATCH_SIZE < total:
            _sleep_with_jitter()

    if progress_callback:
        progress_callback({
            "status": "searching",
            "stage": "fetching_papers",
            "total_found": total,
            "fetched_count": len(all_papers),
            "batch": total_batches,
            "total_batches": total_batches,
        })

    return all_papers


def _fetch_batch(pmids: list[str]) -> list[dict[str, Any]]:
    data = _with_api_key({
        "db": "pubmed",
        "id": ",".join(pmids),
        "retmode": "xml",
    })
    response = _request_with_retry("POST", PUBMED_EFETCH, data=data, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    root = etree.fromstring(response.content)
    articles = root.xpath("//PubmedArticle")
    papers = []
    for article in articles:
        paper = _parse_article(article)
        if paper and paper.get("abstract"):
            papers.append(paper)
    return papers


def _parse_article(article: etree._Element) -> dict[str, Any] | None:
    pmid_node = article.xpath(".//PMID")
    pmid = pmid_node[0].text if pmid_node else None
    if not pmid:
        return None

    title_node = article.xpath(".//ArticleTitle")
    title = _extract_text(title_node[0]) if title_node else ""

    abstract_nodes = article.xpath(".//Abstract/AbstractText")
    abstract_parts = []
    for node in abstract_nodes:
        label = node.get("Label")
        text = _extract_text(node)
        if label:
            abstract_parts.append(f"{label}: {text}")
        else:
            abstract_parts.append(text)
    abstract = " ".join(abstract_parts).strip()

    year_node = article.xpath(".//PubDate/Year")
    if not year_node:
        medline_date = article.xpath(".//PubDate/MedlineDate")
        if medline_date:
            year_text = _extract_text(medline_date[0])
            match = re.search(r"(\d{4})", year_text)
            year = int(match.group(1)) if match else None
        else:
            year = None
    else:
        try:
            year = int(year_node[0].text)
        except (TypeError, ValueError):
            year = None

    journal_node = article.xpath(".//Journal/Title")
    journal = _extract_text(journal_node[0]) if journal_node else ""

    pub_types = article.xpath(".//PublicationType")
    pub_type_list = [_extract_text(node) for node in pub_types]
    publication_type = "; ".join(pub_type_list)

    study_type = _classify_study_type(title, abstract, pub_type_list)

    return {
        "pmid": pmid,
        "title": title,
        "abstract": abstract,
        "year": year,
        "journal": journal,
        "publication_type": publication_type,
        "study_type": study_type,
    }


def _extract_text(node: etree._Element) -> str:
    return "".join(node.itertext()).strip()


def _classify_study_type(title: str, abstract: str, pub_types: list[str]) -> str:
    text = f"{title} {abstract}".lower()
    pub_type_lower = " ".join(pub_types).lower()

    if "meta-analysis" in pub_type_lower or "systematic review" in pub_type_lower:
        return "Meta-Analysis"
    if "meta-analysis" in text or "systematic review" in text:
        return "Meta-Analysis"

    if "randomized controlled trial" in pub_type_lower:
        return "RCT"
    if any(k in text for k in ("randomized", "double-blind", "placebo-controlled", "rct")):
        return "RCT"

    if "cohort studies" in pub_type_lower:
        return "Cohort"
    if any(k in text for k in ("cohort", "prospective", "retrospective", "observational")):
        return "Cohort"

    return "Other"


def search_and_fetch(
    disease_query: str,
    year_from: int | None = None,
    year_to: int | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    if progress_callback:
        progress_callback({
            "status": "searching",
            "stage": "searching_pubmed",
            "total_found": 0,
            "fetched_count": 0,
            "stored_count": 0,
        })

    ids = search_pubmed(disease_query, year_from, year_to)
    if not ids:
        return {"ids": [], "papers": [], "total_found": 0}

    papers = fetch_papers(ids, progress_callback=progress_callback)
    return {"ids": ids, "papers": papers, "total_found": len(ids)}
