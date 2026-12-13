from typing import cast

import httpx
import pytest
import respx

from estratos.oai import HarvestError, iter_reports
from tests.conftest import fixture

BASE = "http://example.test/oai"


class FakeSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def _request(route: respx.Route, index: int) -> httpx.Request:
    # respx leaves `CallList` items untyped; pin the type once here.
    return cast(httpx.Request, route.calls[index].request)  # pyright: ignore[reportUnknownMemberType]


def _error_xml(code: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
        f'<error code="{code}">boom</error></OAI-PMH>'
    ).encode()


@respx.mock
def test_follows_resumption_tokens() -> None:
    route = respx.get(BASE).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    fake = FakeSleep()
    with httpx.Client() as client:
        reports = list(iter_reports(client, BASE, "S", sleep=fake))
    assert len(reports) == 4
    first = _request(route, 0)
    second = _request(route, 1)
    assert first.url.params["verb"] == "ListRecords"
    assert first.url.params["metadataPrefix"] == "xoai"
    assert first.url.params["set"] == "S"
    assert second.url.params["verb"] == "ListRecords"
    assert second.url.params["resumptionToken"] == "tok123"
    assert "set" not in second.url.params
    assert "metadataPrefix" not in second.url.params


@respx.mock
def test_waits_between_requests() -> None:
    respx.get(BASE).mock(
        side_effect=[
            httpx.Response(200, content=fixture("xoai_page.xml")),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    fake = FakeSleep()
    with httpx.Client() as client:
        list(iter_reports(client, BASE, "S", delay_s=1.0, sleep=fake))
    assert fake.calls == [1.0]


@respx.mock
def test_retries_then_succeeds_on_503() -> None:
    route = respx.get(BASE).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(503),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    fake = FakeSleep()
    with httpx.Client() as client:
        reports = list(iter_reports(client, BASE, "S", sleep=fake))
    assert len(reports) >= 1
    assert route.call_count == 3
    assert fake.calls == [2, 4]


@respx.mock
def test_retries_on_timeout() -> None:
    respx.get(BASE).mock(
        side_effect=[
            httpx.ReadTimeout("slow"),
            httpx.Response(200, content=fixture("xoai_last_page.xml")),
        ]
    )
    fake = FakeSleep()
    with httpx.Client() as client:
        reports = list(iter_reports(client, BASE, "S", sleep=fake))
    assert len(reports) == 1
    assert fake.calls == [2]


@respx.mock
def test_gives_up_after_three_retries() -> None:
    route = respx.get(BASE).mock(return_value=httpx.Response(503))
    fake = FakeSleep()
    with httpx.Client() as client, pytest.raises(HarvestError):
        list(iter_reports(client, BASE, "S", sleep=fake))
    assert route.call_count == 4
    assert fake.calls == [2, 4, 8]


@respx.mock
def test_client_error_is_not_retried() -> None:
    route = respx.get(BASE).mock(return_value=httpx.Response(404))
    fake = FakeSleep()
    with httpx.Client() as client, pytest.raises(HarvestError):
        list(iter_reports(client, BASE, "S", sleep=fake))
    assert route.call_count == 1
    assert fake.calls == []


@respx.mock
def test_oai_error_response_raises() -> None:
    respx.get(BASE).mock(return_value=httpx.Response(200, content=_error_xml("badResumptionToken")))
    with httpx.Client() as client, pytest.raises(HarvestError, match="badResumptionToken"):
        list(iter_reports(client, BASE, "S", sleep=FakeSleep()))


@respx.mock
def test_no_records_match_yields_nothing() -> None:
    respx.get(BASE).mock(return_value=httpx.Response(200, content=_error_xml("noRecordsMatch")))
    with httpx.Client() as client:
        assert list(iter_reports(client, BASE, "S", sleep=FakeSleep())) == []


def _ok() -> httpx.Response:
    return httpx.Response(200, content=fixture("xoai_last_page.xml"))


@respx.mock
def test_429_waits_retry_after_seconds() -> None:
    respx.get(BASE).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "5"}), _ok()])
    fake = FakeSleep()
    with httpx.Client() as client:
        assert len(list(iter_reports(client, BASE, "S", sleep=fake))) == 1
    assert fake.calls == [5]


@respx.mock
def test_429_retry_after_is_capped_at_60() -> None:
    respx.get(BASE).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "3600"}), _ok()])
    fake = FakeSleep()
    with httpx.Client() as client:
        list(iter_reports(client, BASE, "S", sleep=fake))
    assert fake.calls == [60]


@respx.mock
@pytest.mark.parametrize("header", [{}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}])
def test_429_without_numeric_retry_after_uses_backoff(header: dict[str, str]) -> None:
    respx.get(BASE).mock(side_effect=[httpx.Response(429, headers=header), _ok()])
    fake = FakeSleep()
    with httpx.Client() as client:
        list(iter_reports(client, BASE, "S", sleep=fake))
    assert fake.calls == [2]


@respx.mock
def test_429_counts_toward_three_retries() -> None:
    route = respx.get(BASE).mock(return_value=httpx.Response(429, headers={"Retry-After": "1"}))
    fake = FakeSleep()
    with httpx.Client() as client, pytest.raises(HarvestError):
        list(iter_reports(client, BASE, "S", sleep=fake))
    assert route.call_count == 4
    assert fake.calls == [1, 1, 1]
