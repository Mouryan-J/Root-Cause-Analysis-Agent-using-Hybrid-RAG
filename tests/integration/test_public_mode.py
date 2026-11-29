"""Public mode against a real PostgreSQL: anonymous visitors, daily limits,
privacy between visitors, owner-only actions and the CloudFront origin check.
Skipped unless TEST_DATABASE_URL is set (see test_postgres.py)."""
import uuid
from datetime import UTC, datetime

import pytest

from rootcause.core.config import get_settings
from tests.integration.conftest import INCIDENT, TEST_DATABASE_URL

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set: real-Postgres tests skipped"
)

OWNER_KEY = "owner-key-for-tests-" + "x" * 20
ORIGIN_SECRET = "origin-secret-for-tests-xyz"


@pytest.fixture()
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setenv("API_SECRET_KEY", OWNER_KEY)
    monkeypatch.setenv("PUBLIC_DAILY_LIMIT_PER_IP", "2")
    monkeypatch.setenv("PUBLIC_DAILY_LIMIT_TOTAL", "3")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def visitor(name: str, ip: str | None = None) -> dict:
    headers = {"X-Visitor-Id": f"visitor-{name}-0123456789abcdef"}
    if ip:
        headers["CloudFront-Viewer-Address"] = f"{ip}:51234"
        headers["X-Origin-Verify"] = ORIGIN_SECRET
    return headers


OWNER = {"Authorization": f"Bearer {OWNER_KEY}"}


async def submit(api, headers) -> "httpx.Response":  # noqa: F821
    body = {**INCIDENT, "started_at": datetime.now(UTC).isoformat()}
    return await api.post("/incidents/analyze", json=body, headers=headers)


async def test_visitors_see_only_their_own_incidents_and_the_featured_ones(public, api):
    a = (await submit(api, visitor("a"))).json()["incident_id"]
    b = (await submit(api, visitor("b"))).json()["incident_id"]

    mine = [i["incident_id"] for i in (await api.get("/incidents", headers=visitor("a"))).json()]
    assert mine == [a]
    everything = [i["incident_id"] for i in (await api.get("/incidents", headers=OWNER)).json()]
    assert sorted(everything) == sorted([a, b])

    # Owner features b: now every visitor sees it, marked featured.
    assert (await api.post(f"/incidents/{b}/featured", json={"featured": True}, headers=OWNER)).status_code == 200
    listed = (await api.get("/incidents", headers=visitor("c"))).json()
    assert [(i["incident_id"], i["featured"]) for i in listed] == [(b, True)]
    # Visitors cannot feature anything.
    assert (await api.post(f"/incidents/{a}/featured", json={"featured": True}, headers=visitor("a"))).status_code == 403


async def test_a_link_works_for_anyone_but_only_the_submitter_can_vote(public, api):
    a = (await submit(api, visitor("a"))).json()["incident_id"]

    seen_by_b = (await api.get(f"/incidents/{a}", headers=visitor("b"))).json()
    assert seen_by_b["title"] == INCIDENT["title"] and seen_by_b["can_give_feedback"] is False
    assert (await api.get(f"/incidents/{a}", headers=visitor("a"))).json()["can_give_feedback"] is True

    vote = {"target": "overall", "rating": "up"}
    assert (await api.post(f"/incidents/{a}/feedback", json=vote, headers=visitor("b"))).status_code == 403
    assert (await api.post(f"/incidents/{a}/feedback", json=vote, headers=visitor("a"))).status_code == 200
    assert (await api.post(f"/incidents/{a}/feedback", json=vote, headers=OWNER)).status_code == 200


async def test_daily_limits_per_visitor_ip_and_in_total(public, api, monkeypatch):
    monkeypatch.setenv("ORIGIN_VERIFY_SECRET", ORIGIN_SECRET)
    monkeypatch.setenv("TRUST_CLOUDFRONT_VIEWER_ADDRESS", "true")
    get_settings.cache_clear()

    # Per IP: 2 a day, even with a fresh visitor ID (clearing browser storage does not reset it).
    assert (await submit(api, visitor("a", "203.0.113.1"))).status_code == 202
    quota = (await api.get("/incidents/quota", headers=visitor("a", "203.0.113.1"))).json()
    assert quota["remaining_for_you"] == 1 and quota["remaining_today"] == 2
    assert (await submit(api, visitor("a2", "203.0.113.1"))).status_code == 202
    blocked = await submit(api, visitor("a3", "203.0.113.1"))
    assert blocked.status_code == 429 and "2 analyses" in blocked.json()["detail"]

    # In total: 3 a day across everyone.
    assert (await submit(api, visitor("b", "198.51.100.7"))).status_code == 202
    full = await submit(api, visitor("c", "192.0.2.9"))
    assert full.status_code == 429 and "limit of analyses for today" in full.json()["detail"]

    # The owner is never limited (still through CloudFront, so with its header).
    owner = {**OWNER, "X-Origin-Verify": ORIGIN_SECRET}
    assert (await submit(api, owner)).status_code == 202
    assert (await api.get("/incidents/quota", headers=owner)).json() == {
        "owner": True, "public_mode": True, "remaining_for_you": None, "remaining_today": None,
        "limit_per_visitor": None, "limit_total": None,
    }


async def test_visitors_need_an_id_and_a_wrong_key_is_rejected(public, api):
    assert (await api.get("/incidents")).status_code == 400  # no visitor ID
    assert (await api.get("/incidents", headers={"X-Visitor-Id": "short"})).status_code == 400
    assert (await api.get("/incidents", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await api.get("/samples", headers=visitor("a"))).status_code == 200
    assert (await api.get("/documents/RB-001", headers=visitor("a"))).status_code == 200


async def test_requests_that_bypass_cloudfront_are_refused(public, api, monkeypatch):
    monkeypatch.setenv("ORIGIN_VERIFY_SECRET", ORIGIN_SECRET)
    get_settings.cache_clear()

    assert (await api.get("/incidents", headers={"X-Visitor-Id": "visitor-x-0123456789abcdef"})).status_code == 403
    assert (await api.get("/incidents", headers=OWNER)).status_code == 403  # even with the key
    assert (await api.get("/incidents", headers={**OWNER, "X-Origin-Verify": ORIGIN_SECRET})).status_code == 200
    assert (await api.get("/health")).status_code == 200  # health checks stay open


async def test_private_mode_is_unchanged(api, monkeypatch):
    monkeypatch.setenv("API_SECRET_KEY", OWNER_KEY)
    get_settings.cache_clear()
    assert (await api.get("/incidents", headers=visitor("a"))).status_code == 401
    assert (await api.get(f"/incidents/{uuid.uuid4()}", headers=OWNER)).status_code == 404
