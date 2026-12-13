import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.register import BASE, SourceError, collect, parameters, validate
from src.main import publish

TODAY = "2026-01-01"


def run(coro):
    return asyncio.run(coro)


def document(number="2026-00001", **kwargs):
    return dict(
        document_number=number,
        title="Federal rule",
        type="Rule",
        publication_date=TODAY,
        agencies=[{"name": "Test Agency"}],
        **kwargs,
    )


def test_defaults():
    options = validate(None)
    assert options["maxResults"] == 25
    assert options["includeFullDetails"] is True
    assert options["documentTypes"] == ["RULE", "PRORULE", "NOTICE", "PRESDOCU"]


@pytest.mark.parametrize("raw", [[], "text", 1, False])
def test_invalid_input(raw):
    with pytest.raises(ValueError):
        validate(raw)


@pytest.mark.parametrize("limit", [0, 501, -1, 1.5, True, "10", None])
def test_invalid_limit(limit):
    with pytest.raises(ValueError):
        validate({"maxResults": limit})


@pytest.mark.parametrize("limit", [1, 25, 500])
def test_valid_limit(limit):
    assert validate({"maxResults": limit})["maxResults"] == limit


@pytest.mark.parametrize(
    "key", ["includeFullDetails", "commentOpenOnly", "significantOnly"]
)
def test_invalid_boolean(key):
    with pytest.raises(ValueError):
        validate({key: "true"})


@pytest.mark.parametrize(
    "raw",
    [
        {"agencies": "epa"},
        {"agencies": [1]},
        {"agencies": ["Bad Name"]},
        {"documentTypes": "RULE"},
        {"documentTypes": ["BOGUS"]},
        {"query": False},
        {"publishedAfter": "2026-1-01"},
        {"publishedBefore": "2026-02-30"},
        {"publishedAfter": None},
        {"publishedAfter": "2026-02-01", "publishedBefore": "2026-01-01"},
    ],
)
def test_invalid_options(raw):
    with pytest.raises(ValueError):
        validate(raw)


def test_parameters():
    p = parameters(
        validate(
            {
                "query": " climate ",
                "agencies": ["environmental-protection-agency"],
                "documentTypes": ["RULE"],
                "publishedAfter": TODAY,
                "publishedBefore": "2026-02-01",
                "commentOpenOnly": True,
                "significantOnly": True,
                "maxResults": 500,
            }
        ),
        TODAY,
    )
    assert p["conditions[term]"] == "climate"
    assert p["conditions[agencies][]"] == ["environmental-protection-agency"]
    assert p["conditions[type][]"] == ["RULE"]
    assert p["conditions[publication_date][gte]"] == TODAY
    assert p["conditions[publication_date][lte]"] == "2026-02-01"
    assert p["conditions[comment_date][gte]"] == TODAY
    assert p["conditions[significant]"] == "1"
    assert p["per_page"] == 100


async def query(handler, **options):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await collect(
            client, validate({"includeFullDetails": False, **options}), TODAY
        )


def test_pagination_dedupe_and_limit():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "results": [document()],
                    "next_page_url": BASE + "?page=2&cursor=abc",
                },
            )
        assert request.url.params["cursor"] == "abc"
        assert "fields[]" not in request.url.params
        return httpx.Response(
            200,
            json={
                "results": [document(), document("2026-00002"), document("2026-00003")]
            },
        )

    rows = run(query(handler, maxResults=2))
    assert [r["documentNumber"] for r in rows] == ["2026-00001", "2026-00002"]
    assert len(calls) == 2
    assert rows[0]["detailAvailable"] is False


def test_detail_enrichment():
    def handler(req):
        if req.url.path.endswith("/2026-00001.json"):
            return httpx.Response(
                200,
                json=document(
                    cfr_references=[{"title": 40, "part": 52}],
                    docket_ids=["EPA-1"],
                    regulation_id_numbers=["1000-AA00"],
                    comment_url="https://regulations.gov/comment",
                    effective_on="2026-03-01",
                    comments_close_on="2026-02-01",
                ),
            )
        return httpx.Response(200, json={"results": [document()]})

    row = run(query(handler, includeFullDetails=True))[0]
    assert row["detailAvailable"] is True
    assert row["docketIds"] == ["EPA-1"]
    assert row["regulationIdNumbers"] == ["1000-AA00"]
    assert row["cfrReferences"] == [{"title": 40, "part": 52}]
    assert row["commentUrl"] == "https://regulations.gov/comment"
    assert row["effectiveOn"] == "2026-03-01"
    assert row["agencies"] == ["Test Agency"]


@pytest.mark.parametrize(
    "key,value,expected",
    [
        ("comments_close_on", None, 0),
        ("comments_close_on", "2025-12-31", 0),
        ("comments_close_on", TODAY, 1),
        ("comments_close_on", "2026-02-01", 1),
        ("significant", False, 0),
        ("significant", None, 0),
        ("significant", True, 1),
    ],
)
def test_filtering(key, value, expected):
    rows = run(
        query(
            lambda req: httpx.Response(
                200, json={"results": [document(**{key: value})]}
            ),
            **{
                "commentOpenOnly": key == "comments_close_on",
                "significantOnly": key == "significant",
            },
        )
    )
    assert len(rows) == expected


@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        {"results": None},
        {"results": {}},
        {"results": [None]},
        {"results": [{}]},
        {"results": [{"document_number": "../foo", "title": "Bad"}]},
        {"results": [{**document(), "agencies": "wrong"}]},
        {"results": [document(docket_ids="wrong")]},
    ],
)
def test_malformed(body):
    with pytest.raises(SourceError):
        run(query(lambda req: httpx.Response(200, json=body)))


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/api/v1/documents",
        "http://www.federalregister.gov/api/v1/documents",
        BASE + ".json",
        42,
    ],
)
def test_unsafe_or_repeated_pagination(url):
    with pytest.raises(SourceError):
        run(
            query(
                lambda req: httpx.Response(
                    200, json={"results": [], "next_page_url": url}
                )
            )
        )


def test_invalid_detail():
    def handler(req):
        return httpx.Response(
            200,
            json={"results": [document()]}
            if req.url.path.endswith("/documents.json")
            else {"document_number": "different"},
        )

    with pytest.raises(SourceError):
        run(query(handler, includeFullDetails=True))


def test_empty():
    assert run(query(lambda req: httpx.Response(200, json={"results": []}))) == []


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retry_then_success(status, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.register.asyncio.sleep", sleep)
    calls = []

    def handler(req):
        calls.append(req)
        return (
            httpx.Response(status, headers={"retry-after": "3"})
            if len(calls) == 1
            else httpx.Response(200, json={"results": []})
        )

    assert run(query(handler)) == []
    sleep.assert_awaited_once_with(3)
    assert len(calls) == 2


def test_exhausted_retry(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.register.asyncio.sleep", sleep)
    with pytest.raises(SourceError, match="HTTP 503"):
        run(query(lambda req: httpx.Response(503)))
    assert sleep.await_count == 3


def test_transport_retry(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.register.asyncio.sleep", sleep)

    def handler(req):
        raise httpx.ConnectTimeout("offline")

    with pytest.raises(SourceError, match="connection failed"):
        run(query(handler))
    assert sleep.await_count == 3


def test_400_no_retry(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.register.asyncio.sleep", sleep)
    with pytest.raises(SourceError, match="HTTP 400"):
        run(query(lambda req: httpx.Response(400)))
    sleep.assert_not_awaited()


def test_invalid_json():
    with pytest.raises(SourceError, match="invalid JSON"):
        run(query(lambda req: httpx.Response(200, text="not json")))


def actor(model="PAY_PER_EVENT", home=True):
    a = Mock()
    a.is_at_home.return_value = home
    a.get_charging_manager.return_value.get_pricing_info.return_value.pricing_model = (
        model
    )
    a.push_data = AsyncMock()
    a.charge = AsyncMock(
        return_value=SimpleNamespace(charged_count=1, event_charge_limit_reached=False)
    )
    return a


ROWS = [{"documentNumber": "2026-00001"}, {"documentNumber": "2026-00002"}]


@pytest.mark.parametrize(
    "model,home",
    [
        (None, True),
        ("FREE", True),
        ("PRICE_PER_DATASET_ITEM", True),
        ("PAY_PER_EVENT", False),
    ],
)
def test_non_ppe_always_pushes(model, home):
    a = actor(model, home)
    assert run(publish(a, ROWS)) == 2
    a.push_data.assert_awaited_once_with(ROWS)
    a.charge.assert_not_awaited()


def test_ppe_charges_before_each_push():
    a = actor()
    assert run(publish(a, ROWS)) == 2
    assert a.push_data.await_count == 2
    assert a.charge.await_count == 2
    assert [c[0] for c in a.mock_calls if c[0] in ("charge", "push_data")] == [
        "charge",
        "push_data",
    ] * 2
    a.charge.assert_any_await(
        "document-fetched", count=1, idempotency_key="fedreg-2026-00001"
    )


def test_ppe_zero_charge_gates_output():
    a = actor()
    a.charge.return_value = SimpleNamespace(
        charged_count=0, event_charge_limit_reached=True
    )
    assert run(publish(a, ROWS)) == 0
    a.push_data.assert_not_awaited()


def test_ppe_limit_after_success():
    a = actor()
    a.charge.return_value = SimpleNamespace(
        charged_count=1, event_charge_limit_reached=True
    )
    assert run(publish(a, ROWS)) == 1
    a.push_data.assert_awaited_once_with(ROWS[0])
    assert a.charge.await_count == 1


@pytest.mark.parametrize("model", [None, "PAY_PER_EVENT"])
def test_empty_publish(model):
    a = actor(model)
    assert run(publish(a, [])) == 0
    a.charge.assert_not_awaited()
    a.push_data.assert_not_awaited()
