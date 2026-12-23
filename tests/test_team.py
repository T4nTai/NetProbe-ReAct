import hashlib

from fastapi.testclient import TestClient

from demo import dashboard
from demo.dashboard import create_app
from demo.team import COOKIE


def test_team_login_is_optional():
    with TestClient(create_app()) as client:
        assert client.get("/team/login").status_code == 404
        assert not client.get("/api/config").json()["team"]


def team_verifier(tmp_path):
    salt = bytes(range(16))
    digest = hashlib.pbkdf2_hmac("sha256", b"for-test", salt, 600_000)
    verifier = tmp_path / "verifier"
    verifier.write_text(f"{salt.hex()}:{digest.hex()}")
    return verifier


def test_team_sessions(tmp_path):
    app = create_app(vietapi_key="private", team_hash=team_verifier(tmp_path))
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        assert client.get("/api/config").json()["a2"]["configured"]
        client.headers.update({"x-netprobe-team": "1"})
        assert client.get("/team/session").status_code == 401
        assert not client.get("/api/config").json()["a2"]["configured"]
        assert client.post("/team/login", data={"password": "wrong"}).status_code == 401
        assert COOKIE not in client.cookies
        login = client.get("/team/login")
        assert login.status_code == 200
        assert "vietapi" not in login.text.lower()
        assert "Khóa API" not in login.text and 'name="key"' not in login.text
        assert login.text.count("<input") == 1 and "private" not in login.text
        result = client.post("/team/login", data={"password": "for-test"})
        assert result.status_code == 303
        assert "httponly" in result.headers["set-cookie"].lower()
        assert "secure" in result.headers["set-cookie"].lower()
        first = client.cookies[COOKIE]
        assert client.get("/team/session").status_code == 204
        config = client.get("/api/config")
        assert config.json()["a2"]["configured"]
        assert "private" not in config.text and "private" not in result.headers["set-cookie"]

        client.cookies.clear()
        assert client.post("/team/login", data={"password": "for-test"}).status_code == 303
        assert client.cookies[COOKIE] != first
        assert client.get("/api/config").json()["a2"]["configured"]
        second = client.cookies[COOKIE]
        assert client.post("/team/logout").status_code == 303
        client.cookies.set(COOKIE, second)
        assert client.get("/team/session").status_code == 401
        assert not client.get("/api/config").json()["a2"]["configured"]
        client.cookies.set(COOKIE, first)
        assert client.get("/team/session").status_code == 204


def test_team_cannot_supply_browser_key(tmp_path):
    app = create_app(vietapi_key="your_placeholder", team_hash=team_verifier(tmp_path))
    with TestClient(app, base_url="https://localhost", follow_redirects=False) as client:
        client.headers.update({"x-netprobe-team": "1"})
        data = {"password": "for-test", "key": "browser-key"}
        assert client.post("/team/login", data=data).status_code == 303
        assert not client.get("/api/config").json()["a2"]["configured"]


def test_team_streams_use_server_key_only_while_logged_in(tmp_path, monkeypatch):
    seen = []

    async def observe(ws, case, noise, settings, lock, **kwargs):
        seen.append(settings.key)
        await ws.send_json(settings.public())

    monkeypatch.setattr(dashboard, "stream_diagnosis", observe)
    monkeypatch.setattr(dashboard, "incidents", lambda version: {"sample": tmp_path})
    app = create_app(enable_live=True, vietapi_key="server-key", team_hash=team_verifier(tmp_path))
    headers = {"origin": "https://localhost", "x-netprobe-team": "1"}
    with TestClient(app, base_url="https://localhost", follow_redirects=False) as client:
        data = {"password": "for-test", "key": "browser-key"}
        assert client.post("/team/login", data=data).status_code == 303
        for active in (True, False):
            for path in ("investigate/sample/N1", "live-a2/snapshot", "live-a2/direct"):
                with client.websocket_connect("wss://localhost/api/" + path, headers=headers) as ws:
                    ws.send_text("start")
                    assert ws.receive_json()["configured"] is active
                    assert seen[-1] == ("server-key" if active else "")
            if active:
                assert client.post("/team/logout").status_code == 303
