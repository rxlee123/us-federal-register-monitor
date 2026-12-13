import asyncio
import re
from datetime import date, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

BASE = "https://www.federalregister.gov/api/v1/documents"
TYPES = ["RULE", "PRORULE", "NOTICE", "PRESDOCU"]
FIELDS = [
    "document_number",
    "title",
    "abstract",
    "type",
    "publication_date",
    "agencies",
    "html_url",
    "pdf_url",
    "significant",
    "comments_close_on",
]


def valid_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


def validate(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Expected an input object")
    options = dict(
        maxResults=25,
        includeFullDetails=True,
        commentOpenOnly=False,
        significantOnly=False,
        agencies=[],
        documentTypes=TYPES,
        query="",
    )
    options.update(raw)
    limit = options["maxResults"]
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("maxResults must be an integer from 1 to 500")
    for key in ("includeFullDetails", "commentOpenOnly", "significantOnly"):
        if type(options[key]) is not bool:
            raise ValueError(f"{key} must be boolean")
    if not isinstance(options["query"], str):
        raise ValueError("Expected text for query")
    options["query"] = options["query"].strip()
    agencies = options["agencies"]
    if not isinstance(agencies, list) or any(
        not isinstance(a, str) or not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", a)
        for a in agencies
    ):
        raise ValueError("Expected a list of agency slugs")
    types = options["documentTypes"]
    if not isinstance(types, list) or any(t not in TYPES for t in types):
        raise ValueError("Invalid documentTypes")
    for key in ("publishedAfter", "publishedBefore"):
        if key in options:
            valid_day(options[key])
    if options.get("publishedAfter", "") > options.get("publishedBefore", "9999-12-31"):
        raise ValueError("Publication dates are reversed")
    return options


def parameters(options, today):
    params = {
        "fields[]": FIELDS,
        "per_page": min(100, options["maxResults"]),
        "order": "newest",
    }
    for key, condition in [
        ("agencies", "[agencies][]"),
        ("documentTypes", "[type][]"),
        ("query", "[term]"),
        ("publishedAfter", "[publication_date][gte]"),
        ("publishedBefore", "[publication_date][lte]"),
    ]:
        if options.get(key):
            params["conditions" + condition] = options[key]
    if options["commentOpenOnly"]:
        params["conditions[comment_date][gte]"] = today
    if options["significantOnly"]:
        params["conditions[significant]"] = "1"
    return params


class SourceError(RuntimeError):
    pass


async def fetch(client, url, params=None):
    for attempt in range(4):
        delay = 2**attempt
        try:
            response = (
                await client.get(url, params=params)
                if params
                else await client.get(url)
            )
        except httpx.TransportError:
            if attempt == 3:
                raise SourceError("Federal Register connection failed") from None
        else:
            status = response.status_code
            if status == 200:
                try:
                    data = response.json()
                except ValueError:
                    raise SourceError(
                        "Federal Register returned invalid JSON"
                    ) from None
                if not isinstance(data, dict):
                    raise SourceError("Expected a Federal Register object")
                return data
            if attempt == 3 or (status != 429 and status < 500):
                raise SourceError(f"Federal Register HTTP {status}")
            retry = response.headers.get("retry-after", "")
            if retry.isdecimal():
                delay = max(delay, min(int(retry), 60))
        await asyncio.sleep(delay)


def normalize(doc, enriched):
    agencies = doc.get("agencies") or []
    if not isinstance(agencies, list) or any(not isinstance(a, dict) for a in agencies):
        raise SourceError("Invalid agencies")
    row = {
        "documentNumber": doc["document_number"],
        "title": doc["title"].strip(),
        "type": doc.get("type"),
        "abstract": doc.get("abstract"),
        "publishedOn": doc.get("publication_date"),
        "agencies": [
            a.get("name") or a.get("raw_name")
            for a in agencies
            if a.get("name") or a.get("raw_name")
        ],
        "htmlUrl": doc.get("html_url"),
        "pdfUrl": doc.get("pdf_url"),
        "significant": doc.get("significant"),
        "commentsCloseOn": doc.get("comments_close_on"),
        "commentUrl": doc.get("comment_url"),
        "effectiveOn": doc.get("effective_on"),
        "detailAvailable": enriched,
    }
    for key, field in [
        ("cfrReferences", "cfr_references"),
        ("docketIds", "docket_ids"),
        ("regulationIdNumbers", "regulation_id_numbers"),
    ]:
        values = doc.get(field) or []
        if not isinstance(values, list):
            raise SourceError(f"Invalid {field}")
        row[key] = values
    return row


async def collect(client, options, today):
    rows, seen, pages = [], set(), set()
    url, params = BASE + ".json", parameters(options, today)
    while url:
        if (
            not isinstance(url, str)
            or urlsplit(url)[:3]
            not in [
                ("https", "www.federalregister.gov", path)
                for path in ("/api/v1/documents", "/api/v1/documents.json")
            ]
            or url in pages
        ):
            raise SourceError("Unexpected or repeated pagination URL")
        pages.add(url)
        page = await fetch(client, url, params)
        params = None
        if not isinstance(page.get("results"), list):
            raise SourceError("Missing results array")
        for doc in page["results"]:
            number = doc.get("document_number") if isinstance(doc, dict) else None
            if (
                not isinstance(number, str)
                or not re.fullmatch("[A-Za-z0-9_-]+", number)
                or not isinstance(doc.get("title"), str)
                or not doc["title"].strip()
            ):
                raise SourceError("Invalid document identity")
            if number in seen:
                continue
            seen.add(number)
            if options["includeFullDetails"]:
                detail = await fetch(client, f"{BASE}/{number}.json")
                if (
                    detail.get("document_number") != number
                    or "cfr_references" not in detail
                ):
                    raise SourceError("Invalid document detail")
                doc = {**doc, **detail}
            if options["commentOpenOnly"] and (
                not doc.get("comments_close_on")
                or valid_day(doc["comments_close_on"]).isoformat() < today
            ):
                continue
            if options["significantOnly"] and doc.get("significant") is not True:
                continue
            rows.append(normalize(doc, options["includeFullDetails"]))
            if len(rows) >= options["maxResults"]:
                return rows
        url = page.get("next_page_url")
    return rows


async def search(raw):
    options = validate(raw)
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    async with httpx.AsyncClient(
        timeout=25,
        headers={
            "User-Agent": "FederalRegisterMonitor/1.0 (+https://github.com/rxlee123/us-federal-register-monitor)"
        },
    ) as client:
        return await collect(client, options, today)
