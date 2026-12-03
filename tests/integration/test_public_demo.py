"""공개 데모 배포: 비밀번호(HTTP Basic)·허용 Host·합성 데이터 전용.

루프백 개발 인스턴스의 기본 동작은 그대로다(비밀번호 없음, 루프백 Host만).
"""
import base64
import http.client
import json
import threading

import pytest

from foundry.domain.packages import load_core
from foundry.web.server import PublicConfig, make_server

PASSWORD = "correct-horse-battery"
HOST = "demo.example.test"


@pytest.fixture(scope="module")
def public_server(tmp_path_factory):
    srv = make_server(tmp_path_factory.mktemp("pub"), load_core(), "127.0.0.1", 0,
                      public=PublicConfig(PASSWORD, frozenset({HOST})))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def call(port, method, path, host=HOST, password=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host, "X-Foundry-Client": "ui"}
    if password is not None:
        headers["Authorization"] = "Basic " + base64.b64encode(f"demo:{password}".encode()).decode()
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    out = (r.status, dict(r.getheaders()), r.read())
    conn.close()
    return out


def test_public_config_requires_strong_password_and_exact_hosts():
    with pytest.raises(ValueError):
        PublicConfig("123", frozenset({HOST}))  # 사용자 결정: 4자리부터 허용
    PublicConfig("3325", frozenset({HOST}))
    with pytest.raises(ValueError):
        PublicConfig(PASSWORD, frozenset())
    with pytest.raises(ValueError):
        PublicConfig(PASSWORD, frozenset({"*.onrender.com"}))
    with pytest.raises(ValueError):  # 공개 설정 없이 루프백 밖에서 열 수 없다
        make_server("unused", load_core(), "0.0.0.0", 0)


def test_every_page_and_api_needs_password(public_server):
    for path in ("/", "/static/app.js", "/packages", "/projects"):
        status, headers, _ = call(public_server, "GET", path)
        assert status == 401 and headers["WWW-Authenticate"].startswith("Basic"), path
        assert call(public_server, "GET", path, password="wrong-password-123")[0] == 401
    status, headers, body = call(public_server, "GET", "/", password=PASSWORD)
    assert status == 200 and b"<html" in body and "Strict-Transport-Security" in headers
    status, _, body = call(public_server, "GET", "/healthz")  # 배포 플랫폼 상태 확인은 비밀번호 없이, 데이터 없이
    assert (status, body) == (200, b"ok")


def test_unknown_host_is_refused_even_with_password(public_server):
    assert call(public_server, "GET", "/", host="evil.example", password=PASSWORD)[0] == 403


def test_public_demo_accepts_only_synthetic_projects(public_server):
    status, _, body = call(public_server, "POST", "/projects", password=PASSWORD,
                           body={"name": "고객", "mode": "customer"})
    assert status == 403 and json.loads(body)["code"] == "forbidden"
    status, _, body = call(public_server, "POST", "/projects", password=PASSWORD,
                           body={"name": "방산 데모", "mode": "demo"})
    assert status == 201 and json.loads(body)["mode"] == "demo"


def test_store_location_can_come_from_environment(tmp_path, monkeypatch):
    """영구 디스크(FOUNDRY_STORE)가 시작 명령의 --store보다 우선한다."""
    from foundry import cli
    from foundry.web import server as web

    seen = {}

    class _Stop(Exception):
        pass

    def fake_make_server(store, *a, **k):
        seen["store"] = store
        raise _Stop

    monkeypatch.setattr(web, "make_server", fake_make_server)
    monkeypatch.setenv("FOUNDRY_STORE", str(tmp_path / "disk"))
    with pytest.raises(_Stop):
        cli.main(["serve", "--store", str(tmp_path / "tmp")])
    assert seen["store"] == tmp_path / "disk"


def test_repeated_wrong_passwords_lock_everyone_out_for_a_while():
    from foundry.web.server import AUTH_FAIL_LIMIT, AUTH_LOCK_S, AuthThrottle

    now = [0.0]
    t = AuthThrottle(clock=lambda: now[0])
    for _ in range(AUTH_FAIL_LIMIT - 1):
        t.fail()
    assert not t.locked()
    t.fail()
    assert t.locked()
    now[0] += AUTH_LOCK_S + 1
    assert not t.locked()


def test_server_returns_429_after_too_many_failures(tmp_path):
    srv = make_server(tmp_path, load_core(), "127.0.0.1", 0, public=PublicConfig("3325", frozenset({HOST})))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert call(port, "GET", "/")[0] == 401  # 자격 없이 접속한 것은 실패로 세지 않는다
        codes = [call(port, "GET", "/", password=f"{i:04d}")[0] for i in range(10)]
        assert codes == [401] * 10
        assert call(port, "GET", "/", password="3325")[0] == 429  # 잠긴 동안은 맞는 비밀번호도 막는다
        assert call(port, "GET", "/healthz")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
