import os

os.environ.setdefault("VERCEL", "1")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-zariya-secret-which-is-long-enough")

import index  # noqa: E402
from webapp import security  # noqa: E402


def client():
    security.reset_rate_limits()
    security.reset_daily_quotas()
    return index.app.test_client()


def test_security_headers_are_set_on_pages_and_api():
    c = client()
    for path in ("/", "/api/health"):
        response = c.get(path)
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert "Access-Control-Allow-Origin" not in response.headers


def test_cross_site_write_is_rejected():
    c = client()
    response = c.post("/api/feedback", json={"question": "x", "rating": "up"},
                      headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert "another site" in response.get_json()["error"]


def test_same_site_write_is_allowed():
    c = client()
    response = c.post("/api/feedback", json={"question": "x", "rating": "sideways"},
                      headers={"Origin": "http://localhost"})
    assert response.status_code == 400


def test_api_errors_do_not_leak_internals():
    c = client()
    response = c.get("/api/this-route-does-not-exist")
    assert response.status_code == 404
    body = response.get_json()
    assert body["error"] == "Not found."
    text = response.get_data(as_text=True)
    for leak in ("Traceback", "site-packages", ".py", "werkzeug"):
        assert leak not in text


def test_repeated_requests_are_rate_limited():
    c = client()
    statuses = [c.post("/api/feedback", json={"question": "x", "rating": "up"}).status_code
                for _ in range(21)]
    assert statuses[0] == 200
    assert statuses[-1] == 429
    response = c.post("/api/feedback", json={"question": "x", "rating": "up"})
    assert response.headers["Retry-After"] == "60"


def test_oversized_body_is_rejected_without_a_traceback():
    c = client()
    response = c.post("/api/state", data=b"x" * (security.MAX_REQUEST_BYTES + 10),
                      headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert "too large" in response.get_json()["error"].lower()


def test_daily_quota_stops_after_its_limit():
    quota = security.DailyQuota()
    allowed = [quota.consume('chat:someone', 3) for _ in range(3)]
    assert allowed == [(True, 2), (True, 1), (True, 0)]
    assert quota.consume('chat:someone', 3) == (False, 0)
    # Another identity keeps its own allowance.
    assert quota.consume('chat:someone-else', 3)[0] is True


def test_daily_quota_forgets_the_previous_day():
    quota = security.DailyQuota()
    assert quota.consume('chat:someone', 1)[0] is True
    assert quota.consume('chat:someone', 1)[0] is False
    quota._day = '1999-01-01'
    assert quota.consume('chat:someone', 1)[0] is True


def test_limits_endpoint_reports_todays_allowance():
    c = client()
    body = c.get('/api/limits').get_json()
    assert body['period'] == 'day'
    assert body['identity'] == 'guest'
    assert set(body['limits']) == {'chat', 'voice', 'search', 'tools'}
    for entry in body['limits'].values():
        assert 0 <= entry['remaining'] <= entry['limit']


def test_metered_route_sends_quota_headers():
    c = client()
    response = c.post('/api/tools/not-a-tool', json={'messages': [{'role': 'user', 'content': 'hi'}]})
    assert response.status_code == 404
    assert response.headers['X-Quota-Limit'] == '25'
    assert response.headers['X-Quota-Remaining'] == '24'
